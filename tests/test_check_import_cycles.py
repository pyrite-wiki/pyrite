"""Unit tests for scripts/check_import_cycles.py (#2526)."""

from __future__ import annotations

import sys
from pathlib import Path
from textwrap import indent

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_import_cycles.py"
sys.path.insert(0, str(SCRIPT.parent))

import check_import_cycles as cic  # noqa: E402


def _write_files(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


class TestInitRelativeImports:
    """Relative imports in __init__.py preserve the package name (#2526)."""

    def test_init_single_dot_relative_import_resolves_into_package(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pkg",
            {
                "__init__.py": "from .sub import x\n",
                "sub.py": "x = 1\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pkg"] == {"pkg.sub"}

    def test_subpackage_init_double_dot_relative_import_resolves_to_parent_sibling(
        self, tmp_path: Path
    ):
        pkg = _write_files(
            tmp_path / "pkg",
            {
                "__init__.py": "",
                "other.py": "x = 1\n",
                "sub/__init__.py": "from ..other import x\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pkg.sub"] == {"pkg.other"}

    def test_detects_cycle_through_package_init_relative_import(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pyrite",
            {
                "__init__.py": "",
                "sub/__init__.py": "from .leaf import value\n",
                "sub/leaf.py": "from pyrite.sub import helper\nvalue = 1\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pyrite.sub"] == {"pyrite.sub.leaf"}
        assert graph["pyrite.sub.leaf"] == {"pyrite.sub"}
        cycles = cic.find_cycles(graph)
        assert cycles, "expected cycle between pyrite.sub and pyrite.sub.leaf"
        assert {"pyrite.sub", "pyrite.sub.leaf"} <= set(cycles[0])

    def test_detects_cycle_through_double_dot_subpackage_init(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pyrite",
            {
                "__init__.py": "",
                "other.py": "from pyrite.sub import item\n",
                "sub/__init__.py": "from ..other import something\nitem = 1\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pyrite.sub"] == {"pyrite.other"}
        assert graph["pyrite.other"] == {"pyrite.sub"}
        cycles = cic.find_cycles(graph)
        assert cycles, "expected cycle between pyrite.sub and pyrite.other"
        assert {"pyrite.sub", "pyrite.other"} <= set(cycles[0])

    def test_detects_cycle_through_root_init_relative_import(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pkg",
            {
                "__init__.py": "from .sub import x\n",
                "sub.py": "from pkg import something\nx = 1\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pkg"] == {"pkg.sub"}
        assert graph["pkg.sub"] == {"pkg"}
        cycles = cic.find_cycles(graph)
        assert cycles, "expected cycle between pkg and pkg.sub"
        assert {"pkg", "pkg.sub"} <= set(cycles[0])

    def test_detects_cycle_through_init_bare_relative_import(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pkg",
            {
                "__init__.py": "",
                "sub/__init__.py": "from . import leaf\nhelper = 1\n",
                "sub/leaf.py": "from . import helper\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pkg.sub"] == {"pkg.sub.leaf"}
        assert graph["pkg.sub.leaf"] == {"pkg.sub"}
        cycles = cic.find_cycles(graph)
        assert cycles, "expected cycle between pkg.sub and pkg.sub.leaf"
        assert {"pkg.sub", "pkg.sub.leaf"} <= set(cycles[0])

    def test_detects_cycle_through_root_init_bare_relative_import(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pkg",
            {
                "__init__.py": "from . import leaf\nhelper = 1\n",
                "leaf.py": "from . import helper\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pkg"] == {"pkg.leaf"}
        assert graph["pkg.leaf"] == {"pkg"}
        cycles = cic.find_cycles(graph)
        assert cycles, "expected cycle between pkg and pkg.leaf"
        assert {"pkg", "pkg.leaf"} <= set(cycles[0])

    def test_detects_direct_self_import_in_package_init(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pyrite",
            {
                "__init__.py": "",
                "sub/__init__.py": "from ..sub import x\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pyrite.sub"] == {"pyrite.sub"}
        assert cic.find_cycles(graph) == [["pyrite.sub", "pyrite.sub"]]

    @pytest.mark.parametrize(
        "stmt",
        [
            pytest.param(
                "import pyrite.a\n",
                marks=pytest.mark.control(
                    reason="direct self-imports were already detected on dev and must stay detected"
                ),
            ),
            pytest.param(
                "from pyrite.a import x\n",
                marks=pytest.mark.control(
                    reason="direct self-imports were already detected on dev and must stay detected"
                ),
            ),
            pytest.param(
                "from .a import x\n",
                marks=pytest.mark.control(
                    reason="direct self-imports were already detected on dev and must stay detected"
                ),
            ),
            "from . import a\n",
        ],
    )
    def test_preserves_direct_self_import_detection(self, tmp_path: Path, stmt: str):
        pkg = _write_files(
            tmp_path / "pyrite",
            {
                "__init__.py": "",
                "a.py": stmt,
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pyrite.a"] == {"pyrite.a"}
        assert cic.find_cycles(graph) == [["pyrite.a", "pyrite.a"]]


class TestNestedFunctionScopedImports:
    """Function-scoped imports inside top-level if/try blocks are ignored (#2526)."""

    def test_ignores_def_and_async_def_imports_inside_top_level_if(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pyrite",
            {
                "__init__.py": "",
                "a.py": (
                    "import sys\n"
                    "if sys.platform != 'never':\n"
                    "    def lazy():\n"
                    "        from pyrite.b import y\n"
                    "        return y\n"
                    "    async def async_lazy():\n"
                    "        from .b import y\n"
                    "        return y\n"
                ),
                "b.py": "from pyrite.a import lazy\ny = 1\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert "pyrite.b" not in graph.get("pyrite.a", set())
        assert cic.find_cycles(graph) == []

    def test_ignores_def_and_async_def_imports_inside_top_level_try(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pyrite",
            {
                "__init__.py": "",
                "a.py": (
                    "try:\n"
                    "    def lazy_try():\n"
                    "        import pyrite.b\n"
                    "        return pyrite.b\n"
                    "except RuntimeError:\n"
                    "    async def lazy_except():\n"
                    "        from .b import y\n"
                    "        return y\n"
                    "finally:\n"
                    "    def lazy_finally():\n"
                    "        from pyrite.b import y\n"
                    "        return y\n"
                ),
                "b.py": "from pyrite.a import lazy_try\ny = 1\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert "pyrite.b" not in graph.get("pyrite.a", set())
        assert cic.find_cycles(graph) == []

    @pytest.mark.control(reason="direct imports inside top-level if/try must still be collected")
    def test_still_collects_direct_imports_inside_top_level_if_and_try(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pyrite",
            {
                "__init__.py": "",
                "a.py": (
                    "import sys\n"
                    "if sys.platform != 'never':\n"
                    "    from .b import x\n"
                    "try:\n"
                    "    from .c import y\n"
                    "except ImportError:\n"
                    "    from .d import z\n"
                ),
                "b.py": "x = 1\n",
                "c.py": "y = 1\n",
                "d.py": "z = 1\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pyrite.a"] == {"pyrite.b", "pyrite.c", "pyrite.d"}


@pytest.mark.parametrize(
    "blocks",
    [
        pytest.param(("with resource:",), id="with"),
        pytest.param(("async with resource:",), id="async-with"),
        pytest.param(("for item in items:",), id="for"),
        pytest.param(("for item in items:\n    pass\nelse:",), id="for-else"),
        pytest.param(("async for item in items:",), id="async-for"),
        pytest.param(("async for item in items:\n    pass\nelse:",), id="async-for-else"),
        pytest.param(("while ready:",), id="while"),
        pytest.param(("while ready:\n    pass\nelse:",), id="while-else"),
        pytest.param(("match value:", "case _:"), id="match"),
        pytest.param(("try:\n    pass\nexcept ImportError:",), id="except"),
        pytest.param(("try:\n    pass\nexcept* ImportError:",), id="except-star"),
        pytest.param(("try:\n    pass\nexcept ImportError:\n    pass\nelse:",), id="try-else"),
        pytest.param(("try:\n    pass\nfinally:",), id="finally"),
        pytest.param(("if enabled:", "class Example:"), id="class-in-if"),
    ],
)
def test_module_blocks_collect_direct_but_not_lazy_imports(tmp_path: Path, blocks: tuple[str, ...]):
    # The checker parses the source without executing it, including top-level async blocks.
    source = (
        "import pkg.eager\n"
        "def lazy():\n"
        "    import pkg.lazy\n"
        "async def async_lazy():\n"
        "    import pkg.async_lazy\n"
    )
    for block in reversed(blocks):
        source = block + "\n" + indent(source, "    ")
    pkg = _write_files(tmp_path / "pkg", {"__init__.py": "", "a.py": source})
    assert cic.build_import_graph(pkg)["pkg.a"] == {"pkg.eager"}


class TestTypeCheckingGuards:
    """Both `if TYPE_CHECKING:` and `if typing.TYPE_CHECKING:` are skipped (#2526)."""

    def test_skips_typing_dot_type_checking_guard(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pyrite",
            {
                "__init__.py": "",
                "a.py": (
                    "import typing\n"
                    "if typing.TYPE_CHECKING:\n"
                    "    from pyrite.b import B\n"
                    "    from .b import B as B2\n"
                ),
                "b.py": "from pyrite.a import A\nclass B: pass\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert "pyrite.b" not in graph.get("pyrite.a", set())
        assert cic.find_cycles(graph) == []

    def test_skips_bare_type_checking_guard_and_keeps_else_branch(self, tmp_path: Path):
        pkg = _write_files(
            tmp_path / "pyrite",
            {
                "__init__.py": "",
                "a.py": (
                    "from typing import TYPE_CHECKING\n"
                    "if TYPE_CHECKING:\n"
                    "    from .b import B\n"
                    "else:\n"
                    "    from .c import C\n"
                ),
                "b.py": "from .a import A\n",
                "c.py": "class C: pass\n",
            },
        )
        graph = cic.build_import_graph(pkg)
        assert graph["pyrite.a"] == {"pyrite.c"}
        assert cic.find_cycles(graph) == []
