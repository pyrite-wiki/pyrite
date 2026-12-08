"""Every bound on an argument comes from the one argument spec (#2046).

The property (kb/design.md P8): a range, a closed choice set, a value format, a
length or an item count on a CLI option, a REST parameter or an MCP tool
argument is declared once, as an ``Arg`` in ``pyrite/arguments.py``, and each
surface derives its native declaration from it through an adapter:

- CLI: ``typer.Option(..., **typer_bounds(ARG))`` (``pyrite/cli/arguments.py``);
- REST: ``Query(..., **query_bounds(ARG))`` or ``choice_type(ARG)``
  (``pyrite/server/arguments.py``);
- MCP: ``{"type": ..., **ARG.json_schema("mcp")}``.

A derived declaration is a splat, so it writes no bound keyword at all. That
is the rule this guard enforces: **a bound keyword written on a surface is a
separate declaration**, whatever its value. A literal (``max=10``), a module
constant (``max=ROW_COUNT_MAX``) and a shared domain list (``"enum":
list(TASK_STATUSES)``) all count; the groom proposed flagging literals only,
but a named constant is a second source just the same and dodging the guard
by naming a number must not work.

What is a site, per surface (an AST walk; nothing is imported):

- CLI, in ``pyrite/cli``, ``pyrite/read_cli.py``, ``pyrite/admin_cli.py`` and
  ``extensions/*/src``: a call named ``Option`` or ``Argument`` with a ``min``
  or ``max`` keyword; a call named ``Choice``, ``IntRange`` or ``FloatRange``.
- REST, in ``pyrite/server``: a call named ``Query``, ``Path``, ``Body``,
  ``Form``, ``Header``, ``Cookie`` or ``Field`` with a ``ge``, ``gt``, ``le``,
  ``lt``, ``pattern``, ``regex``, ``min_length`` or ``max_length`` keyword; a
  ``Literal[...]`` annotation on a function parameter or a class field; an
  ``annotated_types`` call (``Ge``, ``Le``, ``MaxLen``, ...) as in
  ``Annotated[int, Ge(1)]``.
- A keyword counts written (``max=5``) or splatted from a dict literal or a
  ``dict(...)`` call (``**{"max": 5}``, ``**dict(max=5)``; keyword ``**max``).
- MCP, in ``pyrite`` and ``extensions/*/src``: a dict literal that has a
  ``"type"`` key and one of ``minimum``, ``maximum``, ``exclusiveMinimum``,
  ``exclusiveMaximum``, ``enum``, ``pattern``, ``minLength``, ``maxLength``,
  ``minItems``, ``maxItems`` (a JSON Schema property declaring a bound); the
  same property spelled ``dict(type=..., maximum=...)``.

The adapters themselves (``pyrite/cli/arguments.py``,
``pyrite/server/arguments.py``) and the spec are not scanned: they are where
the native keywords are supposed to be written.

A site is keyed ``(file, scope, argument, keyword)``: ``scope`` is the
innermost enclosing function or class (for MCP, the tool name, the first key
of the enclosing dict literal chain); ``argument`` is the parameter, field or
property name. Never a line, so moving code inside its function is not a
change. ``ALLOWLIST`` holds today's sites with a count and may only shrink:
``scripts/check_ratchets_only_shrink.py`` refuses an added row unless a commit
carries ``Ratchet-raise: tests/test_argument_bounds_have_one_source.py:ALLOWLIST
<reason>`` (by path: other registered lists share the name). The test fails both ways: a site
not listed, and a listed site that is gone (record the shrink).

Not covered (limits, said so rather than implied):

- a choice set declared by a Python ``Enum`` annotation on a typer parameter,
  and a ``callback=`` validator: telling them apart from free-form parameters
  needs type resolution, which an AST walk does not have;
- a bound built at run time (a schema dict assembled by code, not a literal,
  or a splat of a variable holding one: ``bounds = {"max": 5}`` then
  ``**bounds``);
- choice sets that come from a KB's own ``kb.yaml`` (out of #2046's scope:
  the service validates them against the KB schema).

#1541's behavioural test (``test_cli_numeric_options_declare_a_range.py``)
stays beside this one: it proves a CLI option refuses; this proves where the
bound comes from.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

SPEC_AND_ADAPTERS = frozenset(
    {
        "pyrite/arguments.py",
        "pyrite/cli/arguments.py",
        "pyrite/server/arguments.py",
    }
)

CLI_CALLS = {"Option", "Argument"}
CLI_KEYWORDS = {"min", "max"}
CLI_TYPE_CALLS = {"Choice", "IntRange", "FloatRange"}

REST_CALLS = {"Query", "Path", "Body", "Form", "Header", "Cookie", "Field"}
REST_KEYWORDS = {"ge", "gt", "le", "lt", "pattern", "regex", "min_length", "max_length"}
#: ``annotated_types`` metadata pydantic reads from ``Annotated[int, Ge(1)]``.
REST_METADATA_CALLS = {"Ge", "Gt", "Le", "Lt", "MinLen", "MaxLen", "Len", "Interval"}

JSON_SCHEMA_KEYWORDS = {
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "enum",
    "pattern",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
}

Site = tuple[str, str, str, str]


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_literal_subscript(node: ast.AST) -> bool:
    """``Literal[...]`` or ``typing.Literal[...]``, possibly inside ``X | None``,
    ``Optional[...]`` or ``Annotated[...]``."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Subscript):
            value = sub.value
            name = value.id if isinstance(value, ast.Name) else getattr(value, "attr", None)
            if name == "Literal":
                return True
    return False


