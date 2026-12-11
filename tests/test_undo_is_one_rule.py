"""One rule for undoing a partial operation: the shared ``UndoLog``.

Property: a multi-step operation records exactly what it created, and its
undo removes only those things. Something that existed before the call is
never removed, renamed or rewritten by the undo, including when the
operation fails partway or loses a race with a concurrent writer. Every undo
step that does not complete is named in the answer (``left_behind``, labels
with no server path). A host resource (a GitHub fork) has no undo step at
all: it is only ever named.

``kb/design.md`` principle 8 (one enforcement point, and a test that fails
when new code goes around it), principle 3 (a failed undo is reported) and
the guest standard (only what this call created is removed).

Three parts:

1. The contract of ``pyrite.services.undo_log.UndoLog`` itself (small).
2. A structural ratchet over ``pyrite/`` and ``extensions/*/src``: every
   (module, function) whose exception handler or ``finally`` calls a removal
   or an undo, every ``shutil.rmtree(..., ignore_errors=True)`` and every
   ``contextlib.suppress`` around a removal is in exactly one list, with its
   counts. A new undo written by hand fails it; ``NOT_YET`` (the sites a
   later slice migrates) can only shrink. A second check: no module deletes a
   repository on a host, and ``UndoLog.record_host`` takes no callable.
3. Behavioural (medium): the table of operations equals the set of functions
   that construct an ``UndoLog`` (found by AST), so a new user must add its
   case. For each, a fault after the Nth record (every N, an ``Exception`` or
   an interrupt) leaves the world as it was; one failing undo step is
   answered ``REGISTRATION_INCOMPLETE`` naming exactly that step; and a thing
   another writer made first is left in place.

Limits of the ratchet:

- It finds a removal by the called name: a fixed list (``REMOVALS``, below)
  plus any lowercase name holding ``undo``, ``unwind`` or ``rollback``, and
  ``DELETE FROM`` in a string. It misses removal verbs outside that list
  (``delete_*``, ``forget_*`` other than ``_forget_new_row``, ``revoke_*``, a
  bare ``.delete``, ``session.delete``) and a removal behind a neutrally
  named helper.
- It finds undo code inside a handler or ``finally`` only, not a
  hand-written undo outside any handler.
- It cannot find an operation that has no undo at all (``ensure_worktree``,
  the init and extension scaffolds).
"""

from __future__ import annotations

import ast
import inspect
import logging
from collections import Counter
from pathlib import Path

import pytest

from pyrite.exceptions import RegistrationIncompleteError
from pyrite.services.undo_log import WITHHELD_LABEL, UndoKept, UndoLog, UndoReport
from tests import test_subscribe_is_all_or_nothing as all_or_nothing
from tests.test_subscribe_is_all_or_nothing import (
    EXISTING,
    FORK_NAME,
    SUBSCRIBE_NAME,
    _fork,
    _subscribe,
    faulted,
)

#: The subscribe/fork world: a real git clone, a real SQLite index, config.
env = all_or_nothing.env

REPO = Path(__file__).resolve().parent.parent
ROOTS = [REPO / "pyrite", *sorted((REPO / "extensions").glob("*/src"))]


class InjectedError(RuntimeError):
    pass


# ===========================================================================
# 1. The contract
# ===========================================================================


def _step(trace: list, name: str, *, raises: BaseException | None = None):
    def run():
        trace.append(name)
        if raises is not None:
            raise raises

    return run


def test_undo_runs_every_step_in_reverse_record_order():
    trace: list = []
    log = UndoLog()
    for name in ("first", "second", "third"):
        log.record(name, _step(trace, name))

    report = log.undo()

    assert trace == ["third", "second", "first"]
    assert report == UndoReport(left_behind=[], on_host=[])


def test_a_failing_step_is_named_and_the_others_still_run():
    trace: list = []
    log = UndoLog()
    log.record("a", _step(trace, "a"))
    log.record("b", _step(trace, "b", raises=OSError("will not go")))
    log.record("c", _step(trace, "c"))

    report = log.undo()  # never raises

    assert trace == ["c", "b", "a"]
    assert report.left_behind == ["b"]


def test_a_step_that_finds_its_thing_changed_keeps_it_and_does_not_report_it(caplog):
    log = UndoLog()
    log.record("folder x", _step([], "x", raises=UndoKept("no longer empty")))

    with caplog.at_level(logging.INFO, logger="pyrite.services.undo_log"):
        report = log.undo()

    assert report.left_behind == [], "kept: it is no longer this call's"
    assert "folder x" in caplog.text, "but it is logged"


def test_undo_runs_each_step_once():
    trace: list = []
    log = UndoLog()
    log.record("a", _step(trace, "a"))

    log.undo()
    second = log.undo()

    assert trace == ["a"]
    assert second.left_behind == []


