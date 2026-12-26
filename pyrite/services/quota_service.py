"""
Quota Service

Daily LLM request quota checking based on usage tier limits
(llm-usage-tracking-and-quotas).
"""

from typing import TYPE_CHECKING

from ..config import PyriteConfig

if TYPE_CHECKING:
    from .llm_usage_service import LLMUsageService


class QuotaService:
    """Service for checking usage tier limits."""

    def __init__(self, config: PyriteConfig):
        self.config = config

    def check_llm_quota(
        self,
        user_id: int,
        kind: str,
        user_tier: str,
        usage_service: "LLMUsageService",
    ) -> tuple[bool, str]:
        """Check if user is within their tier's daily LLM request quota.

        Delegates the actual counting to LLMUsageService.check_quota,
        which owns the llm_usage table this needs to query. No tiers
        configured, an unknown tier, or a tier that doesn't set
        daily_llm_requests (the default) all mean unlimited (fail-open
        on config gaps).

        Returns:
            (allowed, message) — allowed is True if within limits.
        """
        tiers = self.config.settings.auth.usage_tiers
        if not tiers:
            return True, "No usage tiers configured — unlimited"

        tier_config = tiers.get(user_tier)
        if not tier_config:
            return True, f"Tier '{user_tier}' not found — no limits enforced"

        return usage_service.check_quota(
            user_id=user_id, kind=kind, daily_limit=tier_config.daily_llm_requests
        )
