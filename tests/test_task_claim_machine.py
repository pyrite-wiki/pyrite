"""Task claims as a state machine: several holders, every surface, the file decides.

A Hypothesis ``RuleBasedStateMachine`` drives two tasks in a real KB
(``tests._world``: config.yaml read back by the loader, the app as `pyrite
serve` builds it, MCP and the CLI over the same config) through `task claim`,
`task start`, `task finish`, `task park`/`unpark` and the stale-claim
`task reset`, by three holders, each operation on a surface the rule draws:
the service, the CLI, REST or MCP (park and unpark have no REST route, reset
neither a REST route nor an MCP tool). Between them a person or `git pull`
rewrites a task file by hand, and the index is synced only when a rule says so.

The expected state is a model written by hand from the documented rules
(docs/tasks.md, docs/json-contracts.md, the #2057 decisions), never from the
code under test. After every step:

- **C1, the file decides.** Each task file's status, assignee and park key are
  the model's: a claim, start, finish, park or reset takes effect exactly when
  the rules say, judged on what the file held, whatever the index row said.
- **C2, the row matches the file** for every task a Pyrite operation has
  touched since the file last changed by hand (a claim or start rebuilds a
  stale row whatever its outcome; any successful write writes its row).
- **C3, one holder at a time.** A claimed or in-progress file names one
  assignee; an open file names none.
- **C4, a refusal writes nothing.** A lost claim, a refused finish, park or
  reset leaves the task file's bytes as they were -- and so does a holder's
  retry of a claim it already holds.
- **C5, a holder's retry is answered as held** (#2057, maintainer decisions
  2026-12-03): the holder retrying `task claim` on its claimed task, or
  `task start` on its in-progress task, is told ``already_held: true``, not
  given a lost race's answer. Not built yet: the exploratory run does not
  check it, and ``test_c5_*`` below are strict xfails tied to #2057.

The PR run is a pinned seed and a few examples; the weekly workflow
(``.github/workflows/state-machines-weekly.yml``) runs thousands on a fresh seed.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

hypothesis = pytest.importorskip("hypothesis")

import yaml  # noqa: E402
from hypothesis import HealthCheck, Phase, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from hypothesis.stateful import (  # noqa: E402
    RuleBasedStateMachine,
    invariant,
    rule,
    run_state_machine_as_test,
)

from pyrite.config import KBConfig  # noqa: E402
from pyrite.exceptions import PyriteError  # noqa: E402
from pyrite.services.acting import OPERATOR, acting_as  # noqa: E402
from pyrite.services.task_service import TaskService  # noqa: E402
from tests._machine_surfaces import (  # noqa: E402
    RefusedError,
    cli_json,
    machine_seed,
    mcp_call,
    rest_call,
)
from tests._world import build_world  # noqa: E402

KB = "claims"
TASKS = ("t1", "t2")
WHO = ("agent:a", "agent:b", "agent:c")
HELD = ("claimed", "in_progress")
ALL = frozenset({"C1", "C2", "C3", "C4", "C5"})


def _task_text(task_id: str) -> str:
    return f"---\ntype: task\nid: {task_id}\ntitle: Task {task_id}\nstatus: open\n---\n\nWork.\n"


def _front(path: Path) -> dict:
    """The file's frontmatter, read with YAML, not with Pyrite's loader."""
    text = path.read_text()
    return yaml.safe_load(text.split("---", 2)[1]) or {}


class TaskClaimMachine(RuleBasedStateMachine):
    """Two tasks, three holders, one world per example."""

    ENABLED: frozenset[str] = ALL

    def __init__(self) -> None:
        super().__init__()
        self.tmp = Path(tempfile.mkdtemp(prefix="pyrite-claims-")).resolve()
        self.world = build_world(
            self.tmp, kbs=[KBConfig(name=KB, path=self.tmp / "kb", kb_type="generic")]
        )
        self.paths = {t: self.world.add_entry(KB, _task_text(t)) for t in TASKS}
        self.svc = TaskService(self.world.config, self.world.db)
        self._mcp = None
        # The model: per task, (status, assignee or None, parked).
        self.model = dict.fromkeys(TASKS, ("open", None, False))
        # Tasks whose row a Pyrite operation has written since the last hand edit.
        self.fresh = set(TASKS)

    def teardown(self) -> None:
        self.world.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    @property
    def mcp(self):
        if self._mcp is None:
            self._mcp = self.world.mcp("write")
        return self._mcp

    def on(self, name: str) -> bool:
        return name in self.ENABLED

    # -- observation -------------------------------------------------------

    def file_state(self, t: str) -> tuple[str, str | None, bool]:
        front = _front(self.paths[t])
        return (front.get("status"), front.get("assignee") or None, "parked_awaiting" in front)

    def row_state(self, t: str) -> tuple[str, str | None]:
        [row] = self.world.db.execute_sql(
            "SELECT status, assignee FROM entry WHERE id = :id AND kb_name = :kb",
            {"id": t, "kb": KB},
        )
        return (row.get("status"), row.get("assignee") or None)

    # -- one operation, on one surface ---------------------------------------

    def _call(self, via: str, service, cli: tuple, rest: tuple | None, mcp: tuple | None):
        """Run the operation on ``via``; (succeeded, answer)."""
        try:
            if via == "cli":
                return True, cli_json(self.world, *cli, "-k", KB, "--format", "json")
            if via == "rest":
                path, body = rest
                return True, rest_call(self.world, "post", path, params={"kb": KB}, json=body)
            if via == "mcp":
                tool, args = mcp
                return True, mcp_call(self.mcp, tool, {"kb_name": KB, **args})
            # An embedded caller binds who acts; the CLI binds the operator.
            with acting_as(OPERATOR):
                return True, service()
        except RefusedError as e:
            # A misspelled flag (CLI exit 2, USAGE_ERROR) or a malformed body
            # (REST 422, `detail` a list of validation errors) is a broken
            # call, not a refusal, and must not pass C1/C4 as "refused". A
            # lost claim is a refusal with no error_code on the CLI, so a
            # missing code alone is not the sign.
            malformed = e.code == "USAGE_ERROR" or (
                e.via == "rest"
                and isinstance(e.payload, dict)
                and isinstance(e.payload.get("detail"), list)
            )
            if malformed:
                raise AssertionError(
                    f"{via} answered a malformed call, not a refusal: {e.payload}"
                ) from e
            return False, e.payload
        except PyriteError as e:  # the service's typed refusal
            return False, {"error": str(e)}

    def _op(self, t: str, what: str, run, expect, *, retry: bool = False) -> None:
        """Run one operation and check C4 and C5 against the hand-written model.

        ``expect`` is the model's next state for ``t`` when the operation
        takes effect, or None when the rules say it must not.
        """
        before = self.paths[t].read_bytes()
        ok, answer = run()
        won = ok and answer.get("claimed", True) is not False
        ctx = f"{what} -> {answer}"
        if expect is None:
            assert not won, f"C1: {ctx}: the rules refuse this, on {self.model[t]}"
            if self.on("C4"):
                assert self.paths[t].read_bytes() == before, f"C4: {ctx} rewrote {t}"
            if retry and self.on("C5"):
                assert answer.get("already_held") is True and answer.get("claimed") is True, (
                    f"C5: {ctx}: the holder's retry is answered as a lost race"
                )
        else:
            assert won, f"C1: {ctx}: the rules allow this, on {self.model[t]}"
            self.model[t] = expect

    # -- the rules -----------------------------------------------------------

    @rule(
        t=st.sampled_from(TASKS),
        who=st.sampled_from(WHO),
        via=st.sampled_from(("service", "cli", "rest", "mcp")),
    )
    def claim(self, t, who, via="service"):
        status, holder, parked = self.model[t]
        expect = ("claimed", who, parked) if status == "open" else None
        retry = status == "claimed" and holder == who
        self._op(
            t,
            f"claim({t}, {who}) via {via}",
            lambda: self._call(
                via,
                lambda: self.svc.claim_task(t, KB, who),
                ("task", "claim", t, "-a", who),
                (f"/api/tasks/{t}/claim", {"assignee": who}),
                ("task_claim", {"task_id": t, "assignee": who}),
            ),
            expect,
            retry=retry,
        )
        self.fresh.add(t)  # a claim rebuilds a stale row whatever its outcome

    @rule(
        t=st.sampled_from(TASKS),
        who=st.sampled_from(WHO),
        via=st.sampled_from(("service", "cli", "rest", "mcp")),
    )
    def start(self, t, who, via="service"):
        status, holder, parked = self.model[t]
        can = status == "open" or (status == "claimed" and holder == who)
        expect = ("in_progress", who, parked) if can else None
        retry = status == "in_progress" and holder == who
        self._op(
            t,
            f"start({t}, {who}) via {via}",
            lambda: self._call(
                via,
                lambda: self.svc.start_task(t, KB, who),
                ("task", "start", t, "-a", who),
                (f"/api/tasks/{t}/start", {"assignee": who}),
                ("task_start", {"task_id": t, "assignee": who}),
            ),
            expect,
            retry=retry,
        )
        self.fresh.add(t)

    @rule(
        t=st.sampled_from(TASKS),
        who=st.sampled_from(WHO),
        walk=st.booleans(),
        via=st.sampled_from(("service", "cli", "rest", "mcp")),
    )
    def finish(self, t, who, walk, via="service"):
        status, holder, parked = self.model[t]
        # Finish requires the caller to hold the task; without walk only the
        # direct edge in_progress -> done, with walk claimed -> ... -> done too.
        can = holder == who and (status == "in_progress" or (walk and status == "claimed"))
        expect = ("done", who, parked) if can else None
        flag = ("--walk",) if walk else ()
        self._op(
            t,
            f"finish({t}, {who}, walk={walk}) via {via}",
            lambda: self._call(
                via,
                lambda: self.svc.finish_task(t, KB, walk=walk, by=who),
                ("task", "finish", t, "--by", who, *flag),
                (f"/api/tasks/{t}/finish", {"by": who, "walk": walk}),
                ("task_finish", {"task_id": t, "by": who, "walk": walk}),
            ),
            expect,
        )
        if can:
            self.fresh.add(t)

    @rule(
        t=st.sampled_from(TASKS),
        who=st.sampled_from(WHO),
        via=st.sampled_from(("service", "cli", "mcp")),
    )
    def park(self, t, who, via="service"):
        status, holder, parked = self.model[t]
        # The holder rule: a task someone else holds is refused; a task no
        # one holds may be parked by anyone. A done task is not parked.
        can = status != "done" and holder in (None, who)
        expect = (status, holder, True) if can else None
        self._op(
            t,
            f"park({t}, {who}) via {via}",
            lambda: self._call(
                via,
                lambda: self.svc.park_task(t, KB, "waiting", by=who),
                ("task", "park", t, "--reason", "waiting", "--by", who),
                None,
                ("task_park", {"task_id": t, "reason": "waiting", "by": who}),
            ),
            expect,
        )
        # Every park here carries the same reason, so a park of a parked task
        # is a no-op: it writes nothing, file or row (the found sequence: a
        # hand release, then a re-park, left the row behind the file -- the
        # index is a cache the next sync catches up; nothing was written).
        if can and not parked:
            self.fresh.add(t)

    @rule(
        t=st.sampled_from(TASKS),
        who=st.sampled_from(WHO),
        via=st.sampled_from(("service", "cli", "mcp")),
    )
    def unpark(self, t, who, via="service"):
        status, holder, parked = self.model[t]
        # Unpark follows park's holder rule; a done task may be unparked. A
        # task that is not parked is left as it is (a success that writes
        # nothing).
        can = holder in (None, who)
        expect = (status, holder, False) if can else None
        before = self.paths[t].read_bytes()
        self._op(
            t,
            f"unpark({t}, {who}) via {via}",
            lambda: self._call(
                via,
                lambda: self.svc.unpark_task(t, KB, by=who),
                ("task", "unpark", t, "--by", who),
                None,
                ("task_unpark", {"task_id": t, "by": who}),
            ),
            expect,
        )
        if can and not parked and self.on("C4"):
            assert self.paths[t].read_bytes() == before, f"C4: unpark of unparked {t} wrote it"
        if can and parked:
            self.fresh.add(t)

    @rule(t=st.sampled_from(TASKS), via=st.sampled_from(("service", "cli")))
    def reset(self, t, via="service"):
        status, _, parked = self.model[t]
        # The stale-claim recovery: in_progress (or blocked) back to open,
        # the assignee cleared. Anything else is refused.
        expect = ("open", None, parked) if status == "in_progress" else None
        self._op(
            t,
            f"reset({t}) via {via}",
            lambda: self._call(
                via,
                lambda: self.svc.reset_task(t, KB),
                ("task", "reset", t),
                None,
                None,
            ),
            expect,
        )
        if expect:
            self.fresh.add(t)

    # -- the file changes under the index (a hand edit, a git pull) -----------

    def _hand_write(self, t: str, status: str, who: str | None) -> None:
        path = self.paths[t]
        head, front_text, body = path.read_text().split("---", 2)
        front = yaml.safe_load(front_text) or {}
        front["status"] = status
        if who:
            front["assignee"] = who
        else:
            front.pop("assignee", None)
        path.write_text(f"---\n{yaml.safe_dump(front, sort_keys=False)}---{body}")
        self.model[t] = (status, who, self.model[t][2])
        self.fresh.discard(t)

    @rule(t=st.sampled_from(TASKS), who=st.sampled_from(WHO))
    def ext_take(self, t, who):
        """A pull brings in another worker's claim; the index has not seen it."""
        self._hand_write(t, "claimed", who)

    @rule(t=st.sampled_from(TASKS))
    def ext_release(self, t):
        """A pull brings in a release back to open; the index has not seen it."""
        self._hand_write(t, "open", None)

    @rule(via=st.sampled_from(("service", "cli")))
    def sync(self, via="service"):
        if via == "cli":
            cli_json(self.world, "index", "sync", "-k", KB, "--no-embed", "--format", "json")
        else:
            from pyrite.storage.index import IndexManager

            IndexManager(self.world.db, self.world.config).sync_incremental(KB)
        self.fresh = set(TASKS)

    # -- after every step ------------------------------------------------------

    @invariant()
    def the_file_decides(self):
        for t in TASKS:
            on_file = self.file_state(t)
            if self.on("C1"):
                assert on_file == self.model[t], f"C1: {t} file {on_file}, model {self.model[t]}"
            if self.on("C3"):
                status, holder, _ = on_file
                if status in HELD:
                    assert holder, f"C3: {t} is {status} with no assignee"
                if status == "open":
                    assert holder is None, f"C3: {t} is open but names {holder!r}"
            if self.on("C2") and t in self.fresh:
                assert self.row_state(t) == on_file[:2], (
                    f"C2: {t} row {self.row_state(t)}, file {on_file[:2]}"
                )


