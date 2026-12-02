#!/usr/bin/env bash
# Run the kb-research-conductor skill for a bounded number of ticks.
#
# Every bound is checked before an agent starts: the tick cap, the time cap,
# the stop file and an empty queue. The loop also stops after a tick that
# closes no ticket. It never stages or commits anything itself; the conductor
# agent does that, for the target KB and the queue only.
#
# A worked example: copy it and change it. See SKILL.md next to this file.
set -euo pipefail

TICKS=3
WORKERS=2
BUDGET=5
MAX_MINUTES=60
STOP_FILE=.research-stop
QUEUE=
KB=
AGENT_CMD=${AGENT_CMD:-claude -p}
ALLOWED_TOOLS=${ALLOWED_TOOLS:-Bash(pyrite:*),Bash(git add:*),Bash(git commit:*),Bash(git status:*),Bash(git -C:*),Bash(mktemp:*),Read,Write,WebFetch,WebSearch,Agent}

usage() {
  cat <<EOF
Usage: loop.sh --queue QUEUE --kb KB [options]

Run the kb-research-conductor skill at most N ticks.

  --queue NAME        the research queue KB (required)
  --kb NAME           the target KB (required)
  --ticks N           most ticks to run (default: $TICKS)
  --workers K         most workers per tick (default: $WORKERS)
  --budget USD        agent budget per tick, as --max-budget-usd (default: $BUDGET)
  --max-minutes M     start no tick after M minutes (default: $MAX_MINUTES)
  --stop-file PATH    start no tick while PATH exists (default: $STOP_FILE)
  -h, --help          show this help

Environment:
  AGENT_CMD           the agent command (default: claude -p)
  ALLOWED_TOOLS       comma-separated tools passed as --allowedTools

Stop it: touch the stop file (before the next tick), or Ctrl-C (now).
EOF
}

die() {
  echo "loop.sh: $1" >&2
  echo "Run loop.sh --help for usage." >&2
  exit 2
}

stop() {
  echo "loop.sh: $1; stopping."
  exit 0
}

while [ $# -gt 0 ]; do
  case $1 in
    --queue) QUEUE=${2-}; shift 2 || die "--queue needs a value" ;;
    --kb) KB=${2-}; shift 2 || die "--kb needs a value" ;;
    --ticks) TICKS=${2-}; shift 2 || die "--ticks needs a value" ;;
    --workers) WORKERS=${2-}; shift 2 || die "--workers needs a value" ;;
    --budget) BUDGET=${2-}; shift 2 || die "--budget needs a value" ;;
    --max-minutes) MAX_MINUTES=${2-}; shift 2 || die "--max-minutes needs a value" ;;
    --stop-file) STOP_FILE=${2-}; shift 2 || die "--stop-file needs a value" ;;
    -h | --help) usage; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

[ -n "$QUEUE" ] || die "--queue is required"
[ -n "$KB" ] || die "--kb is required"
[[ $TICKS =~ ^[1-9][0-9]*$ ]] || die "--ticks must be a whole number of at least 1"
[[ $WORKERS =~ ^[1-9][0-9]*$ ]] || die "--workers must be a whole number of at least 1"
[[ $MAX_MINUTES =~ ^[0-9]+$ ]] || die "--max-minutes must be a whole number"
[[ $BUDGET =~ ^[0-9]+([.][0-9]+)?$ ]] || die "--budget must be a number of dollars"
[ -n "$STOP_FILE" ] || die "--stop-file must not be empty"

trap 'echo "loop.sh: interrupted; the running tick is not committed."; exit 130' INT TERM

json_count() {
  grep -o '"count": [0-9]*' | head -n 1 | grep -o '[0-9]*$'
}

dispatchable_count() {
  pyrite task list -k "$QUEUE" --dispatchable --fields id --format json | json_count
}

done_count() {
  pyrite task list -k "$QUEUE" --status done --fields id --format json | json_count
}

read -r -a agent <<<"$AGENT_CMD"
IFS=, read -r -a tools <<<"$ALLOWED_TOOLS"
started=$(date +%s)
tick=0

while :; do
  [ "$tick" -lt "$TICKS" ] || stop "tick cap ($TICKS) reached"
  [ ! -e "$STOP_FILE" ] || stop "stop file $STOP_FILE present"
  elapsed=$((($(date +%s) - started) / 60))
  [ "$elapsed" -lt "$MAX_MINUTES" ] || stop "time cap ($MAX_MINUTES min) reached"
  open=$(dispatchable_count)
  [ "$open" -gt 0 ] || stop "queue $QUEUE is empty"
  before=$(done_count)
  tick=$((tick + 1))
  echo "loop.sh: tick $tick of $TICKS ($open dispatchable, up to $WORKERS workers)"
  prompt="Use the kb-research-conductor skill to run one tick on queue $QUEUE for KB $KB with at most $WORKERS workers. This is tick $tick of $TICKS. Commit only the two KB directories; never push."
  status=0
  "${agent[@]}" "$prompt" --max-budget-usd "$BUDGET" --allowedTools "${tools[@]}" || status=$?
  [ "$status" -eq 0 ] || { echo "loop.sh: the agent exited $status; stopping." >&2; exit "$status"; }
  closed=$(($(done_count) - before))
  echo "loop.sh: tick $tick closed $closed ticket(s)"
  [ "$closed" -gt 0 ] || stop "tick $tick closed nothing"
done
