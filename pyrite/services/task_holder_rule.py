"""The holder rule: who may change a held task's holder-governed fields.

A held task's holder-governed fields change only through its holder, or
through the operator (``acting() is OPERATOR``: the local process, auth-off
callers and every operator key; a signed-in account is never the operator,
whatever its role). Holder-governed:

- the status moving into a completed status: ``done`` and a KB-declared task
  state machine's terminal states follow `task finish` (holder only; a task
  nothing holds is not completed this way), ``cancelled`` follows `task park`
  (holder only when held; open when nothing holds it, since a task nothing
  holds is retired by cancelling it);
- any park key (``task_queue.PARK_KEYS``) set or cleared, at the top level or
  under ``metadata:`` (holder only when held; open when nothing holds it);
- the assignee of a held task;
- removing the task file: follows ``cancelled`` (holder only while the bytes
  being removed name an assignee, whatever the status; open when they name
  none), since removal is the strongest way to retire a task.

A done or cancelled task takes no new park value (clearing a stale park is
still allowed, as `task unpark` allows it).

A change is judged in ``KBService._update``, on the bytes it replaces and the
result it computed, on every attempt (:func:`refuse_ungoverned_change`); a
removal in ``KBRepository.delete``, on the bytes of every file it would
remove, before the first goes, with the judge ``KBService.delete_entry``
passes (:func:`refuse_ungoverned_removal`). Both apply one rule
(``_refuse_unless_holder``). The task commands (finish, park, unpark)
also call :func:`holder_rule` up front, for their own messages and their
explicit ``operator_override``; the write is the authority.

This module imports neither service, so both can import it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from ..exceptions import Forbidden, ValidationError
from ..models.task import TASK_RESOLVED_STATUSES
from ..models.task_queue import PARK_KEYS, park_fields

#: The status a task is retired with when nothing holds it (docs/tasks.md):
#: it follows park's rule, not finish's.
CANCELLED = "cancelled"

#: Removing a task file, as a governed change: cancel's rule (holder only
#: while held, open when nothing holds it).
REMOVAL: tuple[str, bool] = ("remove", True)


def holder_rule(
    task_id: str,
    holder: str,
    by: str,
    operator_override: bool,
    *,
    verb: str,
    unheld_is_open: bool = False,
    suggestion: str | None = None,
) -> tuple[str, bool]:
    """The holder rule, one check: the caller (``by``) must hold the task;
    the operator has an explicit override (``operator_override``, honoured
    only when ``acting() is OPERATOR``). Returns who acts and whether by
    override, or raises ``Forbidden`` before any write.

    ``unheld_is_open``: a task no one holds may be acted on by anyone (park,
    unpark, cancel: the rule is about a task another caller holds). Finish
    passes false: a task no one holds is not finished."""
    from .acting import OPERATOR, acting

    if by and holder and by == holder:
        return by, False
    if unheld_is_open and not holder and not operator_override:
        return by, False
    if operator_override:
        if acting() is not OPERATOR:
            raise Forbidden(
                f"Task '{task_id}': only the operator may {verb} a task it does not hold "
                "(the operator override). Nothing was written."
            )
        return "operator", True
    who = f"'{by}'" if by else "a caller with no identity"
    held = f"held by '{holder}'" if holder else "held by no one"
    refusal = Forbidden(
        f"Task '{task_id}' is {held}: {verb} requires the caller to hold the task, "
        f"and {who} does not. Nothing was written."
    )
    # `suggestion` is a public attribute every refusal may carry
    # (exceptions.PUBLIC_ATTRIBUTES); Forbidden does not declare it.
    cast(Any, refusal).suggestion = suggestion or (
        f"{verb.capitalize()} it as its holder (`--by <holder>`; MCP: sign in as the holder "
        "or pass `by`), or, as the operator, pass the explicit override "
        "(`--operator-override`; MCP `operator_override: true`)."
    )
    raise refusal


def completed_statuses(workflow: Mapping[str, Any] | None) -> frozenset[str]:
    """The statuses a write completes a task into: ``done`` and
    ``cancelled`` (``TASK_RESOLVED_STATUSES``), plus the terminal states of a
    KB-declared strict state machine -- a declared state no declared
    transition leaves. A relaxed machine (``enforce_transitions: false``)
    declares no terminal state: any state may follow any other."""
    out = set(TASK_RESOLVED_STATUSES)
    if workflow and workflow.get("enforce_transitions", True):
        states = [str(s) for s in workflow.get("states") or []]
        leaves = {str(t.get("from")) for t in workflow.get("transitions") or [] if t}
        out.update(s for s in states if s not in leaves)
    return frozenset(out)


#: What a signed-in caller who is refused can do about it, on a generic update.
_GENERIC_SUGGESTION = (
    "Make the change as the task's holder, or ask the operator (the local CLI or an "
    "operator key) to make it."
)


def governed_changes(
    before_status: str,
    after_status: str,
    before_values: Mapping[str, Any],
    after_values: Mapping[str, Any],
    before_assignee: str,
    after_assignee: str,
    completed: frozenset[str],
) -> list[tuple[str, bool]]:
    """The holder-governed changes one write makes, as ``(verb,
    unheld_is_open)`` pairs, judged on the file's values before and after."""
    changes: list[tuple[str, bool]] = []
    if after_status != before_status and after_status in completed:
        if after_status == CANCELLED:
            changes.append(("cancel", True))
        else:
            changes.append(("complete", False))
    if park_fields(before_values) != park_fields(after_values):
        changes.append(("park or unpark", True))
    if before_assignee and after_assignee != before_assignee:
        changes.append(("reassign", False))
    return changes