def test_before_undo_runs_first_and_its_failure_is_named():
    trace: list = []
    log = UndoLog(
        before_undo=("uncommitted changes", _step(trace, "rollback", raises=InjectedError()))
    )
    log.record("a", _step(trace, "a"))

    report = log.undo()

    assert trace == ["rollback", "a"]
    assert report.left_behind == ["uncommitted changes"]


def test_a_host_resource_has_no_undo_step_and_is_always_named():
    params = list(inspect.signature(UndoLog.record_host).parameters)
    assert params == ["self", "label"], "nothing can delete a host resource through the log"
    log = UndoLog()
    log.record_host("fork me/notes on GitHub")

    report = log.undo()

    assert report.left_behind == []
    assert report.on_host == ["fork me/notes on GitHub"]


@pytest.mark.parametrize(
    "label", ["/srv/workspace/x", "folder /srv/workspace/x", "C:\\work\\x", "folder ~/x"]
)
def test_a_label_that_looks_like_a_server_path_is_withheld_and_the_thing_still_undone(label):
    trace: list = []
    log = UndoLog()
    log.record(label, _step(trace, "made", raises=OSError()))
    log.record_host(label)

    report = log.undo()

    assert trace == ["made"], "withholding the label never strands what was made"
    assert report.left_behind == [WITHHELD_LABEL]
    assert report.on_host == [WITHHELD_LABEL]
    assert "/srv" not in repr(report) and "work" not in repr(report)


def test_a_unit_whose_undo_completes_re_raises_the_original():
    log = UndoLog()
    with pytest.raises(InjectedError):
        with log.unit("thing"):
            log.record("a", lambda: None)
            raise InjectedError("cause")


def test_a_unit_whose_undo_leaves_something_answers_incomplete_chained_from_the_cause():
    log = UndoLog()
    with pytest.raises(RegistrationIncompleteError) as raised:
        with log.unit("thing"):
            log.record("row thing", _step([], "row", raises=OSError()))
            log.record_host("fork o/r on GitHub")
            raise InjectedError("cause")

    assert raised.value.error_code == "REGISTRATION_INCOMPLETE"
    # Local remains only: a host resource is reported by the caller, never
    # listed among what must be removed before a retry.
    assert raised.value.left_behind == ["row thing"]
    assert isinstance(raised.value.__cause__, InjectedError)


def test_a_host_resource_alone_never_makes_a_unit_incomplete():
    """Everything local undone, only a host resource named: the original is
    re-raised (the caller names the host resource), not an incomplete error."""
    log = UndoLog()
    with pytest.raises(InjectedError):
        with log.unit("thing"):
            log.record("a", lambda: None)
            log.record_host("fork o/r on GitHub")
            raise InjectedError("cause")
    assert log.on_host == ["fork o/r on GitHub"]


def test_a_unit_takes_its_error_class_from_the_caller():
    class OtherIncompleteError(RegistrationIncompleteError):
        error_code = "OTHER_INCOMPLETE"

    log = UndoLog()
    with pytest.raises(OtherIncompleteError):
        with log.unit("thing", error=OtherIncompleteError):
            log.record("x", _step([], "x", raises=OSError()))
            raise InjectedError


def test_an_interrupt_in_a_unit_undoes_and_propagates_unchanged():
    trace: list = []
    log = UndoLog()
    with pytest.raises(KeyboardInterrupt):
        with log.unit("thing"):
            log.record("a", _step(trace, "a", raises=OSError()))
            raise KeyboardInterrupt

    assert trace == ["a"]


def test_a_unit_that_completes_undoes_nothing():
    trace: list = []
    log = UndoLog()
    with log.unit("thing"):
        log.record("a", _step(trace, "a"))

    assert trace == []


# ===========================================================================
# 2. The structural ratchet
# ===========================================================================

#: Calls that remove something, or undo or roll back something, by name.
REMOVALS = frozenset(
    {
        "rmtree",
        "rmdir",
        "unlink",
        "remove",
        "removedirs",
        "unregister_kb",
        "remove_kb",
        "delete_repo",
        "delete_repo_by_id",
        "force_expire_kb",
        "remove_empty_folder",
        "unlink_unchanged",
        "_forget_new_row",
    }
)

Site = tuple[str, str]
Entry = tuple[dict[str, int], str]


def _called(func: ast.AST) -> str | None:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _is_removal(name: str | None) -> bool:
    if name is None:
        return False
    if name in REMOVALS:
        return True
    # A function or method by its verb; a class (``UndoKept``) is not a call to undo.
    return not name[:1].isupper() and any(w in name.lower() for w in ("undo", "unwind", "rollback"))


