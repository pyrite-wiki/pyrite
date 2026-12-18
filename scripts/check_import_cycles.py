#!/usr/bin/env python3
"""Detect circular import cycles in the pyrite package.

Used as a pre-commit hook. Exits non-zero if cycles are found.
Only considers top-level imports (function-scoped lazy imports are safe).
"""

import ast
import sys
from collections import defaultdict
from pathlib import Path

PYRITE_ROOT = Path(__file__).parent.parent / "pyrite"


def _is_type_checking_guard(test: ast.expr) -> bool:
    """Return True for `TYPE_CHECKING` or `typing.TYPE_CHECKING`."""
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return isinstance(test.value, ast.Name) and test.value.id == "typing"
    return False


def _collect_top_level_imports(stmts: list[ast.stmt]) -> list[ast.Import | ast.ImportFrom]:
    """Collect runtime module-level imports without descending into function bodies."""
    imports: list[ast.Import | ast.ImportFrom] = []
    stack: list[ast.stmt] = list(reversed(stmts))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(node)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        elif isinstance(node, ast.ClassDef):
            stack.extend(reversed(node.body))
        elif isinstance(node, ast.If):
            stack.extend(reversed(node.orelse))
            if not _is_type_checking_guard(node.test):
                stack.extend(reversed(node.body))
        elif isinstance(node, (ast.Try, ast.TryStar)):
            stack.extend(reversed(node.finalbody))
            stack.extend(reversed(node.orelse))
            for handler in reversed(node.handlers):
                stack.extend(reversed(handler.body))
            stack.extend(reversed(node.body))
        elif isinstance(node, (ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
            if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                stack.extend(reversed(node.orelse))
            stack.extend(reversed(node.body))
        elif isinstance(node, ast.Match):
            for case in reversed(node.cases):
                stack.extend(reversed(case.body))
    return imports


def _record_edge(
    graph: dict[str, set[str]],
    module_name: str,
    target: str,
    pkg_name: str,
    pkg_prefix: str,
) -> None:
    if target == pkg_name or target.startswith(pkg_prefix):
        graph[module_name].add(target)


def build_import_graph(root: Path) -> dict[str, set[str]]:
    """Build a directed graph of top-level intra-package imports."""
    root = root.resolve()
    pkg_name = root.name
    pkg_prefix = f"{pkg_name}."
    graph: dict[str, set[str]] = defaultdict(set)

    file_entries: list[tuple[Path, str, list[str], bool]] = []
    known_modules: set[str] = set()
    for py_file in root.rglob("*.py"):
        try:
            rel = py_file.relative_to(root.parent)
        except ValueError:
            continue
        raw_parts = list(rel.with_suffix("").parts)
        is_init = raw_parts[-1] == "__init__"
        module_name = ".".join(raw_parts[:-1] if is_init else raw_parts)
        if not module_name:
            continue
        # Package containing this file: for pkg/sub/__init__.py this is
        # ["pkg", "sub"], and for pkg/sub/mod.py it is also ["pkg", "sub"].
        known_modules.add(module_name)
        file_entries.append((py_file, module_name, raw_parts[:-1], is_init))

    for py_file, module_name, pkg_parts, is_init in file_entries:
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except SyntaxError:
            continue

        for imp in _collect_top_level_imports(tree.body):
            if isinstance(imp, ast.Import):
                for alias in imp.names:
                    _record_edge(graph, module_name, alias.name, pkg_name, pkg_prefix)
            elif isinstance(imp, ast.ImportFrom):
                if imp.level and imp.level > 0:
                    up = imp.level - 1
                    base = pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else []
                    if imp.module:
                        base.append(imp.module)
                        _record_edge(graph, module_name, ".".join(base), pkg_name, pkg_prefix)
                    elif base:
                        base_target = ".".join(base)
                        for alias in imp.names:
                            if alias.name == "*":
                                _record_edge(graph, module_name, base_target, pkg_name, pkg_prefix)
                            else:
                                candidate = f"{base_target}.{alias.name}"
                                if candidate in known_modules or (is_init and up == 0):
                                    _record_edge(
                                        graph, module_name, candidate, pkg_name, pkg_prefix
                                    )
                                else:
                                    _record_edge(
                                        graph, module_name, base_target, pkg_name, pkg_prefix
                                    )
                elif imp.module:
                    _record_edge(graph, module_name, imp.module, pkg_name, pkg_prefix)

    return dict(graph)


def find_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Find all cycles in a directed graph using DFS."""
    cycles = []
    visited: set[str] = set()
    rec_stack: set[str] = set()
    path: list[str] = []

    def dfs(node: str):
        visited.add(node)
        rec_stack.add(node)
        path.append(node)

        for neighbor in graph.get(node, set()):
            if neighbor not in visited:
                dfs(neighbor)
            elif neighbor in rec_stack:
                idx = path.index(neighbor)
                cycles.append(path[idx:] + [neighbor])

        path.pop()
        rec_stack.discard(node)

    for node in graph:
        if node not in visited:
            dfs(node)

    return cycles


def main():
    graph = build_import_graph(PYRITE_ROOT)
    cycles = find_cycles(graph)

    if cycles:
        print(f"Found {len(cycles)} import cycle(s):")
        for cycle in cycles[:10]:
            print(f"  {' → '.join(cycle)}")
        sys.exit(1)

    print(f"No import cycles found ({len(graph)} modules checked)")
    sys.exit(0)


if __name__ == "__main__":
    main()
