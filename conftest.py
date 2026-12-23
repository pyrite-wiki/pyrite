"""Repo-root pytest configuration, shared by tests/ and extensions/*/tests.

It cuts the suite off from two things a test must never reach: any parent
git process, and the developer's own Pyrite config and index.

Under the pre-commit pytest hook the suite runs as a child of `git commit`,
which exports GIT_DIR, GIT_INDEX_FILE and GIT_AUTHOR_* pointing at the real
repository. GIT_DIR beats `cwd`, so a fixture that runs `git config user.name
Test` inside its tmp_path writes to the developer's own .git/config. That is
how this repo authored 39 commits as "Test <test@test.com>", leaked a
`test/alice` branch and worktree, and failed test_kb_commit only under the
hook. Guarding per file (test_worktree_service._clean_git_env) did not hold,
because the next git-using test file did not know to copy it.

This runs at conftest import, before collection, so module- and session-scoped
fixtures are covered too. tests/test_git_env_isolation.py is the canary.
"""

import atexit
import os
import shutil
import sys
import tempfile
import warnings
from pathlib import Path

import pytest

# Identity and repository-location variables git exports to hook subprocesses.
# Everything GIT_* is dropped except the few that only tune behaviour.
_KEEP = frozenset({"GIT_TERMINAL_PROMPT", "GIT_PAGER", "GIT_EDITOR", "GIT_SSH_COMMAND"})


def _check_checkout_imports() -> None:
    """Refuse to run tests against packages from a different checkout."""
    if os.environ.get("PYRITE_SKIP_CHECKOUT_IMPORTS") == "1":
        return

    from scripts.check_checkout_imports import check

    root = Path(__file__).resolve().parent
    failures = check(root)
    if failures:
        details = "\n".join(failures)
        raise pytest.UsageError(
            "Checkout import isolation failed:\n"
            f"{details}\n"
            "Run scripts/setup-checkout.sh for this checkout; do not share its editable venv.\n"
            "Set PYRITE_SKIP_CHECKOUT_IMPORTS=1 only for an environment with non-editable installs."
        )


def _isolate_git_environment() -> None:
    for var in [v for v in os.environ if v.startswith("GIT_") and v not in _KEEP]:
        del os.environ[var]

    # Point global/system config at a private file so tests neither read the
    # developer's ~/.gitconfig (signing keys, hooksPath, templates) nor depend
    # on it for an identity. init.defaultBranch is pinned because GitService
    # hardcodes "main" and bare `git init` follows the host's setting.
    config_dir = Path(tempfile.mkdtemp(prefix="pyrite-test-gitconfig-"))
    atexit.register(shutil.rmtree, config_dir, ignore_errors=True)
    global_config = config_dir / "gitconfig"
    global_config.write_text(
        "[user]\n\tname = Pyrite Test Suite\n\temail = test-suite@pyrite.invalid\n"
        "[init]\n\tdefaultBranch = main\n"
        "[commit]\n\tgpgsign = false\n"
        "[tag]\n\tgpgsign = false\n"
    )
    os.environ["GIT_CONFIG_GLOBAL"] = str(global_config)
    os.environ["GIT_CONFIG_SYSTEM"] = os.devnull
    os.environ["GIT_TERMINAL_PROMPT"] = "0"


_isolate_git_environment()


def _isolate_pyrite_config_environment() -> None:
    """Point every Pyrite default path at a session temp dir, for children too.

    tests/conftest.py's autouse `_isolate_global_config` patches CONFIG_DIR
    in-process only. A `pyrite`, `pyrite-admin` or `python -c` child process
    does not inherit a monkeypatch, so it read and wrote the real ~/.pyrite --
    and on 2026-09-23 a test-shaped write (`knowledge_bases: []`, an index in a
    TemporaryDirectory) emptied a user's ~50-KB registry through a symlinked
    ~/.pyrite/config.yaml (#377). Environment variables are inherited, so set
    them here, at conftest import: before pyrite.config computes CONFIG_DIR,
    before any fixture, for tests/ and extensions/*/tests alike. Overwrites
    whatever the developer's shell exported, deliberately.

    tests/test_config_isolation.py is the canary.
    """
    session_dir = Path(tempfile.mkdtemp(prefix="pyrite-test-config-")).resolve()
    atexit.register(shutil.rmtree, session_dir, ignore_errors=True)
    os.environ["PYRITE_CONFIG_DIR"] = str(session_dir)
    # Not PYRITE_DATA_DIR: it overrides an explicit `settings.index_path` in
    # every in-process load_config and wins over PYRITE_CONFIG_DIR when the
    # config dir is resolved, which would hide precedence bugs. The index and
    # repos default beside config.yaml, so PYRITE_CONFIG_DIR alone isolates
    # them. A value from the developer's shell would escape it: clear that.
    os.environ.pop("PYRITE_DATA_DIR", None)


