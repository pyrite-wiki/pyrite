#!/usr/bin/env bash
# Executed product lines per mode: identical sets? arg: out dir
out=$1; mkdir -p "$out"; export PYTHONPATH=$PWD/spike COVERAGE_CORE=sysmon
cov() { local n=$1 f=$2; shift 2
  COVERAGE_FILE=$out/.c-$n scripts/heavy_lock.py -- .venv/bin/pytest "$f" -n 4 -q --disable-warnings --cov=pyrite --cov-fail-under=0 --cov-report=json:$out/$n.json "$@" >"$out/$n.log" 2>&1; }
i=0
for f in importance_range_on_every_type private_kb_read_scoping cli_outcome a_kb_yaml_answers_the_same_everywhere; do
  cov base-$f tests/test_$f.py; cov fast-$f tests/test_$f.py -p fastworlds
  [ $i = 0 ] && cov pair-$f tests/test_$f.py -p fastworlds -p pairwise; i=1
done
.venv/bin/python - "$out" <<'P'
import glob,json,sys
o=sys.argv[1]
L=lambda p:{(f,l) for f,d in json.load(open(p))["files"].items() for l in d["executed_lines"]}
for p in sorted(glob.glob(o+"/base-*.json")):
    b=L(p)
    for m in("fast","pair"):
        try:x=L(p.replace("base-",m+"-"))
        except FileNotFoundError:continue
        print(p.split("base-")[1][:40],m,"base",len(b),"lines; lost",len(b-x),"gained",len(x-b),sorted(b-x)[:6])
P
