"""What `kb meta move` wrote before `source_key`, `restore` and `moved` were
reserved (#3029): the generator of `tests/fixtures/old_moved_records.json`.

The records must come from the old writer, never from a reading of it, so this
runs against a tree from before the change and refuses any other. From the
repository's root, with OLD an empty directory outside it:

    git archive 4536cb2d pyrite | tar x -C "$OLD"
    PYTHONPATH="$OLD" .venv/bin/python tests/old_moved_records.py

`tests/test_kb_meta_moved_records.py` reads the file and says what each record
gives now.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "old_moved_records.json"

#: Per reserved name, YAML values the file held under it: an ordinary one, and
#: ones shaped like what the record keeps there for itself.
VALUES = {
    "source_key": ["mine", "review"],
    "restore": [
        "mine",
        "[{key: door, n: 1}]",
        "[{key: [a], text: x}]",
        "[{key: door, text: [x]}]",
        "[{key: door, text: x}, {n: 1}]",
        "[door, 1, null]",
        "[]",
        "{key: door, text: x}",
        "[{key: door, text: x}]",
        "[{key: agent, text: x}]",
    ],
    "moved": ["mine", "false", "true"],
}
STYLES = {
    "block": "review:\n  by: ana\n  agent: glm\n  level: low\n  NAME: VALUE\n  note: fine\n",
    "flow": "review: {by: ana, agent: glm, level: low, NAME: VALUE, note: fine}\n",
}
HEAD = "---\nid: river-survey\ntype: source_note\ntitle: River survey\n"
TAIL = "---\nThe river rose.\n"


def main() -> None:
    from pyrite.config import KBConfig
    from pyrite.schema import meta_fields
    from pyrite.services import kb_meta_convert as convert

    if hasattr(meta_fields, "RESERVED_SUB_KEYS"):
        raise SystemExit(f"{meta_fields.__file__} already reserves the names: use an older tree")
    rows = []
    for name, values in VALUES.items():
        for value in values:
            for style, mapping in STYLES.items():
                with tempfile.TemporaryDirectory() as tmp:
                    kb = Path(tmp)
                    declared = "".join(f"      - review.{s}\n" for s in ("agent", "level", name))
                    (kb / "kb.yaml").write_text(
                        f"name: kb\ntypes:\n  source_note:\n    meta_fields:\n{declared}"
                    )
                    entry = kb / "river-survey.md"
                    before = HEAD + mapping.replace("NAME", name).replace("VALUE", value) + TAIL
                    entry.write_text(before)
                    plan = convert.plan_move(KBConfig(name="kb", path=kb), fields=[])
                    convert.execute(plan, dry_run=False, commit=False)
                    (line,) = (kb / ".kb/meta/river-survey.jsonl").read_text().splitlines()
                    rows.append(
                        {
                            "name": name,
                            "value": value,
                            "style": style,
                            "before": before,
                            "after": entry.read_text(),
                            "record": json.loads(line),
                        }
                    )
    FIXTURE.write_text(json.dumps(rows, indent=1) + "\n")


if __name__ == "__main__":
    main()