def _keywords(call: ast.Call) -> list[tuple[str, str]]:
    """``(keyword, how)`` for each keyword the call passes: written ones
    (``max=5``), and the keys of a ``**`` splat whose value is a dict literal
    (``**{"max": 5}``) or a ``dict(...)`` call (``**dict(max=5)``). A splat of
    anything else (an adapter call) is not looked into."""
    found: list[tuple[str, str]] = []
    for kw in call.keywords:
        if kw.arg is not None:
            found.append((kw.arg, kw.arg))
        elif isinstance(kw.value, ast.Dict):
            found += [(k, f"**{k}") for k in map(_const_str, kw.value.keys) if k]
        elif isinstance(kw.value, ast.Call) and _call_name(kw.value) == "dict":
            found += [(k.arg, f"**{k.arg}") for k in kw.value.keywords if k.arg]
    return found


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def scan_source(source: str, path: str, *, cli: bool, rest: bool, mcp: bool) -> Counter[Site]:
    """Count the bound declarations in one module's source.

    ``cli``/``rest``/``mcp`` say which surface's shapes to look for in it.
    """
    tree = ast.parse(source)
    sites: Counter[Site] = Counter()

    def add(scope: list[str], argument: str, keyword: str) -> None:
        sites[(path, scope[-1] if scope else "<module>", argument, keyword)] += 1

    def param_of(call: ast.Call, owner: dict[int, str]) -> str:
        return owner.get(id(call), "<expr>")

    def visit(node: ast.AST, scope: list[str], owner: dict[int, str]) -> None:
        # owner: id(expression node) -> the parameter / field / target it declares
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            args = node.args
            params = [*args.posonlyargs, *args.args, *args.kwonlyargs]
            defaults = [None] * (len(args.posonlyargs) + len(args.args) - len(args.defaults))
            defaults += list(args.defaults) + list(args.kw_defaults)
            for param, default in zip(params, defaults, strict=True):
                for sub in ast.walk(param.annotation) if param.annotation else ():
                    owner[id(sub)] = param.arg
                if default is not None:
                    for sub in ast.walk(default):
                        owner[id(sub)] = param.arg
                if (
                    rest
                    and param.annotation is not None
                    and _is_literal_subscript(param.annotation)
                ):
                    add(scope + [node.name], param.arg, "Literal")
            for decorator in node.decorator_list:
                visit(decorator, scope, owner)
            for child in [*node.args.defaults, *node.args.kw_defaults]:
                if child is not None:
                    visit(child, scope + [node.name], owner)
            for param in params:
                if param.annotation is not None:
                    visit(param.annotation, scope + [node.name], owner)
            for child in node.body:
                visit(child, scope + [node.name], owner)
            return
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                    for sub in ast.walk(child):
                        owner[id(sub)] = child.target.id
                    if rest and _is_literal_subscript(child.annotation):
                        add(scope + [node.name], child.target.id, "Literal")
                visit(child, scope + [node.name], owner)
            return
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if names and node.value is not None:
                for sub in ast.walk(node.value):
                    owner.setdefault(id(sub), names[0])
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if cli and name in CLI_CALLS:
                for keyword, how in _keywords(node):
                    if keyword in CLI_KEYWORDS:
                        add(scope, param_of(node, owner), how)
            if cli and name in CLI_TYPE_CALLS:
                add(scope, param_of(node, owner), name)
            if rest and name in REST_CALLS:
                for keyword, how in _keywords(node):
                    if keyword in REST_KEYWORDS:
                        add(scope, param_of(node, owner), how)
            if rest and name in REST_METADATA_CALLS:
                add(scope, param_of(node, owner), name)
        for child in ast.iter_child_nodes(node):
            visit(child, scope, owner)

    visit(tree, [], {})

    if mcp:
        _scan_json_schema(tree, path, sites)
    return sites


