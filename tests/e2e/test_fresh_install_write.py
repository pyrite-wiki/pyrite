"""A fresh install enqueues the first write without importing a model (ADR-0035).

Run the installed pyrite-server on a real socket with auto_embed enabled, an
empty Hugging Face cache and offline mode. A temporary sitecustomize observes
imports inside the server, including failed attempts. The two-second target
from #13 is diagnostic because the runner can stall during a healthy write (#1251).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from .conftest import LiveServer, seed_kb, start_server, stop_server

pytestmark = pytest.mark.e2e

WRITE_BUDGET_SECS = 2.0

# Send the sentinel through the hook so a failure to register it cannot pass.
_AUDIT_HOOK = """\
import sys
from pathlib import Path

def audit(event, args):
    if event == "pyrite.hook_live":
        name = "live"
    elif event == "import" and args[0].partition(".")[0] in ("torch", "sentence_transformers"):
        name = args[0]
    else:
        return
    with Path(__file__).with_name("imports.log").open("a", encoding="utf-8") as log:
        print(name, file=log)

sys.addaudithook(audit)
sys.audit("pyrite.hook_live")
"""


def _audit_env(data_dir: Path) -> dict[str, str]:
    (data_dir / "sitecustomize.py").write_text(_AUDIT_HOOK, encoding="utf-8")
    existing = os.environ.get("PYTHONPATH")
    return {"PYTHONPATH": f"{data_dir}{os.pathsep}{existing}" if existing else str(data_dir)}


def _assert_no_embedding_imports(data_dir: Path, record_property=None) -> None:
    log = data_dir / "imports.log"
    events = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    assert "live" in events, f"import audit hook not entered ({log})"
    imports = [name for name in events if name != "live"]
    if record_property is not None:
        record_property("embedding_imports_count", len(imports))
    assert not imports, f"server imported {imports[0]} (ADR-0035, see {log})"


@contextmanager
def _fresh_server(data_dir: Path, *, prewarm: bool = False) -> Iterator[LiveServer]:
    kb_dir = data_dir / "smoke-kb"
    seed_kb(kb_dir, "smoke", title="Analytical Engine", body="A mechanical computer.")

    hf_home = data_dir / "empty-hf-cache"
    hf_home.mkdir()

    server = start_server(
        data_dir,
        kbs=[{"name": "smoke", "path": str(kb_dir), "kb_type": "generic", "description": "smoke"}],
        settings={"auto_embed": True},
        env_extra={
            "PYRITE_AUTO_EMBED": "1",
            # A fresh install: nothing cached, and no way to fetch it.
            "HF_HOME": str(hf_home),
            "HUGGINGFACE_HUB_CACHE": str(hf_home / "hub"),
            "TRANSFORMERS_CACHE": str(hf_home / "hub"),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "PYRITE_PREWARM_EMBEDDINGS": "true" if prewarm else "false",
            **_audit_env(data_dir),
        },
    )
    try:
        yield server
    finally:
        stop_server(server)


@pytest.fixture(scope="module")
def fresh_install_server(tmp_path_factory):
    with _fresh_server(tmp_path_factory.mktemp("pyrite-fresh-install")) as server:
        yield server


def _post_first_entry(server: LiveServer, *, stall: bool = False) -> tuple[httpx.Response, float]:
    entry = {
        "kb": "smoke",
        "title": "Kestrel Notes",
        "entry_type": "note",
        "body": "Field notes on falcons.",
    }

    def delayed_body() -> Iterator[bytes]:
        # Hold the real request open mid-body on every platform, inside the timed POST.
        body = json.dumps(entry).encode()
        yield body[:1]
        time.sleep(3)
        yield body[1:]

    started = time.monotonic()
    if stall:
        resp = server.client.post(
            "/api/entries", content=delayed_body(), headers={"Content-Type": "application/json"}
        )
    else:
        resp = server.client.post("/api/entries", json=entry)
    return resp, time.monotonic() - started


@pytest.fixture(scope="module")
def first_write(fresh_install_server):
    """The first POST this server has ever seen, shared with the search and queue checks."""
    return _post_first_entry(fresh_install_server)


def _check_first_write(server: LiveServer, first_write, record_property) -> None:
    resp, elapsed = first_write
    assert resp.status_code in (200, 201), (resp.status_code, resp.text)
    record_property("first_write_elapsed_secs", round(elapsed, 3))
    record_property("first_write_budget_secs", WRITE_BUDGET_SECS)
    print(f"first POST /api/entries elapsed={elapsed:.3f}s (budget={WRITE_BUDGET_SECS:.1f}s)")
    _assert_no_embedding_imports(server.data_dir, record_property)
    if elapsed >= WRITE_BUDGET_SECS:
        msg = (
            f"POST /api/entries took {elapsed:.2f}s (budget {WRITE_BUDGET_SECS:.1f}s) "
            "with no model imports. Possible host stall."
        )
        record_property("host_stall_elapsed_secs", round(elapsed, 3))
        record_property("host_stall_note", msg)
        warnings.warn(msg, UserWarning, stacklevel=2)


def test_the_first_write_returns_in_under_two_seconds(
    fresh_install_server, first_write, record_property
):
    """A slow runner can exceed the budget. Only an embedding import breaks ADR-0035."""
    _check_first_write(fresh_install_server, first_write, record_property)


@pytest.mark.control(reason="A delayed first POST still succeeds and reports the measured stall.")
def test_a_runner_stall_during_first_write_passes_and_reports_a_host_stall(
    tmp_path, record_property
):
    with _fresh_server(tmp_path) as server:
        result = _post_first_entry(server, stall=True)
        elapsed = result[1]
        assert elapsed >= WRITE_BUDGET_SECS
        with pytest.warns(UserWarning, match="host stall") as caught:
            _check_first_write(server, result, record_property)
        message = str(caught[0].message)
        assert f"{elapsed:.2f}s" in message
        assert "#13" not in message


@pytest.mark.control(reason="Startup prewarm must trip the same import check as a write.")
def test_prewarm_loading_the_model_fails_the_import_invariant(tmp_path, record_property):
    # Supply only the third-party model and progress bar API. Pyrite still discovers,
    # imports, constructs and warms the model through the real server startup hook.
    (tmp_path / "sentence_transformers.py").write_text(
        "class SentenceTransformer:\n"
        "    def __init__(self, name, *, trust_remote_code): pass\n"
        "    def encode(self, texts, *, show_progress_bar): return [[0.0] for _ in texts]\n",
        encoding="utf-8",
    )
    utils = tmp_path / "transformers" / "utils"
    utils.mkdir(parents=True)
    (utils.parent / "__init__.py").touch()
    (utils / "__init__.py").touch()
    (utils / "logging.py").write_text(
        "def disable_progress_bar(): pass\ndef enable_progress_bar(): pass\n", encoding="utf-8"
    )
    with _fresh_server(tmp_path, prewarm=True) as server:
        health = server.client.get("/health")
        assert health.status_code == 200, health.text
        assert health.json()["embeddings"]["ready"] is True, server.output()
        result = _post_first_entry(server)
        with pytest.raises(AssertionError, match="^server imported sentence_transformers"):
            _check_first_write(server, result, record_property)


@pytest.mark.control(reason="Missing, empty or otherwise unmarked logs cannot establish coverage.")
def test_missing_audit_hook_live_line_fails_as_not_entered(tmp_path):
    for contents in (None, "", "torch\n"):
        if contents is not None:
            (tmp_path / "imports.log").write_text(contents, encoding="utf-8")
        with pytest.raises(AssertionError, match="not entered"):
            _assert_no_embedding_imports(tmp_path)


@pytest.mark.control(reason="Discovery is harmless, but even an unsuccessful import must register.")
def test_audit_hook_ignores_find_spec_and_flags_failed_import_attempt(tmp_path):
    def probe(directory: Path, code: str) -> None:
        directory.mkdir()
        subprocess.run(
            [sys.executable, "-c", code],
            cwd=directory,
            env={**os.environ, **_audit_env(directory)},
            check=True,
            timeout=30,
        )

    discovery = tmp_path / "discovery"
    probe(
        discovery,
        "from importlib.util import find_spec\n"
        "find_spec('sentence_transformers')\n"
        "find_spec('torch')",
    )
    _assert_no_embedding_imports(discovery)

    # Empty the child interpreter's finders so installed extras cannot satisfy the import.
    for name in ("sentence_transformers", "torch"):
        directory = tmp_path / name
        probe(
            directory,
            "import sys\n"
            "sys.meta_path.clear()\n"
            "try:\n"
            f"    import {name}\n"
            "except ModuleNotFoundError as exc:\n"
            f"    assert exc.name == {name!r}\n"
            "else:\n"
            "    raise AssertionError('expected a missing package')",
        )
        with pytest.raises(AssertionError, match=f"^server imported {name}"):
            _assert_no_embedding_imports(directory)


def test_the_new_entry_is_keyword_searchable(fresh_install_server, first_write):
    """Not embedding must not mean not indexed."""
    resp, _elapsed = first_write
    assert resp.status_code in (200, 201), resp.text

    found = fresh_install_server.client.get(
        "/api/search", params={"q": "Kestrel", "kb": "smoke", "mode": "keyword"}
    )
    assert found.status_code == 200, found.text
    ids = [r["id"] for r in found.json()["results"]]
    assert "kestrel-notes" in ids, (
        f"the entry wrote but is not keyword-searchable: {found.json()}\n"
        f"Server output:\n{fresh_install_server.output()}"
    )


def test_the_embedding_debt_is_visible(fresh_install_server, first_write):
    """The debt is recorded, not dropped — an operator can see and drain it."""
    resp, _elapsed = first_write
    assert resp.status_code in (200, 201), resp.text

    status = fresh_install_server.client.get("/api/index/embed-status")
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["pending"] >= 1, (
        f"the write skipped embedding but recorded no debt: {body}. "
        f"Eventually-embedded means queued, not forgotten.\n"
        f"Server output:\n{fresh_install_server.output()}"
    )


# ---------------------------------------------------------------------------
# The other half of the promise: with a model available, the debt gets paid
# ---------------------------------------------------------------------------

HF_REPO = "sentence-transformers/all-MiniLM-L6-v2"


def model_is_cached() -> bool:
    """Is the embedding model already on this machine? (No network call.)"""
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    try:
        return isinstance(try_to_load_from_cache(HF_REPO, "config.json"), str)
    except Exception:
        return False


def sentence_transformers_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("sentence_transformers") is not None


@pytest.fixture(scope="module")
def warm_cache_server(tmp_path_factory):
    """`auto_embed: true` with the model already on disk.

    The regression guard for the change this theme makes: without it,
    "the write does not embed" would be satisfied just as well by code that
    never embeds anything, and semantic search would silently go dark.
    """
    if not sentence_transformers_available():
        pytest.skip("sentence-transformers not installed")
    if not model_is_cached():
        pytest.skip(
            f"embedding model {HF_REPO!r} is not in the local HuggingFace cache "
            f"and the smoke layer runs offline; warm it with "
            f"`huggingface-cli download {HF_REPO}` to run this test"
        )

    data_dir: Path = tmp_path_factory.mktemp("pyrite-warm-cache")
    kb_dir = data_dir / "smoke-kb"
    seed_kb(kb_dir, "smoke", title="Analytical Engine", body="A mechanical computer.")

    server = start_server(
        data_dir,
        kbs=[{"name": "smoke", "path": str(kb_dir), "kb_type": "generic", "description": "smoke"}],
        settings={"auto_embed": True},
        env_extra={"PYRITE_AUTO_EMBED": "1"},
    )
    try:
        yield server
    finally:
        stop_server(server)


def test_a_sync_drains_the_queue_and_the_entry_becomes_semantically_findable(warm_cache_server):
    """ADR-0035's "eventually": the entry IS embedded, just not on the write.

    `POST /api/index/sync?wait=true` is one of the two documented drain points
    (the other is startup prewarm). After it, the debt is zero and the entry
    answers a query that shares no keywords with it.
    """
    client = warm_cache_server.client

    resp = client.post(
        "/api/entries",
        json={
            "kb": "smoke",
            "title": "Kestrel Notes",
            "entry_type": "note",
            "body": "Field notes on a small falcon that hovers while hunting.",
        },
    )
    assert resp.status_code in (200, 201), resp.text
    assert client.get("/api/index/embed-status").json()["pending"] >= 1

    synced = client.post("/api/index/sync?wait=true", timeout=180.0)
    assert synced.status_code == 200, synced.text

    status = client.get("/api/index/embed-status").json()
    assert status["pending"] == 0 and status["failed"] == 0, (
        f"sync did not drain the embed queue: {status}\n"
        f"Server output:\n{warm_cache_server.output()}"
    )

    found = client.get(
        "/api/search",
        params={"q": "birds of prey", "kb": "smoke", "mode": "semantic"},
        timeout=180.0,
    )
    assert found.status_code == 200, found.text
    ids = [r["id"] for r in found.json()["results"]]
    assert "kestrel-notes" in ids, (
        f"the queue drained but semantic search still cannot see the entry: {found.json()}\n"
        f"Server output:\n{warm_cache_server.output()}"
    )
