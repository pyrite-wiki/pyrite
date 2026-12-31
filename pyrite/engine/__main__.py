"""Speak the engine contract over stdin and stdout, for any engine.

    python -m pyrite.engine [--engine native|fes] <kbs-dir>

``<kbs-dir>`` holds one folder per KB, each with a ``kb.yaml``, or is one KB
itself; a KB is named by its folder. Each line in is a request
(``{"op", "params", "caller"}``), each line out its answer (``wire.py``), in
order, against one engine, so a script of requests sees its own writes. State
goes under ``CONFORMANCE_SCRATCH``, or a folder made for the run. A fault of the
engine's own is on stderr, with its traceback; the answer only names it.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from .contract import Engine
from .wire import answer

ENGINES = ("native", "fes")


def kbs_in(folder: Path) -> dict[str, Path]:
    if (folder / "kb.yaml").exists():
        return {folder.name: folder}
    return {p.name: p for p in sorted(folder.iterdir()) if (p / "kb.yaml").exists()}


def open_engine(kind: str, kbs: dict[str, Path], scratch: Path) -> Engine:
    if kind == "fes":
        from .fes import FesEngine

        engine: Engine = FesEngine.over(kbs, scratch)
        return engine
    from .native import NativeEngine

    return NativeEngine.over(kbs, scratch)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pyrite.engine")
    parser.add_argument("--engine", choices=ENGINES, default=os.environ.get("PYRITE_ENGINE"))
    parser.add_argument("kbs", type=Path)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.ERROR)
    with tempfile.TemporaryDirectory() as made:
        scratch = Path(os.environ.get("CONFORMANCE_SCRATCH") or made)
        engine = open_engine(args.engine or "native", kbs_in(args.kbs.resolve()), scratch)
        try:
            for line in sys.stdin.buffer:
                if line.strip():
                    try:
                        request: Any = json.loads(line)
                    except (ValueError, RecursionError):
                        request = None  # answered as any other wrong request
                    print(json.dumps(answer(engine, request), sort_keys=True), flush=True)
        finally:
            engine.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
