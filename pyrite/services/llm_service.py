"""
Provider-agnostic LLM Abstraction Service.

Supports Anthropic (Claude), OpenAI (GPT), OpenRouter (200+ models),
Ollama (local), and a stub/no-op provider. SDKs are optional dependencies
imported only when needed.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from anyio import CancelScope, to_thread

from ..config import Settings
from ..exceptions import MissingOptionalDependencyError

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Lazy SDK imports — return the module or None
# ---------------------------------------------------------------------------


def _import_anthropic():
    """Try to import the anthropic SDK. Returns module or None."""
    try:
        import anthropic

        return anthropic
    except ImportError:
        return None


def _import_openai():
    """Try to import the openai SDK. Returns module or None."""
    try:
        import openai

        return openai
    except ImportError:
        return None


# ---------------------------------------------------------------------------
# LLMService
# ---------------------------------------------------------------------------


class LLMService:
    """Provider-agnostic LLM interface.

    Providers:
        - ``"anthropic"`` — uses the ``anthropic`` SDK directly
        - ``"openai"`` — uses the ``openai`` SDK
        - ``"openrouter"`` — OpenRouter via OpenAI-compatible API
        - ``"ollama"`` — Ollama local models via OpenAI-compatible API
        - ``"gemini"`` — Google Gemini via OpenAI-compatible API
        - ``"stub"`` / ``"none"`` / ``""`` — no-op that returns empty strings / vectors
    """

    # Providers that use the OpenAI SDK under the hood
    _OPENAI_COMPAT_PROVIDERS = ("openai", "gemini", "openrouter", "ollama", "local")

    # Official default base URLs passed explicitly on cross-provider BYOK switches
    # so SDK environment fallbacks (ANTHROPIC_BASE_URL, OPENAI_BASE_URL) cannot
    # redirect a user's key to the operator's endpoint.
    _PROVIDER_DEFAULT_BASE_URLS: dict[str, str] = {
        "anthropic": "https://api.anthropic.com",
        "openai": "https://api.openai.com/v1",
        "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "openrouter": "https://openrouter.ai/api/v1",
        "ollama": "http://localhost:11434/v1",
    }

    def __init__(
        self,
        settings: Settings,
        usage_service: Any = None,
        user_id: int | None = None,
    ) -> None:
        self._settings = settings
        self._provider = settings.ai_provider or "stub"
        if self._provider in ("none", ""):
            self._provider = "stub"
        # llm-usage-tracking-and-quotas: optional injected recorder, so
        # MCP/CLI callers that don't wire tracking keep working exactly
        # as before (no-op when unset).
        self._usage_service = usage_service
        self._user_id = user_id

    # -- public helpers -----------------------------------------------------

    @property
    def provider_name(self) -> str:
        return self._provider

    def _requires_api_key(self) -> bool:
        """Whether the current provider requires an API key."""
        return self._provider not in ("stub", "none", "", "ollama")

    def status(self) -> dict[str, Any]:
        """Return a JSON-safe status dict for the /api/ai/status endpoint."""
        if self._provider in ("stub", "none", ""):
            configured = False
        elif self._provider == "ollama":
            # Ollama doesn't require an API key — just needs provider + model
            configured = True
        else:
            configured = bool(self._settings.ai_api_key)
        return {
            "configured": configured,
            "provider": self._provider,
            "model": self._settings.ai_model,
        }

    # -- core API -----------------------------------------------------------

    def with_user_key(
        self,
        api_key: str,
        provider: str | None = None,
        model: str | None = None,
    ) -> LLMService:
        """Return a new LLMService instance with user-provided overrides.

        This creates a copy of the underlying Settings with the user's API key
        (and optionally provider/model) substituted in, so the original service
        remains unmodified.
        """
        target_provider = (provider or self._settings.ai_provider).lower()
        same_provider = (
            provider is None or target_provider == (self._settings.ai_provider or "").lower()
        )
        settings = Settings(
            ai_provider=target_provider,
            ai_api_key=api_key,
            ai_model=model or self._settings.ai_model,
            ai_api_base=self._settings.ai_api_base if same_provider else "",
        )
        if not same_provider:
            # Set the target provider's official default base URL explicitly so
            # neither Settings.__post_init__ (OPENAI_API_BASE) nor provider SDK
            # env fallbacks (ANTHROPIC_BASE_URL / OPENAI_BASE_URL) route a
            # cross-provider BYOK key through the operator's base URL.
            settings.ai_api_base = self._PROVIDER_DEFAULT_BASE_URLS.get(target_provider, "")
        elif settings.ai_provider == "gemini" and not settings.ai_api_base:
            settings.ai_api_base = self._PROVIDER_DEFAULT_BASE_URLS["gemini"]
        return LLMService(settings, usage_service=self._usage_service, user_id=self._user_id)

    async def complete(
        self,
        prompt: str,
        system: str | None = None,
        max_tokens: int = 1024,
        cache_system: bool = False,
        kind: str = "chat",
    ) -> str:
        """Generate a completion and return the full text.

        Args:
            prompt: User-turn content.
            system: Optional system prompt.
            max_tokens: Response token cap.
            cache_system: When True and provider is Anthropic, the system
                prompt is sent as a content block tagged
                ``cache_control: {"type": "ephemeral"}`` so the provider
                caches it for ~5 minutes at ~10% input cost. Use for
                long, stable system prompts replayed across calls (RAG
                chat, on-save QA, summarize). No-op for non-Anthropic
                providers. See Tier A r2200.
            kind: Usage-tracking category recorded alongside token counts
                (e.g. "chat", "summarize", "auto-tag") -- must match what
                per-kind quota checks (QuotaService.check_llm_quota) query
                for, or usage recorded here becomes invisible to them.
        """
        if self._provider == "stub":
            return ""
        if self._provider == "anthropic":
            return await to_thread.run_sync(
                self._anthropic_complete, prompt, system, max_tokens, cache_system, kind
            )
        if self._provider in self._OPENAI_COMPAT_PROVIDERS:
            return await to_thread.run_sync(self._openai_complete, prompt, system, max_tokens, kind)
        return ""

    async def stream(
        self,
        prompt: str,
        system: str | None = None,
        cache_system: bool = False,
        kind: str = "chat",
    ) -> AsyncIterator[str]:
        """Stream completion tokens as an async iterator.

        See :meth:`complete` for ``cache_system`` and ``kind`` semantics.
        """
        if self._provider == "anthropic":
            chunks = self._anthropic_stream(prompt, system, cache_system, kind)
        elif self._provider in self._OPENAI_COMPAT_PROVIDERS:
            chunks = self._openai_stream(prompt, system, kind)
        else:
            return
        try:
            while (chunk := await to_thread.run_sync(next, chunks, None)) is not None:
                yield chunk
        finally:
            with CancelScope(shield=True):
                await to_thread.run_sync(chunks.close)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Produce embedding vectors for the given texts."""
        if self._provider == "stub":
            return [[] for _ in texts]
        if self._provider == "anthropic":
            # Anthropic does not have an embeddings API — fall back to empty
            return [[] for _ in texts]
        if self._provider in self._OPENAI_COMPAT_PROVIDERS:
            return await to_thread.run_sync(self._openai_embed, texts)
        return [[] for _ in texts]

    # -- Anthropic backend --------------------------------------------------

    def _get_anthropic_client(self):
        mod = _import_anthropic()
        if mod is None:
            raise MissingOptionalDependencyError(
                "The 'anthropic' package is required for the Anthropic provider. "
                "Install it with: pip install anthropic"
            )
        kwargs: dict[str, Any] = {"api_key": self._settings.ai_api_key}
        if self._settings.ai_api_base:
            kwargs["base_url"] = self._settings.ai_api_base
        return mod.Anthropic(**kwargs)

    @staticmethod
    def _anthropic_system_arg(system: str, cache_system: bool):
        """Build the ``system`` kwarg in the shape Anthropic expects.

        Plain string (back-compat) when ``cache_system`` is False; a single
        text block with ``cache_control: ephemeral`` when True. Wrapping
        the system prompt is what makes the provider cache it for ~5
        minutes — repeated calls then pay ~10% of the input price on the
        cached tokens (Tier A r2200).
        """
        if not cache_system:
            return system
        return [
            {
                "type": "text",
                "text": system,
                "cache_control": {"type": "ephemeral"},
            }
        ]

    @staticmethod
    def _int_or_zero(value: Any) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    @classmethod
    def _log_anthropic_cache_usage(cls, response) -> None:
        """If the response's usage carries cache token counts, emit a one-
        line INFO log so operators can measure cache hit rate after rollout.
        """
        usage = getattr(response, "usage", None)
        if usage is None:
            return
        created = cls._int_or_zero(getattr(usage, "cache_creation_input_tokens", 0))
        read = cls._int_or_zero(getattr(usage, "cache_read_input_tokens", 0))
        if created or read:
            logger.info(
                "Anthropic prompt-cache usage: creation=%d read=%d (input=%d output=%d)",
                created,
                read,
                cls._int_or_zero(getattr(usage, "input_tokens", 0)),
                cls._int_or_zero(getattr(usage, "output_tokens", 0)),
            )

    def _record_anthropic_usage(
        self, response, kind: str = "chat", *, record_when_missing: bool = False
    ) -> None:
        """Record token usage via the injected usage_service, if configured.
        No-op when usage_service is unset (default) -- callers that don't
        wire tracking keep working exactly as before."""
        if self._usage_service is None:
            return
        usage = getattr(response, "usage", None) if response is not None else None
        if usage is None and not record_when_missing:
            return
        self._usage_service.record_usage(
            user_id=self._user_id,
            provider=self._provider,
            model=self._settings.ai_model,
            kind=kind,
            input_tokens=self._int_or_zero(getattr(usage, "input_tokens", 0))
            if usage is not None
            else 0,
            output_tokens=self._int_or_zero(getattr(usage, "output_tokens", 0))
            if usage is not None
            else 0,
            cache_read_tokens=self._int_or_zero(getattr(usage, "cache_read_input_tokens", 0))
            if usage is not None
            else 0,
            cache_creation_tokens=self._int_or_zero(
                getattr(usage, "cache_creation_input_tokens", 0)
            )
            if usage is not None
            else 0,
        )

    def _record_openai_usage(
        self, usage: Any, kind: str = "chat", *, record_when_missing: bool = False
    ) -> None:
        """Record OpenAI-compatible token usage via the injected usage_service."""
        if self._usage_service is None:
            return
        if usage is None and not record_when_missing:
            return
        details = getattr(usage, "prompt_tokens_details", None) if usage is not None else None
        self._usage_service.record_usage(
            user_id=self._user_id,
            provider=self._provider,
            model=self._settings.ai_model,
            kind=kind,
            input_tokens=self._int_or_zero(getattr(usage, "prompt_tokens", 0))
            if usage is not None
            else 0,
            output_tokens=self._int_or_zero(getattr(usage, "completion_tokens", 0))
            if usage is not None
            else 0,
            cache_read_tokens=self._int_or_zero(getattr(details, "cached_tokens", 0))
            if details is not None
            else 0,
            cache_creation_tokens=0,
        )

    @staticmethod
    def _extract_anthropic_stream_message(stream: Any, *, completed: bool) -> Any:
        """Read the Anthropic stream's final message (or snapshot on early close)."""
        if completed:
            get_final = getattr(stream, "get_final_message", None)
            if callable(get_final):
                try:
                    return get_final()
                except RuntimeError:
                    logger.warning(
                        "Anthropic stream completed without a final message; falling back to snapshot",
                        exc_info=True,
                    )
        return getattr(stream, "current_message_snapshot", None)

    def _anthropic_complete(
        self,
        prompt: str,
        system: str | None,
        max_tokens: int,
        cache_system: bool = False,
        kind: str = "chat",
    ) -> str:
        client = self._get_anthropic_client()
        kwargs: dict[str, Any] = {
            "model": self._settings.ai_model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = self._anthropic_system_arg(system, cache_system)
        response = client.messages.create(**kwargs)
        self._log_anthropic_cache_usage(response)
        self._record_anthropic_usage(response, kind=kind, record_when_missing=True)
        return response.content[0].text

    def _anthropic_stream(
        self,
        prompt: str,
        system: str | None,
        cache_system: bool = False,
        kind: str = "chat",
    ):
        client = self._get_anthropic_client()
        kwargs: dict[str, Any] = {
            "model": self._settings.ai_model,
            "max_tokens": 1024,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = self._anthropic_system_arg(system, cache_system)
        with client.messages.stream(**kwargs) as stream:
            completed = False
            yielded = False
            try:
                for text in stream.text_stream:
                    yielded = True
                    yield text
                completed = True
            finally:
                if completed or yielded:
                    final_message = self._extract_anthropic_stream_message(
                        stream, completed=completed
                    )
                    if final_message is not None:
                        self._log_anthropic_cache_usage(final_message)
                    self._record_anthropic_usage(final_message, kind=kind, record_when_missing=True)

    def _resolve_base_url(self) -> str | None:
        """Resolve the effective base URL for the current provider."""
        if self._settings.ai_api_base:
            return self._settings.ai_api_base
        # Default base URLs for providers that need them
        if self._provider == "ollama":
            return "http://localhost:11434/v1"
        return None

    def test_connection(self) -> dict[str, Any]:
        """Actually test the connection to the configured provider.

        Returns a dict with ``ok`` (bool) and ``message`` (str).
        For Ollama, validates the model exists on the server.
        """
        status = self.status()
        if not status["configured"]:
            return {"ok": False, "message": "AI provider is not configured"}

        try:
            if self._provider == "anthropic":
                # Send a minimal request to verify credentials
                client = self._get_anthropic_client()
                client.messages.create(
                    model=self._settings.ai_model,
                    max_tokens=1,
                    messages=[{"role": "user", "content": "hi"}],
                )
                return {
                    "ok": True,
                    "message": f"Connected: {self._provider} ({self._settings.ai_model})",
                }

            if self._provider in self._OPENAI_COMPAT_PROVIDERS:
                client = self._get_openai_client()
                if self._provider == "ollama":
                    # Ollama supports model listing — verify the model exists
                    base = self._resolve_base_url() or "http://localhost:11434/v1"
                    # Strip /v1 to get the Ollama API root
                    ollama_root = base.rstrip("/")
                    if ollama_root.endswith("/v1"):
                        ollama_root = ollama_root[:-3]
                    import json as _json
                    import urllib.request

                    req = urllib.request.Request(f"{ollama_root}/api/tags", method="GET")
                    try:
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            data = _json.loads(resp.read())
                    except (urllib.error.URLError, OSError) as exc:
                        # The address and the OS's text are the operator's.
                        logger.warning(
                            "AI connection test: cannot reach Ollama at %s: %s", ollama_root, exc
                        )
                        return {
                            "ok": False,
                            "message": "Cannot reach Ollama; the server log has the details.",
                        }
                    available = [m["name"] for m in data.get("models", [])]
                    model = self._settings.ai_model
                    # Ollama model names can be "llama3.2" or "llama3.2:latest"
                    matched = any(
                        model == name or model == name.split(":")[0] for name in available
                    )
                    if not matched:
                        short_list = ", ".join(available[:8])
                        suffix = f" (and {len(available) - 8} more)" if len(available) > 8 else ""
                        return {
                            "ok": False,
                            "message": f"Ollama is running but model '{model}' not found. Available: {short_list}{suffix}",
                        }
                    return {"ok": True, "message": f"Connected: Ollama ({model})"}
                else:
                    # For other OpenAI-compat providers, do a minimal completion
                    client.chat.completions.create(
                        model=self._settings.ai_model,
                        messages=[{"role": "user", "content": "hi"}],
                        max_tokens=1,
                    )
                    return {
                        "ok": True,
                        "message": f"Connected: {self._provider} ({self._settings.ai_model})",
                    }

        except Exception as exc:
            # The provider's text (an endpoint, a request id, a key prefix) is
            # the operator's: it goes to the log, the caller gets its class.
            logger.warning("AI connection test failed: %s", exc, exc_info=True)
            return {
                "ok": False,
                "message": ("Connection failed; the server log has the details."),
            }

        return {"ok": False, "message": f"Unknown provider: {self._provider}"}

    # -- OpenAI backend (also OpenRouter, Ollama) ---------------------------

    def _get_openai_client(self):
        mod = _import_openai()
        if mod is None:
            raise MissingOptionalDependencyError(
                "The 'openai' package is required for the OpenAI/OpenRouter/Ollama provider. "
                "Install it with: pip install openai"
            )
        kwargs: dict[str, Any] = {"api_key": self._settings.ai_api_key or "no-key"}
        base_url = self._resolve_base_url()
        if base_url:
            kwargs["base_url"] = base_url
        return mod.OpenAI(**kwargs)

    def _openai_complete(
        self, prompt: str, system: str | None, max_tokens: int, kind: str = "chat"
    ) -> str:
        client = self._get_openai_client()
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        response = client.chat.completions.create(
            model=self._settings.ai_model,
            messages=messages,
            max_tokens=max_tokens,
        )
        self._record_openai_usage(
            getattr(response, "usage", None), kind=kind, record_when_missing=True
        )
        return response.choices[0].message.content or ""

    def _openai_stream(self, prompt: str, system: str | None, kind: str = "chat"):
        client = self._get_openai_client()
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        kwargs: dict[str, Any] = {
            "model": self._settings.ai_model,
            "messages": messages,
            "stream": True,
        }
        if self._usage_service is not None:
            kwargs["stream_options"] = {"include_usage": True}
        response = client.chat.completions.create(**kwargs)
        last_usage = None
        completed = False
        yielded = False
        with response as chunks:
            try:
                for chunk in chunks:
                    chunk_usage = getattr(chunk, "usage", None)
                    if chunk_usage is not None:
                        last_usage = chunk_usage
                    if chunk.choices and chunk.choices[0].delta.content:
                        yielded = True
                        yield chunk.choices[0].delta.content
                completed = True
            finally:
                if completed or yielded:
                    self._record_openai_usage(last_usage, kind=kind, record_when_missing=True)

    def _openai_embed(self, texts: list[str]) -> list[list[float]]:
        client = self._get_openai_client()
        response = client.embeddings.create(
            model=self._settings.embedding_model or "text-embedding-3-small",
            input=texts,
        )
        return [item.embedding for item in response.data]