def _removal_kinds(nodes: list[ast.stmt]) -> Counter:
    kinds: Counter = Counter()
    for node in nodes:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and _is_removal(_called(sub.func)):
                kinds[_called(sub.func)] += 1
            elif (
                isinstance(sub, ast.Constant)
                and isinstance(sub.value, str)
                and "DELETE FROM" in sub.value.upper()
            ):
                kinds["DELETE FROM"] += 1
    return kinds


class _Scoped(ast.NodeVisitor):
    """Tracks the enclosing ``Class.function`` name of each node."""

    def __init__(self, module: str):
        self.module = module
        self.scope: list[str] = []

    def _enter(self, node):
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = _enter  # noqa: N815
    visit_AsyncFunctionDef = _enter  # noqa: N815
    visit_ClassDef = _enter  # noqa: N815


class _Finder(_Scoped):
    def __init__(self, module: str, found: dict[Site, Counter]):
        super().__init__(module)
        self.found = found

    def _add(self, kinds: Counter) -> None:
        if kinds:
            site = (self.module, ".".join(self.scope) or "<module>")
            self.found.setdefault(site, Counter()).update(kinds)

    def visit_Try(self, node):
        for handler in node.handlers:
            kinds = _removal_kinds(handler.body)
            if kinds and handler.type is not None and _called(handler.type) == "BaseException":
                kinds["except BaseException"] += 1
            self._add(kinds)
        self._add(_removal_kinds(node.finalbody))
        self.generic_visit(node)

    visit_TryStar = visit_Try  # noqa: N815

    def visit_Call(self, node):
        if _called(node.func) == "rmtree" and any(
            k.arg == "ignore_errors"
            and not (isinstance(k.value, ast.Constant) and not k.value.value)
            for k in node.keywords
        ):
            self._add(Counter({"rmtree(ignore_errors)": 1}))
        self.generic_visit(node)

    def visit_With(self, node):
        for item in node.items:
            expr = item.context_expr
            if isinstance(expr, ast.Call) and _called(expr.func) == "suppress":
                kinds = _removal_kinds(node.body)
                self._add(Counter({f"suppress:{k}": n for k, n in kinds.items()}))
        self.generic_visit(node)


def _sites_in(module: str, source: str) -> dict[Site, Counter]:
    found: dict[Site, Counter] = {}
    _Finder(module, found).visit(ast.parse(source))
    return found


def _modules():
    for root in ROOTS:
        for path in sorted(root.rglob("*.py")):
            yield str(path.relative_to(REPO)), path.read_text(encoding="utf-8")


def _all_sites() -> dict[Site, Counter]:
    found: dict[Site, Counter] = {}
    for module, source in _modules():
        for site, kinds in _sites_in(module, source).items():
            found.setdefault(site, Counter()).update(kinds)
    return found


#: The helper itself: the only place an undo runs from a handler.
UNDO_LOG: dict[Site, Entry] = {
    ("pyrite/services/undo_log.py", "UndoLog.unit"): (
        {"undo": 2, "except BaseException": 1},
        "the one unit: undo on a fault, then answer or re-raise",
    ),
}

#: Not yet on the helper: later slices of the undo rule migrate these. Only shrinks.
NOT_YET: dict[Site, Entry] = {
    ("pyrite/services/kb_registry_service.py", "KBRegistryService.add_kb"): (
        {"undo": 1, "_forget_new_row": 1, "except BaseException": 1},
        "slice 2: KB registration",
    ),
    ("pyrite/services/ephemeral_service.py", "EphemeralKBService.create_ephemeral_kb"): (
        {"rmtree": 1, "except BaseException": 1, "rmtree(ignore_errors)": 1},
        "slice 3: ephemeral create",
    ),
    ("pyrite/services/ephemeral_service.py", "EphemeralKBService._register"): (
        {"remove_kb": 1, "unregister_kb": 1, "except BaseException": 1},
        "slice 3: ephemeral create",
    ),
    ("pyrite/services/ephemeral_service.py", "EphemeralKBService._remove_dir"): (
        {"rmtree(ignore_errors)": 1},
        "slice 3: ephemeral create",
    ),
    ("pyrite/services/auth_service.py", "AuthService.create_user_ephemeral_kb"): (
        {"force_expire_kb": 1, "except BaseException": 1},
        "slice 3: ephemeral create over REST",
    ),
    ("pyrite/cli/mcp_setup_command.py", "_setup_file"): (
        {"rmdir": 1, "except BaseException": 1, "suppress:rmdir": 1},
        "slice 4: records absence, not creation; local only",
    ),
    ("pyrite/services/index_backup.py", "backup_index"): (
        {"unlink": 1},
        "slice 4: records absence, not creation; local only",
    ),
}

