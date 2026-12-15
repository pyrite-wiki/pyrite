"""Software KB workflow definitions."""

ADR_LIFECYCLE = {
    "states": ["proposed", "accepted", "rejected", "deprecated", "superseded"],
    "initial": "proposed",
    "field": "status",
    "transitions": [
        {
            "from": "proposed",
            "to": "accepted",
            "requires": "write",
            "description": "Accept the ADR",
        },
        {
            "from": "proposed",
            "to": "rejected",
            "requires": "write",
            "requires_reason": True,
            "description": "Reject the proposed ADR",
        },
        {
            "from": "accepted",
            "to": "deprecated",
            "requires": "write",
            "description": "Deprecate the ADR",
        },
        {
            "from": "accepted",
            "to": "superseded",
            "requires": "write",
            "description": "Supersede the ADR (requires superseded_by link)",
        },
    ],
}

BACKLOG_WORKFLOW = {
    "states": [
        "proposed",
        "planned",
        "accepted",
        "in_progress",
        "review",
        "done",
        "retired",
        "deferred",
        "wont_do",
    ],
    "initial": "proposed",
    "field": "status",
    "transitions": [
        {
            "from": "proposed",
            "to": "planned",
            "requires": "write",
            "description": "Schedule the item for future work",
        },
        {
            "from": "proposed",
            "to": "accepted",
            "requires": "write",
            "description": "Accept the backlog item",
        },
        {
            "from": "planned",
            "to": "accepted",
            "requires": "write",
            "description": "Accept the planned item for active work",
        },
        {
            "from": "accepted",
            "to": "in_progress",
            "requires": "write",
            "description": "Start work on the item",
        },
        {
            "from": "in_progress",
            "to": "review",
            "requires": "write",
            "description": "Submit for human review",
        },
        {
            "from": "in_progress",
            "to": "done",
            "requires": "write",
            "description": "Mark item as done",
        },
        {
            "from": "review",
            "to": "done",
            "requires": "write",
            "description": "Approve and mark as done",
        },
        {
            "from": "review",
            "to": "in_progress",
            "requires": "write",
            "requires_reason": True,
            "description": "Send back for rework",
        },
        {
            "from": "done",
            "to": "retired",
            "requires": "write",
            "description": "Retire a done item (no longer relevant)",
        },
        {
            "from": "proposed",
            "to": "deferred",
            "requires": "write",
            "description": "Defer the item to a later date",
        },
        {
            "from": "planned",
            "to": "deferred",
            "requires": "write",
            "description": "Defer the planned item",
        },
        {
            "from": "deferred",
            "to": "proposed",
            "requires": "write",
            "description": "Reactivate a deferred item",
        },
        {
            "from": "proposed",
            "to": "wont_do",
            "requires": "write",
            "requires_reason": True,
            "description": "Reject the proposed item",
        },
        {
            "from": "accepted",
            "to": "wont_do",
            "requires": "write",
            "requires_reason": True,
            "description": "Cancel the accepted item",
        },
        {
            "from": "done",
            "to": "accepted",
            "requires": "write",
            "requires_reason": True,
            "description": "Reopen a completed item",
        },
        {
            "from": "accepted",
            "to": "proposed",
            "requires": "write",
            "requires_reason": True,
            "description": "Demote back to backlog (e.g., blocker discovered)",
        },
        {
            "from": "accepted",
            "to": "deferred",
            "requires": "write",
            "description": "Defer an accepted item",
        },
        {
            "from": "in_progress",
            "to": "accepted",
            "requires": "write",
            "requires_reason": True,
            "description": "Unclaim and return to ready queue",
        },
    ],
}


def get_allowed_transitions(workflow: dict, current_state: str, user_role: str = "") -> list[dict]:
    """Get allowed transitions from the current state for the given role."""
    allowed = []
    for t in workflow["transitions"]:
        if t["from"] != current_state:
            continue
        required = t.get("requires", "")
        if not required:
            allowed.append(t)
        elif required == "write" and user_role in ("write", "reviewer", "admin"):
            allowed.append(t)
        elif required == "reviewer" and user_role in ("reviewer", "admin"):
            allowed.append(t)
        elif required == "admin" and user_role == "admin":
            allowed.append(t)
    return allowed


def can_transition(
    workflow: dict, current_state: str, target_state: str, user_role: str = ""
) -> bool:
    """Check if a specific transition is allowed."""
    for t in get_allowed_transitions(workflow, current_state, user_role):
        if t["to"] == target_state:
            return True
    return False


def requires_reason(workflow: dict, current_state: str, target_state: str) -> bool:
    """Check if a transition requires a reason."""
    for t in workflow["transitions"]:
        if t["from"] == current_state and t["to"] == target_state:
            return t.get("requires_reason", False)
    return False


#: The only status a claim starts from: the Ready lane, the status `pull-next`
#: offers. Every other move into `in_progress` is a named transition that keeps
#: the assignee and carries its reason (`sw review -o changes_requested`,
#: `sw transition <id> in_progress --reason`) (#2364).
CLAIMABLE_FROM = ("accepted",)


def claim_refusal(status: str) -> str | None:
    """Why an item in ``status`` cannot be claimed, or None when it can."""
    if status in CLAIMABLE_FROM:
        return None
    message = (
        f"Cannot transition from '{status}' to 'in_progress' by a claim;"
        f" only {', '.join(CLAIMABLE_FROM)} items can be claimed."
    )
    if status == "review":
        message += (
            " A reviewer sends it back with `sw review -o changes_requested`,"
            " or `sw transition <id> in_progress --reason`."
        )
    return message