def refuse_ungoverned_change(
    task_id: str,
    *,
    before_status: str,
    after_status: str,
    before_values: Mapping[str, Any],
    after_values: Mapping[str, Any],
    before_assignee: str,
    after_assignee: str,
    workflow: Mapping[str, Any] | None,
    operator_override: bool = False,
) -> None:
    """Refuse a write to a task that changes a holder-governed field without
    its holder or the operator (``Forbidden``), or gives a done or cancelled
    task a park value (``ValidationError``). ``before_*`` are read from the
    bytes the write replaces, ``after_*`` from its result. The caller is
    ``acting()``: the operator passes (on the generic update without a flag;
    the task commands require their explicit override before the write);
    anyone else is judged by the account bound (``user:<id>``) or as no one
    -- never by a name an argument carries -- and ``operator_override``
    grants it nothing."""
    _refuse_unless_holder(
        task_id,
        before_assignee,
        governed_changes(
            before_status,
            after_status,
            before_values,
            after_values,
            before_assignee,
            after_assignee,
            completed_statuses(workflow),
        ),
        operator_override,
    )
    _refuse_park_on_resolved(task_id, before_status, after_status, before_values, after_values)


def refuse_ungoverned_removal(task_id: str, *, assignee: str) -> None:
    """Refuse removing a task file without its holder or the operator
    (``Forbidden``). ``assignee`` is read from the bytes being removed: a
    non-empty one holds the task whatever its status (a done or cancelled
    task that still names one included); with none, any caller may remove
    it. The caller is ``acting()``, judged as :func:`refuse_ungoverned_change`
    judges it."""
    _refuse_unless_holder(task_id, assignee, [REMOVAL], operator_override=False)


def _refuse_unless_holder(
    task_id: str,
    holder: str,
    changes: Sequence[tuple[str, bool]],
    operator_override: bool,
) -> None:
    """The holder rule over one write's governed changes: the operator
    passes; anyone else is judged by the account bound (``user:<id>``) or as
    no one -- never by a name an argument carries."""
    from .acting import OPERATOR, acting

    who = acting()
    if who is OPERATOR:
        return
    by = who if isinstance(who, str) else ""
    for verb, unheld_is_open in changes:
        holder_rule(
            task_id,
            holder,
            by,
            # A task command's explicit override: honoured for the operator
            # only, so here it refuses a caller who does not hold the task
            # the way the command does.
            operator_override,
            verb=verb,
            unheld_is_open=unheld_is_open,
            suggestion=_GENERIC_SUGGESTION,
        )


def _refuse_park_on_resolved(
    task_id: str,
    before_status: str,
    after_status: str,
    before_values: Mapping[str, Any],
    after_values: Mapping[str, Any],
) -> None:
    """A done or cancelled task takes no new park value; removing one is
    allowed (a stale park is cleared, as `task unpark` does)."""
    resolved = next((s for s in (after_status, before_status) if s in TASK_RESOLVED_STATUSES), None)
    if resolved is None:
        return
    before, after = park_fields(before_values), park_fields(after_values)
    if any(key in after and after.get(key) != before.get(key) for key in PARK_KEYS):
        raise ValidationError(
            f"Task '{task_id}' is {resolved}: a {resolved} task is not parked. Nothing was written."
        )


__all__: Sequence[str] = (
    "completed_statuses",
    "governed_changes",
    "holder_rule",
    "refuse_ungoverned_change",
    "refuse_ungoverned_removal",
)