#: Puts back a value it changed (a transaction rollback); not a creation.
RESTORE: dict[Site, Entry] = {
    ("pyrite/services/kb_registry_service.py", "KBRegistryService.update_kb"): (
        {"rollback": 1, "except BaseException": 1},
        "default_role restore and rollback",
    ),
    ("pyrite/services/auth_service.py", "AuthService._create_local_user"): (
        {"rollback": 1},
        "transaction rollback",
    ),
    ("pyrite/services/auth_service.py", "AuthService._create_session"): (
        {"rollback": 1},
        "transaction rollback",
    ),
    ("pyrite/services/export_service.py", "ExportService.commit_kb"): (
        {"rollback": 1},
        "transaction rollback",
    ),
    ("pyrite/storage/backends/base_backend.py", "BaseBackend.upsert_entry"): (
        {"rollback": 1},
        "transaction rollback",
    ),
    ("pyrite/storage/connection.py", "ConnectionMixin.transaction"): (
        {"rollback": 1},
        "transaction rollback",
    ),
    ("pyrite/storage/kb_ops.py", "KBOpsMixin._record_private_policy"): (
        {"rollback": 1},
        "transaction rollback",
    ),
    ("pyrite/storage/kb_ops.py", "KBOpsMixin.insert_new_kb"): (
        {"rollback": 1},
        "transaction rollback of the insert-only claim",
    ),
    ("pyrite/storage/kb_ops.py", "KBOpsMixin.merge_registered_kbs"): (
        {"rollback": 1},
        "transaction rollback",
    ),
    ("pyrite/storage/migrations.py", "MigrationManager._apply_migration"): (
        {"rollback": 1},
        "transaction rollback",
    ),
    ("pyrite/storage/user_ops.py", "UserOpsMixin.insert_new_repo"): (
        {"rollback": 1},
        "transaction rollback of the insert-only claim",
    ),
    ("pyrite/services/kb_service.py", "KBService.claim_entry"): (
        {"_undo_claim_swap": 3},
        "puts the index row back to what the task file says when the claim's file write did not happen",
    ),
    ("pyrite/services/kb_service.py", "KBService._index_published_row"): (
        {"rollback": 1},
        "transaction rollback",
    ),
    ("pyrite/services/kb_service.py", "KBService._rebuild_claim_row"): (
        {"rollback": 1},
        "transaction rollback",
    ),
}

#: The temp file or descriptor of one write, never visible state.
SCRATCH: dict[Site, Entry] = {
    ("pyrite/services/git_service.py", "GitService.commit"): (
        {"unlink": 1, "suppress:unlink": 1},
        "the commit's temp pathspec listing",
    ),
    ("pyrite/utils/kb_files.py", "Folder.link_exclusive"): (
        {"remove": 1, "except BaseException": 1, "suppress:remove": 1},
        "the temp name of one exclusive publish",
    ),
    ("pyrite/utils/kb_files.py", "Folder.unlink_published"): (
        {"unlink": 1},
        "the temp name after a publish",
    ),
    ("pyrite/utils/kb_files.py", "Folder.write_temp"): (
        {"remove": 2, "except BaseException": 1},
        "the temp file of one write",
    ),
    ("pyrite/utils/kb_files.py", "KBFiles.move"): (
        {"unlink": 1, "except BaseException": 1},
        "the temp name of one move",
    ),
    ("pyrite/utils/kb_files.py", "KBFiles.move_bytes"): (
        {"remove": 1, "except BaseException": 1},
        "the temp name of one move",
    ),
    ("pyrite/utils/kb_files.py", "KBFiles.write_bytes"): (
        {"remove": 1, "except BaseException": 1},
        "the temp name of one write",
    ),
    ("pyrite/utils/private_files.py", "write_private_text"): (
        {"unlink": 1, "except BaseException": 1},
        "the temp file of one write",
    ),
}

#: The operation itself removes.
IS_A_DELETE: dict[Site, Entry] = {
    ("pyrite/storage/document_manager.py", "DocumentManager._remove_old_file"): (
        {"unlink": 1},
        "a move's old file, removed as asked",
    ),
    ("pyrite/services/worktree_service.py", "WorktreeService.delete_worktree"): (
        {"rmtree(ignore_errors)": 1},
        "deleting a worktree",
    ),
    ("pyrite/utils/kb_files.py", "Folder.remove"): (
        {"suppress:unlink": 1},
        "the remove primitive: already gone is removed",
    ),
}

#: Removes from an in-memory collection, not a file, folder, row or entry.
NOT_STATE: dict[Site, Entry] = {
    ("pyrite/services/task_service.py", "TaskService.critical_path"): (
        {"remove": 1},
        "a list's remove",
    ),
}

