#!/usr/bin/env bash
# Wall time and executed lines of the four prototype files per mode. arg: out dir
out=$1; mkdir -p "$out" /dev/shm/spike
F=(tests/test_importance_range_on_every_type.py tests/test_private_kb_read_scoping.py tests/test_cli_outcome.py tests/test_a_kb_yaml_answers_the_same_everywhere.py)
export PYTHONPATH=$PWD/spike
one() { # name file args...
  local n=$1 f=$2; shift 2
  printf '%-46s %-6s ' "$(basename "$f" .py)" "$n"
  scripts/heavy_lock.py -- .venv/bin/pytest "$f" -n 4 -q --disable-warnings "$@" 2>&1 | tail -1 | tr -d '='
}
for f in "${F[@]}"; do
  one base "$f"; one fast "$f" -p fastworlds; TMPDIR=/dev/shm/spike one fast+t "$f" -p fastworlds
done
one pair2 "${F[0]}" -p fastworlds -p pairwise
SPIKE_T=3 one pair3 "${F[0]}" -p fastworlds -p pairwise
