"""Plant one-line bugs, run the files that should catch them under each mode,
compare the set of red tests. Restores every file. Run on a clean tree, alone.

  python spike/mutants.py [mutant...]
"""

import os
import re
import subprocess
import sys
import time

T = "tests/"
IMP, PRIV, OUTC, KBY = (
    T + f
    for f in (
        "test_importance_range_on_every_type.py",
        "test_private_kb_read_scoping.py",
        "test_cli_outcome.py",
        "test_a_kb_yaml_answers_the_same_everywhere.py",
    )
)
MUTANTS = {
    "imp-range": (
        IMP,
        "pyrite/schema/validators.py",
        "return value if 1 <= value <= 10 else None",
        "return value if 1 <= value <= 11 else None",
    ),
    "imp-bool": (
        IMP,
        "pyrite/schema/validators.py",
        "    if isinstance(importance, bool):\n        return None\n    if isinstance(importance, int)",
        "    if isinstance(importance, int)",
    ),
    "imp-3way": (
        IMP,
        "pyrite/models/base.py",
        "if importance is not None and not validate_importance(importance):",
        'if importance is not None and not validate_importance(importance) and not (importance == 10.5 and self.entry_type == "event" and "importance" in (self.metadata or {})):',
    ),
    "private-kb": (
        PRIV,
        "pyrite/services/access_policy.py",
        '            if kb_default_role == "none":\n                return None',
        '            if kb_default_role == "none":\n                return user["role"]',
    ),
    "cli-root": (
        OUTC,
        "pyrite/utils/errors.py",
        "        if isinstance(raised, PyriteError | ValueError):\n            return _error_answer(_refusal_payload",
        "        if isinstance(raised, Exception):\n            return _error_answer(_refusal_payload",
    ),
    "kb-yaml": (
        KBY,
        "pyrite/utils/yaml.py",
        "        # Nothing but a mapping or a typed Pyrite error leaves here.\n        raise KBConfigInvalidError() from e",
        "        # Nothing but a mapping or a typed Pyrite error leaves here.\n        return {}",
    ),
}
MODES = {"base": [], "fast": ["-p", "fastworlds"], "pair": ["-p", "fastworlds", "-p", "pairwise"]}


def run(file, mode):
    env = {**os.environ, "PYTHONPATH": os.path.abspath("spike")}
    t = time.time()
    r = subprocess.run(
        [
            "scripts/heavy_lock.py",
            "--",
            ".venv/bin/pytest",
            *MODES[mode],
            file,
            "-n",
            "4",
            "-q",
            "--tb=no",
            "--disable-warnings",
            "-rfE",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    red = set(re.findall(r"^(?:FAILED|ERROR) (.*?)(?: - .*)?$", r.stdout, re.M))
    return red, r.stdout.strip().splitlines()[-1].strip("= "), time.time() - t


assert not subprocess.run(
    ["git", "status", "--porcelain", "-uno"], capture_output=True, text=True
).stdout, "tree not clean"
for name in sys.argv[1:] or MUTANTS:
    file, src, old, new = MUTANTS[name]
    text = open(src).read()
    assert text.count(old) == 1, (name, text.count(old))
    try:
        open(src, "w").write(text.replace(old, new))
        reds = {}
        for mode in MODES if file == IMP else ("base", "fast"):
            reds[mode], line, s = run(file, mode)
            print(f"{name:11} {mode:5} red={len(reds[mode]):4} {s:5.0f}s  {line}", flush=True)
        print(
            f"{name:11} fast reds == base reds: {reds['fast'] == reds['base']}",
            *sorted(reds["fast"] ^ reds["base"])[:3],
            flush=True,
        )
    finally:
        open(src, "w").write(text)