# ---------------------------------------------------------------------------
# The exploratory run: everything but C5 (#2057), pinned seed.
# ---------------------------------------------------------------------------


@machine_seed(20261203)
class ExploratoryTaskClaimMachine(TaskClaimMachine):
    ENABLED = ALL - {"C5"}


EXPLORE = settings(
    max_examples=int(os.environ.get("PYRITE_CLAIM_MACHINE_EXAMPLES", "10")),
    stateful_step_count=15,
    database=None,
    deadline=None,
    phases=[Phase.explicit, Phase.generate]
    + ([Phase.shrink] if os.environ.get("PYRITE_INVARIANT_SHRINK") else []),
    suppress_health_check=list(HealthCheck),
)


def test_exploratory_task_claim_machine():
    run_state_machine_as_test(ExploratoryTaskClaimMachine, settings=EXPLORE)


# ---------------------------------------------------------------------------
# C5, #2057: a holder's retry is answered as held. Strict xfails that must fail
# with a "C5:" assertion; when #2057 lands they XPASS and fail the suite:
# delete the markers then, and C5 joins the exploratory run.
# ---------------------------------------------------------------------------

_C5 = pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="#2057: a holder's retry answers as a lost race"
)


def _run_c5(steps: list[tuple[str, dict]]) -> None:
    m = TaskClaimMachine()
    try:
        for name, kwargs in steps:
            getattr(m, name)(**kwargs)
    except AssertionError as e:
        if not str(e).startswith("C5:"):
            raise RuntimeError(f"expected a C5: failure, got: {e}") from e
        raise
    finally:
        m.teardown()


@_C5
@pytest.mark.parametrize("via", ["cli", "rest", "mcp"])
def test_c5_claim_retry_by_the_holder_is_already_held(via):
    claim = {"t": "t1", "who": "agent:a", "via": via}
    _run_c5([("claim", claim), ("claim", claim)])


@_C5
@pytest.mark.parametrize("via", ["cli", "rest", "mcp"])
def test_c5_start_retry_by_the_holder_is_already_held(via):
    start = {"t": "t1", "who": "agent:a", "via": via}
    _run_c5([("start", start), ("start", start)])