LISTS = {
    "UNDO_LOG": UNDO_LOG,
    "NOT_YET": NOT_YET,
    "RESTORE": RESTORE,
    "SCRATCH": SCRATCH,
    "IS_A_DELETE": IS_A_DELETE,
    "NOT_STATE": NOT_STATE,
}

#: Each list's size, pinned: NOT_YET only shrinks, by a later slice.
SIZES = {
    "UNDO_LOG": 1,
    "NOT_YET": 7,
    "RESTORE": 14,
    "SCRATCH": 8,
    "IS_A_DELETE": 3,
    "NOT_STATE": 1,
}


def test_every_site_is_in_exactly_one_list_with_its_counts():
    found = _all_sites()
    listed: dict[Site, tuple[str, dict[str, int]]] = {}
    for list_name, entries in LISTS.items():
        for site, (kinds, _reason) in entries.items():
            assert site not in listed, f"{site} is in {listed[site][0]} and {list_name}"
            listed[site] = (list_name, kinds)

    unlisted = {s: dict(k) for s, k in found.items() if s not in listed}
    assert not unlisted, (
        "an undo or removal in a handler that no list names: put it on UndoLog "
        f"(pyrite/services/undo_log.py) or classify it: {unlisted}"
    )
    stale = sorted(s for s in listed if s not in found)
    assert not stale, f"listed but no longer found (remove the entry): {stale}"
    changed = {s: (listed[s][1], dict(found[s])) for s in listed if dict(found[s]) != listed[s][1]}
    assert not changed, f"counts changed (listed, found): {changed}"


def test_each_list_size_is_pinned():
    assert {name: len(entries) for name, entries in LISTS.items()} == SIZES


def test_the_helper_is_the_only_undo_log_entry():
    assert {module for module, _ in UNDO_LOG} == {"pyrite/services/undo_log.py"}


def test_subscribe_and_fork_hold_no_hand_written_undo():
    """Slice 1: the repo service's unwind is UndoLog steps."""
    repo_sites = {s for s in _all_sites() if s[0] == "pyrite/services/repo_service.py"}
    assert repo_sites == set()


@pytest.mark.parametrize(
    "source",
    [
        "def op(p):\n    try:\n        p.mkdir()\n    except Exception:\n        p.rmdir()\n        raise\n",
        "def op(p):\n    try:\n        work()\n    finally:\n        shutil.rmtree(p)\n",
        "def op(p):\n    shutil.rmtree(p, ignore_errors=True)\n",
        "def op(p):\n    with contextlib.suppress(OSError):\n        p.unlink()\n",
        "class S:\n    def op(self):\n        try:\n            work()\n        except BaseException:\n            self._unwind_it()\n            raise\n",
        "def op(db):\n    try:\n        work()\n    except Exception:\n        db.execute('DELETE FROM kb WHERE name = 1')\n",
    ],
    ids=["rmdir-in-except", "rmtree-in-finally", "rmtree-ignore", "suppress", "unwind", "sql"],
)
def test_a_hand_written_undo_is_found(source):
    assert _sites_in("pyrite/services/new_thing.py", source), "the ratchet must see it"


# -- no delete on the host ----------------------------------------------------


def _strings_in(node: ast.AST) -> list[str]:
    return [
        s.value for s in ast.walk(node) if isinstance(s, ast.Constant) and isinstance(s.value, str)
    ]


def _host_deletes(module: str, source: str) -> list[str]:
    """Calls that would delete something through a host's HTTP API: an HTTP
    ``delete(...)`` naming a GitHub URL (a route decorator's own path, such as
    ``router.delete("/repos/...")``, is not one), or a request made with the
    DELETE method."""
    hits = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = _called(node.func)
        args = [*node.args, *(k.value for k in node.keywords)]
        strings = [s for a in args for s in _strings_in(a)]
        names = {n.id for a in args for n in ast.walk(a) if isinstance(n, ast.Name)}
        if name == "delete" and (
            any("://" in s and "github" in s.lower() for s in strings)
            or any("GITHUB" in n for n in names)
        ):
            hits.append(f"{module}:{node.lineno}")
        if name in ("request", "build_request", "stream") and any(
            s.upper() == "DELETE" for s in strings
        ):
            hits.append(f"{module}:{node.lineno}")
    return hits


def test_no_module_deletes_anything_on_the_host():
    hits = [h for module, source in _modules() for h in _host_deletes(module, source)]
    assert hits == [], "a host resource is never deleted; name it with record_host"


@pytest.mark.parametrize(
    "source",
    [
        "client.delete(f'https://api.github.com/repos/{o}/{r}')",
        "client.delete(GITHUB_API_URL + '/x')",
        "client.request('DELETE', url)",
        "client.request(method='delete', url=url)",
    ],
)
def test_a_host_delete_is_found(source):
    assert _host_deletes("pyrite/x.py", source)