def _scan_json_schema(tree: ast.Module, path: str, sites: Counter[Site]) -> None:
    """JSON Schema property dicts that declare a bound keyword.

    The scope is the tool: the first string key on the chain of dict literals
    above the property (``READ_TOOLS = {"kb_search": {...}}`` gives
    ``kb_search``; a plugin's ``{"sw_adrs": {...}}`` gives ``sw_adrs``). The
    argument is the key under the nearest ``"properties"`` (an ``items``
    schema names its array property).
    """

    def record(present: list[str], keys: list[str], label: str) -> None:
        for key in present:
            if key in JSON_SCHEMA_KEYWORDS:
                tool = keys[0] if keys else "<module>"
                argument = label
                if "properties" in keys:
                    last = len(keys) - 1 - keys[::-1].index("properties")
                    if last + 1 < len(keys):
                        argument = keys[last + 1]
                sites[(path, tool, argument, key)] += 1

    def walk(node: ast.AST, keys: list[str], label: str) -> None:
        # label: the variable a schema fragment is assigned to, its argument
        # when no ``properties`` key names one (``_IMPORTANCE_SCHEMA = {...}``).
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if isinstance(target, ast.Subscript) and _const_str(target.slice) is not None:
                # ``tools["sw_adrs"] = {...}``: the subscript names the tool.
                walk(node.value, keys + [_const_str(target.slice)], label)
                return
            if isinstance(target, ast.Name):
                walk(node.value, keys, target.id)
                return
        if isinstance(node, ast.Call) and _call_name(node) == "dict":
            # ``dict(type="integer", maximum=100)``: the same property, spelled as a call.
            call_keys = [kw.arg for kw in node.keywords]
            if "type" in call_keys:
                record([k for k in call_keys if k], keys, label)
            for kw in node.keywords:
                walk(kw.value, keys + [kw.arg] if kw.arg else keys, label)
            for arg in node.args:
                walk(arg, keys, label)
            return
        if isinstance(node, ast.Dict):
            literal_keys = [_const_str(k) for k in node.keys]
            if "type" in literal_keys:
                record([k for k in literal_keys if k], keys, label)
            for key_node, value in zip(node.keys, node.values, strict=True):
                key = _const_str(key_node)
                walk(value, keys + [key] if key is not None else keys, label)
            return
        for child in ast.iter_child_nodes(node):
            walk(child, keys, label)

    walk(tree, [], "<schema>")


def _surface_files() -> dict[str, dict[str, bool]]:
    """path -> which surfaces' shapes to scan for in it."""
    files: dict[str, dict[str, bool]] = {}

    def mark(path: Path, **flags: bool) -> None:
        rel = path.relative_to(REPO).as_posix()
        if rel in SPEC_AND_ADAPTERS or "/tests/" in rel:
            return
        entry = files.setdefault(rel, {"cli": False, "rest": False, "mcp": False})
        for key, value in flags.items():
            entry[key] = entry[key] or value

    for path in sorted((REPO / "pyrite").rglob("*.py")):
        mark(path, mcp=True)
    for path in sorted((REPO / "pyrite" / "cli").rglob("*.py")):
        mark(path, cli=True)
    for rel in ("pyrite/read_cli.py", "pyrite/admin_cli.py"):
        mark(REPO / rel, cli=True)
    for path in sorted((REPO / "pyrite" / "server").rglob("*.py")):
        mark(path, rest=True)
    for path in sorted(REPO.glob("extensions/*/src/**/*.py")):
        mark(path, cli=True, mcp=True)
    return files


def scan_tree() -> Counter[Site]:
    found: Counter[Site] = Counter()
    for rel, flags in _surface_files().items():
        found += scan_source((REPO / rel).read_text(encoding="utf-8"), rel, **flags)
    return found


