"""Guard: fail when two sub-apps or commands share a name under one CLI parent (#2669)."""

from __future__ import annotations

from collections import defaultdict

import pytest
import typer
from typer.main import get_command_name
from typer.models import DefaultPlaceholder

from pyrite.cli import app


def _resolved_name(explicit: str | DefaultPlaceholder | None, fallback: str | None) -> str:
    if explicit is not None and not isinstance(explicit, DefaultPlaceholder) and explicit != "":
        return explicit
    if fallback:
        return get_command_name(fallback)
    return "<unnamed>"


def _describe_command(cmd: typer.models.CommandInfo) -> str:
    cb = cmd.callback
    if cb is not None:
        return f"command ({cb.__module__}.{cb.__qualname__})"
    return "command (<no callback>)"


def _describe_group(grp: typer.models.TyperInfo) -> str:
    sub = grp.typer_instance
    if sub.registered_commands:
        first_cb = sub.registered_commands[0].callback
        if first_cb is not None:
            return f"group ({first_cb.__module__})"
    if sub.registered_groups:
        return f"group ({len(sub.registered_groups)} sub-groups)"
    return "group (empty)"


def find_duplicate_cli_names(
    typer_app: typer.Typer,
    parent_path: tuple[str, ...] = ("pyrite",),
) -> list[str]:
    """Walk a Typer tree and report any parent with duplicate child names."""
    violations: list[str] = []
    registrations: dict[str, list[str]] = defaultdict(list)

    for cmd in typer_app.registered_commands:
        cb_name = cmd.callback.__name__ if cmd.callback is not None else None
        name = _resolved_name(cmd.name, cb_name)
        registrations[name].append(_describe_command(cmd))

    for grp in typer_app.registered_groups:
        sub = grp.typer_instance
        info_name = (
            sub.info.name
            if sub.info.name is not None and not isinstance(sub.info.name, DefaultPlaceholder)
            else None
        )
        name = _resolved_name(grp.name, info_name)
        registrations[name].append(_describe_group(grp))

    parent_label = " ".join(parent_path)
    for name, regs in sorted(registrations.items()):
        if len(regs) > 1:
            violations.append(f"duplicate name {name!r} under {parent_label!r}: {', '.join(regs)}")

    for grp in typer_app.registered_groups:
        sub = grp.typer_instance
        info_name = (
            sub.info.name
            if sub.info.name is not None and not isinstance(sub.info.name, DefaultPlaceholder)
            else None
        )
        name = _resolved_name(grp.name, info_name)
        violations.extend(find_duplicate_cli_names(sub, (*parent_path, name)))

    return violations


@pytest.mark.control(reason="Pins the duplicate-name detector on synthetic Typer trees")
def test_guard_detects_duplicate_groups_commands_and_mixed_registrations():
    root = typer.Typer()
    kb = typer.Typer()
    meta_a = typer.Typer()
    meta_b = typer.Typer()

    @meta_a.command()
    def one():
        pass

    @meta_b.command()
    def two():
        pass

    kb.add_typer(meta_a, name="meta")
    kb.add_typer(meta_b, name="meta")

    @kb.command("status")
    def status_one():
        pass

    @kb.command()
    def status():
        pass

    root.add_typer(kb, name="kb")

    @root.command()
    def kb_cmd():
        pass

    # Also test command + group sharing a name under root.
    sub_dup = typer.Typer()
    root.add_typer(sub_dup, name="dup")

    @root.command("dup")
    def dup_cmd():
        pass

    violations = find_duplicate_cli_names(root, ("root",))
    assert len(violations) == 3, violations
    joined = "\n".join(violations)
    assert "'root'" in joined
    assert "'root kb'" in joined
    assert "'meta'" in joined
    assert "'status'" in joined
    assert "'dup'" in joined


@pytest.mark.control(reason="Pins that same-named commands under different parents are allowed")
def test_guard_allows_same_name_under_different_parents():
    root = typer.Typer()
    kb = typer.Typer()
    task = typer.Typer()

    @kb.command("list")
    def kb_list():
        pass

    @task.command("list")
    def task_list():
        pass

    root.add_typer(kb, name="kb")
    root.add_typer(task, name="task")

    assert find_duplicate_cli_names(root, ("root",)) == []


@pytest.mark.guard
def test_cli_has_no_duplicate_command_or_group_names():
    violations = find_duplicate_cli_names(app)
    assert not violations, "Duplicate CLI registrations found:\n  " + "\n  ".join(violations)