# ===========================================================================
# 3. Behavioural: every operation that uses the log
# ===========================================================================


class _UndoLogUsers(_Scoped):
    def __init__(self, module: str, users: set[Site]):
        super().__init__(module)
        self.users = users

    def visit_Call(self, node):
        if _called(node.func) == "UndoLog":
            self.users.add((self.module, ".".join(self.scope)))
        self.generic_visit(node)


def _undo_log_users() -> set[Site]:
    users: set[Site] = set()
    for module, source in _modules():
        if module != "pyrite/services/undo_log.py":
            _UndoLogUsers(module, users).visit(ast.parse(source))
    return users


#: Each function that constructs an UndoLog, with the entry points that reach it.
OPERATIONS: dict[Site, tuple[str, ...]] = {
    ("pyrite/services/repo_service.py", "RepoService._clone_and_register"): ("subscribe", "fork"),
    # Opened before the host call, so the fork is named in every answer.
    ("pyrite/services/repo_service.py", "RepoService.fork_and_subscribe"): ("fork",),
}


def test_every_undo_log_user_has_its_behavioural_case():
    assert _undo_log_users() == set(OPERATIONS)


ENTRY_POINTS = list(dict.fromkeys(op for ops in OPERATIONS.values() for op in ops))

#: What a two-KB subscribe or fork records, by how many folders above the
#: clone it makes (2: the workspace root and the owner folder; 1: the owner
#: folder; 0: none). Written by hand from the property, in record order.
KBS = {"a": "kb-one", "b": "kb-two"}


def _expected_records(op: str, parents: int) -> list[str]:
    name = SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME
    owner = name.split("/")[0]
    folders = ["workspace root folder", f"workspace folder {owner}"][2 - parents :]
    return [
        *folders,
        f"workspace folder {name}",
        f"repository {name}",
        "KB kb-one (config)",
        "KB kb-one (index)",
        "KB kb-two (config)",
        "KB kb-two (index)",
    ]


def _prepare_parents(env, op: str, parents: int) -> None:
    workspace = env["config"].settings.workspace_path
    owner = (SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME).split("/")[0]
    if parents <= 1:
        workspace.mkdir(parents=True, exist_ok=True)
    if parents == 0:
        (workspace / owner).mkdir()
        (workspace / owner / "theirs.txt").write_text("not ours")


def _run(env, op: str) -> dict:
    return _subscribe(env, KBS) if op == "subscribe" else _fork(env, KBS)


def _world(env) -> dict:
    workspace = env["config"].settings.workspace_path
    return {**env["snapshot"](), "workspace_exists": workspace.exists()}


def _watch_records(monkeypatch, *, replace=None, after=None) -> list[str]:
    """Wrap UndoLog.record. Each recorded label is appended to the returned
    list; ``replace(n, label)`` may return an undo to record in place of the
    real one, and ``after(n, label)`` runs once the Nth record is made (and
    may raise: a fault after record N)."""
    labels: list[str] = []
    original = UndoLog.record

    def record(self, label, undo):
        n = len(labels) + 1
        stand_in = replace(n, label) if replace else None
        original(self, label, stand_in or undo)
        labels.append(label)
        if after:
            after(n, label)

    monkeypatch.setattr(UndoLog, "record", record)
    return labels


CASES = [
    (op, parents, n)
    for op in ENTRY_POINTS
    for parents in (2, 1, 0)
    for n in range(1, len(_expected_records(op, parents)) + 1)
]


@pytest.mark.parametrize("op", ENTRY_POINTS)
@pytest.mark.parametrize("parents", [2, 1, 0])
def test_a_complete_operation_records_exactly_what_it_created(env, monkeypatch, op, parents):
    _prepare_parents(env, op, parents)
    labels = _watch_records(monkeypatch)

    result = _run(env, op)

    assert result["success"] is True, result
    assert labels == _expected_records(op, parents)


def _fault_after(n_fault: int, exc_type: type[BaseException]):
    def after(n, label):
        if n == n_fault:
            raise exc_type("injected after record")

    return after


@pytest.mark.parametrize(("op", "parents", "n"), CASES)
def test_a_fault_after_any_record_leaves_the_world_as_it_was(env, monkeypatch, op, parents, n):
    _prepare_parents(env, op, parents)
    before = _world(env)
    _watch_records(monkeypatch, after=_fault_after(n, InjectedError))

    faulted(op, lambda: _run(env, op), raises=InjectedError)

    after = _world(env)
    for key in before:
        assert after[key] == before[key], f"{key} changed after a fault after record {n}"


