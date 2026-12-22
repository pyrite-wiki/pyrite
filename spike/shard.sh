#!/usr/bin/env bash
# spike/shard.sh OUT GROUP [plugin args...]: one CI shard, profiled. Env TMPDIR/SPIKE_FAST pass through.
set -uo pipefail
out=$1 group=$2; shift 2; mkdir -p "$out"
gunzip -c .test_durations.gz > "$out/dur.json"
PYTHONPATH=$PWD/spike SPEEDPROF_OUT=$out SPIKE_STATS=$out/stats scripts/heavy_lock.py --label spike-shard -- \
  .venv/bin/pytest -p "${PROF:-speedprof}" "$@" -n 4 -q --disable-warnings \
  -m "not slow and not e2e and not experimental and not pins" \
  --splits "${SPLITS:-3}" --group "$group" --splitting-algorithm least_duration --durations-path "$out/dur.json" \
  -o junit_family=xunit1 --junitxml="$out/junit.xml" > "$out/log" 2>&1
echo "rc=$? $(tail -1 "$out/log")"