_isolate_pyrite_config_environment()


_check_checkout_imports()


def _isolate_hypothesis_storage() -> None:
    """Keep Hypothesis's cache out of the checkout.

    Hypothesis writes ``<cwd>/.hypothesis/constants`` even when a test sets
    ``database=None``, and a test that lists the repository root while other
    xdist workers run then sees it appear (#708's CI, 2026-10-03).
    tests/test_suite_writes_outside_checkout.py is the canary.
    """
    from hypothesis.configuration import set_hypothesis_home_dir

    home = Path(tempfile.mkdtemp(prefix="pyrite-test-hypothesis-"))
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    set_hypothesis_home_dir(home)


_isolate_hypothesis_storage()


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Apply path/node-id markers from their single-source mappings.

    - `experimental` (#657): tests/experimental_surface.py
    - `tooling` (#2066): tests/tooling_surface.py
    - `pins` (#2113/#2120): tests/pins_surface.py
    - `wide` / `wide_selected` (#2114): tests/wide_surface.py

    tryfirst so each marker is on every item before ``-m`` deselects (the mark
    plugin's own collection_modifyitems), whichever order plugins registered in.
    """
    from tests.experimental_surface import is_experimental
    from tests.pins_surface import is_pin
    from tests.tooling_surface import is_tooling
    from tests.wide_surface import is_wide, wide_selected_files

    marker = pytest.mark.experimental
    tooling = pytest.mark.tooling
    pins = pytest.mark.pins
    wide = pytest.mark.wide
    wide_selected = pytest.mark.wide_selected
    selected_wide = wide_selected_files()
    # ADR-0054: slack in a ratchet list is the weekly tighten job's, not the PR's.
    # Read the variable here, not through tests._ratchet: a sandboxed pytest run
    # (tests/test_experimental_surface.py) loads this conftest without the tests package.
    tighten_env = "PYRITE_RATCHET_TIGHTEN"  # keep equal to tests._ratchet.TIGHTEN_ENV
    slack_skip = pytest.mark.skip(
        reason=f"ratchet slack is tightened by the weekly job (ADR-0054); set {tighten_env} to run"
    )
    tightening = bool(os.environ.get(tighten_env, "").strip())
    for item in items:
        if is_experimental(item.nodeid):
            item.add_marker(marker)
        # #2066: process-tooling tests, from tests/tooling_surface.py.
        if is_tooling(item.nodeid):
            item.add_marker(tooling)
        # #2113/#2120: protected pins layer, from tests/pins_surface.py.
        if is_pin(item.nodeid):
            item.add_marker(pins)
        # #2114: wide surface-walk tier, from tests/wide_surface.py.
        if is_wide(item.nodeid):
            item.add_marker(wide)
            if item.nodeid.split("::", 1)[0] in selected_wide:
                item.add_marker(wide_selected)
        if not tightening and item.get_closest_marker("ratchet_slack"):
            item.add_marker(slack_skip)


def _deselects_experimental(config) -> bool:
    """Does this run's -m leave experimental tests out (the core run)?"""
    from _pytest.mark.expression import Expression

    expr = config.getoption("markexpr", "") or ""
    if not expr:
        return False
    try:
        compiled = Expression.compile(expr)
    except Exception:  # noqa: BLE001 - pytest reports a bad -m itself
        return False
    # A test whose only marker is `experimental`: is it selected?
    return not compiled.evaluate(lambda name, **_: name == "experimental")


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    """A module that fails to import cannot be marked, so it would stop the
    core run for a broken experimental feature (#657). When the run leaves
    experimental tests out and the mapping says EVERY test in the file is
    experimental (`wholly_experimental_file`), the error is a warning here;
    the `experimental` job still reports it as a failure of that file. A file
    with any core or security case still stops the run."""
    report = yield
    if not (report.failed and isinstance(collector, pytest.Module)):
        return report
    if not _deselects_experimental(collector.config):
        return report
    from tests.experimental_surface import wholly_experimental_file

    rel = Path(collector.path).relative_to(collector.config.rootpath).as_posix()
    if not wholly_experimental_file(rel):
        return report
    # Not collector.warn: that re-imports the module to locate the warning.
    warnings.warn_explicit(
        f"{rel} failed to collect; every test in it is experimental, so the core "
        'run continues. See the error with -m "experimental".',
        pytest.PytestWarning,
        str(collector.path),
        1,
    )
    return pytest.CollectReport(report.nodeid, "passed", None, [])


@pytest.fixture(autouse=True)
def _no_auto_embed_unless_marked(request, monkeypatch):
    """Write-time embedding is off for the suite (see tests/test_auto_embed_setting.py).

    Loading the sentence-transformers model costs ~3 s of torch import plus
    network calls to the Hugging Face hub, per process; under `-n auto` every
    worker paid it and the suite thrashed. Tests that exercise embeddings say so:
    `@pytest.mark.embeddings`. Subprocesses spawned by a test inherit the env var.
    """
    if request.node.get_closest_marker("embeddings"):
        return
    from pyrite.services.kb_service import KBService

    def _no_model(self):
        # A test that installed its own (mock) service keeps it; nothing else
        # gets one. Dataclass defaults are frozen into __init__ at class
        # creation, so patching Settings.auto_embed would not reach Settings().
        if getattr(self, "_embedding_checked", False):
            return self._embedding_svc
        self._embedding_checked = True
        return None

    monkeypatch.setattr(KBService, "_get_embedding_svc", _no_model)
    monkeypatch.setenv("PYRITE_AUTO_EMBED", "0")


@pytest.fixture(autouse=True)
def _no_embedding_model_unless_marked(request, monkeypatch):
    """A test that loads the embedding model says so with `@pytest.mark.embeddings` (#2065).

    The autouse fixture above stops the KB service from loading one on the
    write path; a CLI command that embeds (`index build`) reaches
    ``EmbeddingService._load_model`` directly and used to try the network,
    holding the runner until pytest's 600 s ceiling. The marker also lifts the
    ``HF_HUB_OFFLINE`` the test job sets, for the tests that need the weights.
    """
    if request.node.get_closest_marker("embeddings"):
        monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
        try:
            import huggingface_hub.constants as hf_constants
        except ImportError:
            pass
        else:
            # huggingface_hub reads this once at import; the env alone is not
            # enough in an xdist worker that imported it for an earlier test.
            monkeypatch.setattr(hf_constants, "HF_HUB_OFFLINE", False, raising=False)
        return
    from pyrite.services import embedding_service

    def _refuse(name: str):
        raise RuntimeError(
            f"{request.node.nodeid} tried to load the embedding model {name!r}; "
            "mark the test @pytest.mark.embeddings if it needs the model, or stub "
            "_load_model"
        )

    monkeypatch.setattr(embedding_service, "_load_model", _refuse)


@pytest.fixture(autouse=True)
def _allow_testclient_host(monkeypatch):
    """Admit TestClient's default Host, ``testserver``, on an auth-disabled app.

    A server with auth disabled answers only the hosts in
    ``pyrite.server.request_guard.LOCAL_HOSTS`` (plus configured names), and
    TestClient addresses every request to ``http://testserver``. Hundreds of
    tests build such an app and say nothing about hosts; this adds that one
    name for them, in tests only. The production default never contains it:
    ``tests/test_request_guard.py`` overrides this fixture with a no-op and
    asserts ``testserver`` gets 421.
    """
    try:
        from pyrite.server import request_guard
    except ImportError:  # server extras not installed
        return
    monkeypatch.setattr(request_guard, "LOCAL_HOSTS", request_guard.LOCAL_HOSTS | {"testserver"})


@pytest.fixture(scope="session", autouse=True)
def _session_network_git_homes():
    """The network-reach git home for the suite's own environment, built once,
    with the real ``subprocess.run``, before any test can patch it.

    Session-scoped, so it is set up ahead of every function-scoped fixture and
    ``@patch``. `_own_network_git_homes` seeds each test's cache with it.
    """
    from pyrite.utils import git_hardening

    saved = git_hardening._NETWORK_HOMES
    git_hardening._NETWORK_HOMES = {}
    try:
        git_hardening.network_home()
        built = dict(git_hardening._NETWORK_HOMES)
    finally:
        git_hardening._NETWORK_HOMES = saved
    yield built
    for home in built.values():
        shutil.rmtree(home, ignore_errors=True)


@pytest.fixture(autouse=True)
def _own_network_git_homes(monkeypatch, _session_network_git_homes):
    """Give each test its own cache of network-reach git homes, starting from
    the session's correctly built one.

    ``git_hardening.network_home()`` builds Pyrite's HOME for network-reach
    git once per process, reading the account's ``user.*`` at that moment, and
    keeps it in the module-global ``_NETWORK_HOMES``. A test that patches
    ``subprocess.run`` with a stub failing every git command
    (tests/test_git_error_disclosure.py), when it was the first to reach
    network git on its xdist worker, built that home with no identity, and the
    cache outlived its patch: every later network commit on that worker failed
    "Author identity unknown"
    (test_kb_export_read_scoping.py::test_admin_can_export_private_kb, PR
    #2480's CI). Now a stub can only spoil its own test's cache.

    Each test starts warm, as it did on a worker where an earlier test had
    built the home: tests that count or inspect ``subprocess.run`` calls
    (test_git_service.py::TestClone::test_clone_success) see only the calls
    the code under test makes. A home a test builds for another key (its own
    HOME or identity) is removed after it.
    tests/test_network_git_identity_isolation.py is the canary.
    """
    from pyrite.utils import git_hardening

    homes: dict[tuple, str] = dict(_session_network_git_homes)
    monkeypatch.setattr(git_hardening, "_NETWORK_HOMES", homes)
    yield
    shared = set(_session_network_git_homes.values())
    for home in homes.values():
        if home not in shared:
            shutil.rmtree(home, ignore_errors=True)


_TEST_BCRYPT_ROUNDS = 4  # bcrypt's minimum; production uses gensalt()'s default, 12


@pytest.fixture(autouse=True, scope="session")
def _cheap_password_hashing():
    """Hash passwords at bcrypt cost 4 in tests, not the production 12 (tests-t2a).

    At cost 12 bcrypt was ~75% of the time in the big scoping files: every
    ``create_user`` / ``register`` pays one hash and it is pure CPU, so it
    degrades worst under load. This is the one place the test cost is set
    (tests/test_test_rules.py pins that); production code reads no switch.

    Session-scoped, because a module's or class's own fixture that creates its
    users runs before any function-scoped one: those paid cost 12 (#2695).

    It swaps the module's ``_bcrypt`` for a shim whose ``gensalt`` defaults to
    cost 4, so only ``pyrite.services.auth_service`` is affected (the real
    bcrypt module, and anything else importing it, is untouched), and swaps
    the login timing-equalizer's dummy hash for a cost-4 one so a miss costs
    what a hit costs. ``checkpw`` reads the cost out of the stored hash, so
    verification is unchanged.

    A test that asserts the hash format or cost says so:
    ``@pytest.mark.production_bcrypt_cost`` (tests/test_auth_service.py).
    Yields what production has in place of the shim, for that marker.
    """
    try:
        from pyrite.services import auth_service
    except ImportError:  # server extras (bcrypt) not installed
        yield None
        return
    real = auth_service._bcrypt

    class _CheapBcrypt:
        def gensalt(self, rounds: int = _TEST_BCRYPT_ROUNDS, prefix: bytes = b"2b"):
            return real.gensalt(rounds, prefix)

        def __getattr__(self, name):
            return getattr(real, name)

    shim = _CheapBcrypt()
    dummy = real.hashpw(b"dummy-password", shim.gensalt()).decode()
    production = {"_bcrypt": real, "_DUMMY_PASSWORD_HASH": auth_service._DUMMY_PASSWORD_HASH}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(auth_service, "_bcrypt", shim)
        patch.setattr(auth_service, "_DUMMY_PASSWORD_HASH", dummy)
        yield production


@pytest.fixture(autouse=True)
def _production_password_hashing(request, _cheap_password_hashing, monkeypatch):
    """Undo ``_cheap_password_hashing`` for ``@pytest.mark.production_bcrypt_cost``.

    For the marked test and its function-scoped fixtures only: a module's or class's
    fixture has run by then, at the test cost. Such a test hashes its own passwords.
    """
    if request.node.get_closest_marker("production_bcrypt_cost"):
        from pyrite.services import auth_service

        for name, value in _cheap_password_hashing.items():
            monkeypatch.setattr(auth_service, name, value)


def clear_fastapi_caches() -> int:
    """Empty every ``functools`` cache in the loaded ``fastapi`` modules (#1098).

    FastAPI caches each dependency and endpoint callable it classifies in
    module-level ``lru_cache``s (``fastapi/dependencies/models.py``), holding
    the callable strongly. ``create_app()`` defines its dependencies as
    closures over the app, and fixtures add ``lambda: db`` overrides, so every
    test-built app, with its routes, schemas and ``PyriteDB``s, stayed alive
    until 4,096 entries were evicted: 2.5 GB over 885 tests, and a 4-5 GB
    xdist worker killed by the OOM killer. Clearing only costs FastAPI a
    reclassification. The caches are found by walking the modules, not named,
    so a FastAPI release that renames one is still covered; the number cleared
    is returned so tests/test_test_process_memory_is_bounded.py can fail when
    a release moves them out of reach.
    """
    cleared = 0
    for name, module in list(sys.modules.items()):
        if module is None or not (name == "fastapi" or name.startswith("fastapi.")):
            continue
        for value in list(vars(module).values()):
            if callable(getattr(value, "cache_clear", None)) and hasattr(value, "cache_info"):
                value.cache_clear()
                cleared += 1
    return cleared


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item, nextitem):
    """Free the apps this test built, after every fixture has finalized (#1098).

    trylast, so a fixture that still reads an app while it tears down is done
    first. Module- and session-scoped app fixtures keep their apps: FastAPI
    reclassifies on the next request. A process without fastapi has nothing to
    clear.
    """
    clear_fastapi_caches()