@pytest.mark.parametrize("op", ENTRY_POINTS)
@pytest.mark.parametrize("n", range(1, 9))
def test_an_interrupt_after_any_record_undoes_and_propagates(env, monkeypatch, op, n):
    before = _world(env)
    _watch_records(monkeypatch, after=_fault_after(n, KeyboardInterrupt))

    with pytest.raises(KeyboardInterrupt):
        _run(env, op)

    after = _world(env)
    for key in before:
        assert after[key] == before[key], f"{key} changed after an interrupt after record {n}"


def _fail_undo_of(n_fail: int):
    def replace(n, label):
        if n != n_fail:
            return None

        def will_not_go():
            raise OSError("this undo step fails")

        return will_not_go

    return replace


def _raise_injected(*_args, **_kwargs):
    raise InjectedError("injected failure")


def _no_server_path(env, result: dict) -> None:
    assert str(env["tmp"]) not in repr(result), "a server path in the answer"


@pytest.mark.parametrize(("op", "parents", "n"), CASES)
@pytest.mark.parametrize("cause", ["fault", "refusal"])
def test_one_failing_undo_step_is_answered_incomplete_naming_exactly_that_step(
    env, monkeypatch, op, parents, n, cause
):
    """A fault, or a refusal, after every record; the Nth step's undo fails.
    What depends on it (a folder above it, no longer empty) is kept, not
    reported: it is no longer only this call's."""
    import pyrite.services.repo_service as repo_service_module
    from pyrite.services.git_service import GitService, GitOutcome

    if cause == "refusal" and op == "subscribe":
        pytest.skip("subscribe has no refusal after its last record; fork's upstream remote does")
    _prepare_parents(env, op, parents)
    labels = _watch_records(monkeypatch, replace=_fail_undo_of(n))
    if cause == "fault":
        monkeypatch.setattr(repo_service_module, "save_config", _raise_injected)
    else:
        monkeypatch.setattr(
            GitService,
            "add_remote",
            staticmethod(lambda *a, **k: GitOutcome(False, "REMOTE_ADD_FAILED", "no")),
        )

    result = _run(env, op)

    assert labels == _expected_records(op, parents)
    assert result["success"] is False
    assert result["error_code"] == "REGISTRATION_INCOMPLETE"
    assert result["left_behind"] == [labels[n - 1]]
    assert labels[n - 1] in result["error"]
    _no_server_path(env, result)


# -- another writer made it first: theirs is left in place ---------------------

STEPS = ["parent folder", "clone folder", "repository row", "KB (config)", "KB (index)"]


@pytest.mark.parametrize("op", ENTRY_POINTS)
@pytest.mark.parametrize("step", STEPS)
def test_a_thing_another_writer_made_first_is_left_in_place(env, monkeypatch, op, step):
    """For each creating step, another writer makes the thing a moment before
    this call's create (after any check). The call then fails or is refused,
    and the undo leaves their thing exactly as they made it."""
    import pyrite.services.repo_service as repo_service_module
    from pyrite.config import KBConfig

    name = SUBSCRIBE_NAME if op == "subscribe" else FORK_NAME
    owner = name.split("/")[0]
    workspace = env["config"].settings.workspace_path
    db, config = env["db"], env["config"]
    theirs_dir = env["tmp"] / "theirs-kb"
    made: list = []

    def make():
        made.append(step)
        if step == "parent folder":
            workspace.mkdir(parents=True, exist_ok=True)
            Path.mkdir(workspace / owner)
            (workspace / owner / "theirs.txt").write_text("theirs")
        elif step == "clone folder":
            (workspace / name).mkdir(parents=True)
            (workspace / name / "theirs.md").write_text("theirs")
        elif step == "repository row":
            db.register_repo(name, "/elsewhere", remote_url="https://example.com/t", owner="t")
        elif step == "KB (config)":
            theirs_dir.mkdir()
            config.add_kb(KBConfig(name="kb-two", path=theirs_dir, kb_type="generic"))
        else:
            theirs_dir.mkdir()
            db.register_kb("kb-two", "generic", str(theirs_dir))

    def theirs() -> object:
        if step == "parent folder":
            return sorted(p.name for p in (workspace / owner).iterdir())
        if step == "clone folder":
            return sorted(p.name for p in (workspace / name).iterdir())
        if step == "repository row":
            return db.get_repo(name=name)
        if step == "KB (config)":
            kb = config.get_kb("kb-two")
            return (kb.name, str(kb.path), kb.repo) if kb else None
        return [dict(r) for r in db.execute_sql("SELECT * FROM kb WHERE name = 'kb-two'")]

    as_made: list = []
    if step == "parent folder":
        # Between this call's check that the folder is missing and its mkdir.
        original_mkdir = Path.mkdir
        target = workspace / owner

        def theirs_first(self, *args, **kwargs):
            if self == target and not made:
                make()
                as_made.append(theirs())
            return original_mkdir(self, *args, **kwargs)

        monkeypatch.setattr(Path, "mkdir", theirs_first)
        # Nothing else refuses this call, so make it fail after every record.
        monkeypatch.setattr(repo_service_module, "save_config", _raise_injected)
    elif step == "repository row":
        # After the name check, before the insert-only claim.
        env["after_clone"].append(make)
        env["after_clone"].append(lambda: as_made.append(theirs()))
    else:
        # After the clone-path check, before the first write.
        users = env["svc"].user_service
        original = users.get_current_user

        def look_up_then_another_writer(*args, **kwargs):
            user = original(*args, **kwargs)
            make()
            as_made.append(theirs())
            return user

        monkeypatch.setattr(users, "get_current_user", look_up_then_another_writer)

    result = None
    try:
        result = _run(env, op)
    except InjectedError:
        assert step == "parent folder" and op == "subscribe"

    assert made == [step]
    assert theirs() == as_made[0], f"their {step} was changed or removed by the undo"
    if result is not None:
        assert result["success"] is False
        assert result.get("left_behind") is None, "theirs is not this call's to report"