# fmt: off
#: Today's separately declared bounds: (file, scope, argument, keyword) -> count.
#: Shrink-only (#1608). Each #2046 slice removes the rows it migrates.
ALLOWLIST: dict[tuple[str, str, str, str], int] = {
    ('extensions/encyclopedia/src/pyrite_encyclopedia/cli.py', 'wiki_stubs', 'limit', 'min'): 1,
    ('extensions/encyclopedia/src/pyrite_encyclopedia/plugin.py', 'wiki_assess_quality', 'quality', 'enum'): 1,
    ('extensions/encyclopedia/src/pyrite_encyclopedia/plugin.py', 'wiki_protect', 'level', 'enum'): 1,
    ('extensions/encyclopedia/src/pyrite_encyclopedia/plugin.py', 'wiki_submit_review', 'action', 'enum'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'claims', 'limit', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'claims', 'min_importance', 'max'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'claims', 'min_importance', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'dedup', 'threshold', 'max'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'dedup', 'threshold', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'entities', 'limit', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'entities', 'min_importance', 'max'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'entities', 'min_importance', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'export_pack', 'min_importance', 'max'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'export_pack', 'min_importance', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'money_flow', 'hops', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'ownership_chain', 'depth', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'qa_report', 'stale_days', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'search_all', 'limit', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'sources', 'limit', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'timeline', 'limit', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'timeline', 'min_importance', 'max'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/cli.py', 'timeline', 'min_importance', 'min'): 1,
    ('extensions/journalism-investigation/src/pyrite_journalism_investigation/plugin.py', 'investigation_money_flow', 'direction', 'enum'): 1,
    ('extensions/social/src/pyrite_social/cli.py', 'social_newest', 'limit', 'max'): 1,
    ('extensions/social/src/pyrite_social/cli.py', 'social_newest', 'limit', 'min'): 1,
    ('extensions/social/src/pyrite_social/cli.py', 'social_top', 'limit', 'max'): 1,
    ('extensions/social/src/pyrite_social/cli.py', 'social_top', 'limit', 'min'): 1,
    ('extensions/social/src/pyrite_social/plugin.py', 'social_post', 'writeup_type', 'enum'): 1,
    ('extensions/social/src/pyrite_social/plugin.py', 'social_top', 'period', 'enum'): 1,
    ('extensions/social/src/pyrite_social/plugin.py', 'social_vote', 'value', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/cli.py', 'sw_adrs', 'limit', 'min'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/cli.py', 'sw_adrs', 'offset', 'min'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/cli.py', 'sw_backlog', 'limit', 'min'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/cli.py', 'sw_backlog', 'offset', 'min'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/cli.py', 'sw_components', 'limit', 'min'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/cli.py', 'sw_components', 'offset', 'min'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/cli.py', 'sw_standards', 'limit', 'min'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/cli.py', 'sw_standards', 'offset', 'min'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_adrs', 'status', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_backlog', 'group_by', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_backlog', 'kind', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_backlog', 'priority', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_backlog', 'sort', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_backlog', 'status', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_conventions', 'category', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_create_adr', 'status', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_create_backlog_item', 'effort', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_create_backlog_item', 'kind', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_create_backlog_item', 'priority', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_epics', 'status', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_milestones', 'status', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_refine', 'status', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_review', 'outcome', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_standards', 'category', 'enum'): 1,
    ('extensions/software-kb/src/pyrite_software_kb/plugin.py', 'sw_validations', 'category', 'enum'): 1,
    ('extensions/zettelkasten/src/pyrite_zettelkasten/plugin.py', 'zettel_graph', 'depth', 'maximum'): 1,
    ('extensions/zettelkasten/src/pyrite_zettelkasten/plugin.py', 'zettel_graph', 'depth', 'minimum'): 1,
    ('pyrite/cli/__init__.py', 'ci_command', 'tier', 'max'): 1,
    ('pyrite/cli/__init__.py', 'ci_command', 'tier', 'min'): 1,
    ('pyrite/cli/__init__.py', 'serve', 'port', 'max'): 1,
    ('pyrite/cli/__init__.py', 'serve', 'port', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'list_entries_cmd', 'limit', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'list_entries_cmd', 'offset', 'max'): 1,
    ('pyrite/cli/browse_commands.py', 'list_entries_cmd', 'offset', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'orient_kb', 'overview_limit', 'max'): 1,
    ('pyrite/cli/browse_commands.py', 'orient_kb', 'overview_limit', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'orient_kb', 'overview_offset', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'orient_kb', 'recent', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'recent_entries', 'limit', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'recent_entries', 'offset', 'max'): 1,
    ('pyrite/cli/browse_commands.py', 'recent_entries', 'offset', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'tags_cmd', 'limit', 'max'): 1,
    ('pyrite/cli/browse_commands.py', 'tags_cmd', 'limit', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'timeline', 'limit', 'max'): 1,
    ('pyrite/cli/browse_commands.py', 'timeline', 'limit', 'min'): 1,
    ('pyrite/cli/browse_commands.py', 'timeline', 'min_importance', 'max'): 1,
    ('pyrite/cli/browse_commands.py', 'timeline', 'min_importance', 'min'): 1,
    ('pyrite/cli/collection_commands.py', 'query_entries', 'limit', 'max'): 1,
    ('pyrite/cli/collection_commands.py', 'query_entries', 'limit', 'min'): 1,
    ('pyrite/cli/export_commands.py', 'export_collection', 'depth', 'min'): 1,
    ('pyrite/cli/kb_commands.py', 'kb_create', 'ttl', 'min'): 1,
    ('pyrite/cli/link_commands.py', 'links_check', 'limit', 'min'): 1,
    ('pyrite/cli/link_commands.py', 'links_discover', 'limit', 'min'): 1,
    ('pyrite/cli/link_commands.py', 'links_orphans', 'limit', 'min'): 1,
    ('pyrite/cli/link_commands.py', 'links_suggest', 'limit', 'min'): 1,
    ('pyrite/cli/qa_commands.py', 'qa_assess', 'max_age', 'min'): 1,
    ('pyrite/cli/qa_commands.py', 'qa_assess', 'tier', 'max'): 1,
    ('pyrite/cli/qa_commands.py', 'qa_assess', 'tier', 'min'): 1,
    ('pyrite/cli/qa_commands.py', 'qa_check_urls', 'sample', 'min'): 1,
    ('pyrite/cli/qa_commands.py', 'qa_compact', 'min_age', 'min'): 1,
    ('pyrite/cli/qa_commands.py', 'qa_gaps', 'threshold', 'min'): 1,
    ('pyrite/cli/qa_commands.py', 'qa_stale', 'max_age', 'min'): 1,
    ('pyrite/cli/task_commands.py', 'task_checkpoint', 'confidence', 'max'): 1,
    ('pyrite/cli/task_commands.py', 'task_checkpoint', 'confidence', 'min'): 1,
    ('pyrite/cli/task_commands.py', 'task_create', 'priority', 'max'): 1,
    ('pyrite/cli/task_commands.py', 'task_create', 'priority', 'min'): 1,
    ('pyrite/cli/task_commands.py', 'task_list', 'priority', 'max'): 1,
    ('pyrite/cli/task_commands.py', 'task_list', 'priority', 'min'): 1,
    ('pyrite/cli/task_commands.py', 'task_update', 'priority', 'max'): 1,
    ('pyrite/cli/task_commands.py', 'task_update', 'priority', 'min'): 1,
    ('pyrite/read_cli.py', 'tags_cmd', 'limit', 'max'): 1,
    ('pyrite/read_cli.py', 'tags_cmd', 'limit', 'min'): 1,
    ('pyrite/read_cli.py', 'timeline', 'limit', 'max'): 1,
    ('pyrite/read_cli.py', 'timeline', 'limit', 'min'): 1,
    ('pyrite/read_cli.py', 'timeline', 'min_importance', 'max'): 1,
    ('pyrite/read_cli.py', 'timeline', 'min_importance', 'min'): 1,
    ('pyrite/server/endpoints/collections.py', 'get_collection_entries', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/collections.py', 'get_collection_entries', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/collections.py', 'get_collection_entries', 'offset', 'ge'): 1,
    ('pyrite/server/endpoints/daily.py', 'list_daily_dates', 'month', 'pattern'): 1,
    ('pyrite/server/endpoints/entries.py', 'export_entries', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/entries.py', 'export_entries', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/entries.py', 'list_entries', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/entries.py', 'list_entries', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/entries.py', 'list_entries', 'min_importance', 'ge'): 1,
    ('pyrite/server/endpoints/entries.py', 'list_entries', 'min_importance', 'le'): 1,
    ('pyrite/server/endpoints/entries.py', 'list_entries', 'offset', 'ge'): 1,
    ('pyrite/server/endpoints/entries.py', 'list_entry_titles', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/entries.py', 'list_entry_titles', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/entries.py', 'list_wanted_pages', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/entries.py', 'list_wanted_pages', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/graph.py', 'get_graph', 'depth', 'ge'): 1,
    ('pyrite/server/endpoints/graph.py', 'get_graph', 'depth', 'le'): 1,
    ('pyrite/server/endpoints/graph.py', 'get_graph', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/graph.py', 'get_graph', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/links.py', 'batch_suggest', 'limit_per_entry', 'ge'): 1,
    ('pyrite/server/endpoints/links.py', 'batch_suggest', 'limit_per_entry', 'le'): 1,
    ('pyrite/server/endpoints/links.py', 'discover_neighbors', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/links.py', 'discover_neighbors', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/reviews.py', 'list_reviews', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/reviews.py', 'list_reviews', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/search.py', 'search', 'date_from', 'pattern'): 1,
    ('pyrite/server/endpoints/search.py', 'search', 'date_to', 'pattern'): 1,
    ('pyrite/server/endpoints/search.py', 'search', 'limit_per_kb', 'ge'): 1,
    ('pyrite/server/endpoints/search.py', 'search', 'limit_per_kb', 'le'): 1,
    ('pyrite/server/endpoints/search.py', 'search', 'q', 'min_length'): 1,
    ('pyrite/server/endpoints/tags.py', 'get_tags', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/tags.py', 'get_tags', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/timeline.py', 'get_timeline', 'date_from', 'pattern'): 1,
    ('pyrite/server/endpoints/timeline.py', 'get_timeline', 'date_to', 'pattern'): 1,
    ('pyrite/server/endpoints/timeline.py', 'get_timeline', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/timeline.py', 'get_timeline', 'limit', 'le'): 1,
    ('pyrite/server/endpoints/timeline.py', 'get_timeline', 'min_importance', 'ge'): 1,
    ('pyrite/server/endpoints/timeline.py', 'get_timeline', 'min_importance', 'le'): 1,
    ('pyrite/server/endpoints/timeline.py', 'get_timeline', 'sort', 'pattern'): 1,
    ('pyrite/server/endpoints/versions.py', 'get_entry_versions', 'limit', 'ge'): 1,
    ('pyrite/server/endpoints/versions.py', 'get_entry_versions', 'limit', 'le'): 1,
    ('pyrite/server/schemas.py', '<module>', '_IMPORTANCE_SCHEMA', 'maximum'): 1,
    ('pyrite/server/schemas.py', '<module>', '_IMPORTANCE_SCHEMA', 'minimum'): 1,
    ('pyrite/server/schemas.py', 'PatchEntryRequest', 'op', 'Literal'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_batch_read', 'entries', 'maxItems'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_batch_suggest', 'mode', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_bulk_create', 'entries', 'maxItems'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_discover_neighbors', 'mode', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_list_entries', 'sort_by', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_list_entries', 'sort_order', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_manage', 'action', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_orient', 'detail', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_orient', 'limit', 'maximum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_orient', 'limit', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_orient', 'offset', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_orient', 'recent_limit', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_qa_assess', 'tier', 'maximum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_qa_assess', 'tier', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_qa_validate', 'severity', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_recent', 'limit', 'maximum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_recent', 'limit', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_recent', 'offset', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_search', 'mode', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_tags', 'limit', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'kb_tags', 'offset', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_checkpoint', 'confidence', 'maximum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_checkpoint', 'confidence', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_create', 'priority', 'maximum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_create', 'priority', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_decompose', 'priority', 'maximum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_decompose', 'priority', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_list', 'status', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_park', 'kind', 'enum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_update', 'priority', 'maximum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_update', 'priority', 'minimum'): 1,
    ('pyrite/server/tool_schemas.py', 'task_update', 'status', 'enum'): 1,
}
# fmt: on


def test_every_bound_comes_from_the_argument_spec():
    found = scan_tree()
    unlisted = {site: n for site, n in found.items() if n > ALLOWLIST.get(site, 0)}
    assert not unlisted, (
        "A surface declares a bound or choice set of its own instead of deriving it "
        "from pyrite/arguments.py (#2046). Declare an Arg there and splat its "
        "adapter (typer_bounds / query_bounds / choice_type / Arg.json_schema):\n"
        + "\n".join(f"  {site} x{n}" for site, n in sorted(unlisted.items()))
    )


@pytest.mark.control(
    reason="refuses a stale ALLOWLIST row; the seeded list matches the tree with or without the change"
)
def test_the_allowlist_holds_only_sites_that_still_exist():
    found = scan_tree()
    stale = {site: n for site, n in ALLOWLIST.items() if found.get(site, 0) < n}
    assert not stale, (
        "These ALLOWLIST rows are gone or fewer: delete or lower them (a shrink):\n"
        + "\n".join(
            f"  {site} listed x{n}, found x{found.get(site, 0)}"
            for site, n in sorted(stale.items())
        )
    )


# --- The scanner sees each shape on each surface (planted) -------------------
# These test the guard's own scanner on planted source, not production code,
# so they pass with or without the production change: controls (verify-red).

_SCANNER_CONTROL = pytest.mark.control(
    reason="tests the guard's scanner on planted source; independent of production code"
)


def _cli(src: str) -> set[Site]:
    return set(scan_source(src, "f.py", cli=True, rest=False, mcp=False))


def _rest(src: str) -> set[Site]:
    return set(scan_source(src, "f.py", cli=False, rest=True, mcp=False))


def _mcp(src: str) -> set[Site]:
    return set(scan_source(src, "f.py", cli=False, rest=False, mcp=True))


@_SCANNER_CONTROL
def test_cli_literal_and_named_ranges_are_sites():
    src = (
        "import typer\n"
        "def register(app):\n"
        "    @app.command()\n"
        "    def search(limit: int = typer.Option(20, min=1, max=CAP),\n"
        "               n: int = typer.Argument(..., max=9)):\n"
        "        pass\n"
    )
    assert _cli(src) == {
        ("f.py", "search", "limit", "min"),
        ("f.py", "search", "limit", "max"),
        ("f.py", "search", "n", "max"),
    }


@_SCANNER_CONTROL
def test_cli_annotated_option_is_a_site():
    src = (
        "from typing import Annotated\nfrom typer import Option\n"
        "def cmd(n: Annotated[int, Option(min=0)] = 3):\n    pass\n"
    )
    assert _cli(src) == {("f.py", "cmd", "n", "min")}


@_SCANNER_CONTROL
def test_cli_choice_and_range_types_are_sites():
    src = (
        "import click, typer\n"
        "FORMATS = click.Choice(['a', 'b'])\n"
        "def cmd(d: str = typer.Option('in', click_type=click.Choice(['in', 'out'])),\n"
        "        r: int = typer.Option(1, click_type=click.IntRange(0, 5))):\n"
        "    pass\n"
    )
    assert _cli(src) == {
        ("f.py", "<module>", "FORMATS", "Choice"),
        ("f.py", "cmd", "d", "Choice"),
        ("f.py", "cmd", "r", "IntRange"),
    }


@_SCANNER_CONTROL
def test_cli_derived_bounds_are_not_sites():
    src = (
        "import typer\nfrom pyrite.cli.arguments import typer_bounds\n"
        "def cmd(limit: int = typer.Option(20, '--limit', **typer_bounds(SEARCH_LIMIT))):\n"
        "    pass\n"
    )
    assert _cli(src) == set()


@_SCANNER_CONTROL
def test_rest_query_field_and_literal_are_sites():
    src = (
        "from typing import Literal\nfrom fastapi import Query, Path\n"
        "from pydantic import BaseModel, Field\n"
        "def search(limit: int = Query(20, ge=1, le=MAX),\n"
        "           day: str = Query(None, pattern=r'^\\d+$'),\n"
        "           kind: Literal['a', 'b'] = 'a',\n"
        "           kb: str = Path(..., max_length=64)):\n"
        "    pass\n"
        "class Req(BaseModel):\n"
        "    importance: int = Field(5, gt=0, lt=11)\n"
        "    mode: Literal['x'] | None = None\n"
    )
    assert _rest(src) == {
        ("f.py", "search", "limit", "ge"),
        ("f.py", "search", "limit", "le"),
        ("f.py", "search", "day", "pattern"),
        ("f.py", "search", "kind", "Literal"),
        ("f.py", "search", "kb", "max_length"),
        ("f.py", "Req", "importance", "gt"),
        ("f.py", "Req", "importance", "lt"),
        ("f.py", "Req", "mode", "Literal"),
    }


@_SCANNER_CONTROL
def test_rest_derived_bounds_are_not_sites():
    src = (
        "from fastapi import Query\n"
        "from pyrite.server.arguments import query_bounds, choice_type\n"
        "def search(limit: int = Query(20, **query_bounds(SEARCH_LIMIT)),\n"
        "           mode: choice_type(MODE) = 'a'):\n"
        "    pass\n"
    )
    assert _rest(src) == set()


@_SCANNER_CONTROL
def test_mcp_schema_bounds_are_sites():
    src = (
        "TOOLS = {\n"
        "    'kb_x': {'inputSchema': {'type': 'object', 'properties': {\n"
        "        'limit': {'type': 'integer', 'minimum': 1, 'maximum': CAP},\n"
        "        'mode': {'type': 'string', 'enum': list(MODES)},\n"
        "        'day': {'type': 'string', 'pattern': '^x$', 'maxLength': 10},\n"
        "        'ids': {'type': 'array', 'maxItems': 5,\n"
        "                'items': {'type': 'string', 'enum': ['a']}},\n"
        "    }}},\n"
        "}\n"
    )
    assert _mcp(src) == {
        ("f.py", "kb_x", "limit", "minimum"),
        ("f.py", "kb_x", "limit", "maximum"),
        ("f.py", "kb_x", "mode", "enum"),
        ("f.py", "kb_x", "day", "pattern"),
        ("f.py", "kb_x", "day", "maxLength"),
        ("f.py", "kb_x", "ids", "maxItems"),
        ("f.py", "kb_x", "ids", "enum"),
    }


@_SCANNER_CONTROL
def test_mcp_plugin_tool_returned_from_a_method_is_a_site():
    src = (
        "class P:\n"
        "    def get_mcp_tools(self, tier):\n"
        "        return {'sw_x': {'inputSchema': {'type': 'object', 'properties': {\n"
        "            'status': {'type': 'string', 'enum': ['a', 'b']}}}}}\n"
    )
    assert _mcp(src) == {("f.py", "sw_x", "status", "enum")}


@_SCANNER_CONTROL
def test_mcp_plugin_tool_assigned_by_subscript_is_a_site():
    src = (
        "def get_mcp_tools(tier):\n"
        "    tools = {}\n"
        "    tools['zettel_graph'] = {'description': 'd', 'inputSchema': {\n"
        "        'type': 'object', 'properties': {\n"
        "            'depth': {'type': 'integer', 'maximum': 3}}}}\n"
        "    return tools\n"
    )
    assert _mcp(src) == {("f.py", "zettel_graph", "depth", "maximum")}


@_SCANNER_CONTROL
def test_mcp_schema_fragment_in_a_variable_is_a_site():
    src = "_IMPORTANCE_SCHEMA = {'type': 'integer', 'minimum': 1, 'maximum': 10}\n"
    assert _mcp(src) == {
        ("f.py", "<module>", "_IMPORTANCE_SCHEMA", "minimum"),
        ("f.py", "<module>", "_IMPORTANCE_SCHEMA", "maximum"),
    }


@_SCANNER_CONTROL
def test_mcp_derived_bounds_are_not_sites():
    src = (
        "TOOLS = {'kb_x': {'inputSchema': {'type': 'object', 'properties': {\n"
        "    'limit': {'type': 'integer', **SEARCH_LIMIT.json_schema('mcp')}}}}}\n"
    )
    assert _mcp(src) == set()


@_SCANNER_CONTROL
def test_the_spec_and_adapters_are_the_only_files_not_scanned():
    scanned = _surface_files()
    for rel in SPEC_AND_ADAPTERS:
        assert rel not in scanned
    assert "pyrite/server/tool_schemas.py" in scanned
    assert scanned["pyrite/cli/search_commands.py"]["cli"]
    assert scanned["pyrite/server/endpoints/search.py"]["rest"]
    assert any(rel.startswith("extensions/") and f["mcp"] for rel, f in scanned.items())


@pytest.mark.parametrize(
    "site",
    [
        ("pyrite/cli/search_commands.py", "search", "limit", "min"),
        ("pyrite/cli/search_commands.py", "search", "limit", "max"),
        ("pyrite/server/endpoints/search.py", "search", "limit", "ge"),
        ("pyrite/server/endpoints/search.py", "search", "limit", "le"),
    ],
)
def test_search_limit_is_derived_on_every_surface(site):
    """Slice 0's worked example: search ``limit`` is declared by
    ``SEARCH_LIMIT`` alone, so none of its old literal sites remain."""
    assert site not in scan_tree()
    assert site not in ALLOWLIST


# --- Dodges a cold read found (PR #2125 review): each is still a site --------


@_SCANNER_CONTROL
def test_cli_splat_of_a_dict_literal_or_dict_call_is_a_site():
    src = (
        "import typer\n"
        "def cmd(a: int = typer.Option(20, **{'min': 1, 'max': 100}),\n"
        "        b: int = typer.Option(20, **dict(max=9))):\n"
        "    pass\n"
    )
    assert _cli(src) == {
        ("f.py", "cmd", "a", "**min"),
        ("f.py", "cmd", "a", "**max"),
        ("f.py", "cmd", "b", "**max"),
    }


@_SCANNER_CONTROL
def test_rest_splat_and_annotated_metadata_are_sites():
    src = (
        "from typing import Annotated\nfrom annotated_types import Ge, MaxLen\n"
        "from fastapi import Query\n"
        "def search(limit: int = Query(20, **dict(le=100)),\n"
        "           page: Annotated[int, Ge(1)] = 1,\n"
        "           q: Annotated[str, Query(), MaxLen(9)] = ''):\n"
        "    pass\n"
    )
    assert _rest(src) == {
        ("f.py", "search", "limit", "**le"),
        ("f.py", "search", "page", "Ge"),
        ("f.py", "search", "q", "MaxLen"),
    }


@_SCANNER_CONTROL
def test_mcp_property_spelled_as_a_dict_call_is_a_site():
    src = (
        "TOOLS = {'kb_x': {'inputSchema': {'type': 'object', 'properties': {\n"
        "    'limit': dict(type='integer', maximum=100)}}}}\n"
    )
    assert _mcp(src) == {("f.py", "kb_x", "limit", "maximum")}