@pytest.mark.parametrize("op", ENTRY_POINTS)
def test_what_existed_before_the_call_is_untouched_by_a_failed_one(env, monkeypatch, op):
    db = env["db"]
    repo_before = db.get_repo(name="team/other")
    kb_before = [
        dict(r) for r in db.execute_sql("SELECT * FROM kb WHERE name = :n", {"n": EXISTING})
    ]
    _watch_records(monkeypatch, after=_fault_after(8, InjectedError))

    faulted(op, lambda: _run(env, op), raises=InjectedError)

    assert db.get_repo(name="team/other") == repo_before
    assert [
        dict(r) for r in db.execute_sql("SELECT * FROM kb WHERE name = :n", {"n": EXISTING})
    ] == kb_before
    assert db.count_entries(EXISTING) == 1


@pytest.mark.control(reason="dev registered a caller-chosen name that looks like a path")
def test_a_caller_chosen_name_that_looks_like_a_path_still_registers(env):
    from tests.test_subscribe_is_all_or_nothing import SUBSCRIBE_URL, _make_repo

    env["sources"][SUBSCRIBE_URL] = _make_repo(env["tmp"] / "incoming", {"": "fresh-kb"})

    result = env["svc"].subscribe(SUBSCRIBE_URL, name="/looks/like/a/path")

    assert result["success"] is True, result
    assert env["db"].get_repo(name="/looks/like/a/path") is not None


# -- every supported Python (requires-python >= 3.11) ------------------------


def _as_on_3_11(monkeypatch) -> None:
    """What the repo service sees on Python 3.11: ``sys.version_info`` 3.11
    and ``shutil.rmtree`` with its 3.11 signature (no ``onexc``, 3.12+)."""
    import shutil
    import types
    import warnings

    import pyrite.services.repo_service as repo_service_module

    real = shutil.rmtree

    def rmtree(path, ignore_errors=False, onerror=None, *, dir_fd=None):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)  # onerror, on 3.12+
            return real(path, ignore_errors, onerror, dir_fd=dir_fd)

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    monkeypatch.setattr(
        repo_service_module, "sys", types.SimpleNamespace(version_info=(3, 11, 15, "final", 0))
    )


@pytest.mark.parametrize("op", ENTRY_POINTS)
def test_the_clone_is_undone_with_the_3_11_rmtree(env, monkeypatch, op):
    """The clone-removal step uses only what Python 3.11 offers: with
    ``rmtree``'s 3.11 signature in place, a failed call still removes the
    clone and the world is as it was (it raised TypeError on 3.11 before)."""
    _as_on_3_11(monkeypatch)
    before = _world(env)
    _watch_records(monkeypatch, after=_fault_after(8, InjectedError))

    faulted(op, lambda: _run(env, op), raises=InjectedError)

    after = _world(env)
    for key in before:
        assert after[key] == before[key], f"{key} changed with the 3.11 rmtree"


def test_a_clone_folder_that_will_not_go_is_still_reported_with_the_3_11_rmtree(
    tmp_path, monkeypatch
):
    from pyrite.services.repo_service import RepoService

    _as_on_3_11(monkeypatch)
    clone = tmp_path / "clone"
    (clone / "sub").mkdir(parents=True)
    (clone / "sub" / "f").write_text("x")

    def refuse(path, *a, **k):
        raise PermissionError("will not go")

    with monkeypatch.context() as patched:
        patched.setattr("os.unlink", refuse)
        with pytest.raises(OSError):
            RepoService._remove_clone_folder(clone)
    assert clone.exists()
