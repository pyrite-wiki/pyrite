#!/usr/bin/env bash
# Run the kb-research-conductor skill for a bounded number of ticks.
#
# Every bound is checked before an agent starts: the tick cap, the time cap,
# the stop file and an empty queue. The loop also stops after a tick that
# closes no ticket. It never stages or commits anything itself; the conductor
# agent does that, for the target KB and the queue only. By default the agent
# may run only the conductor's four git commands, as exact strings with the
# paths resolved here, so it cannot push, reset, clean, add -A or commit -a.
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
BASE_TOOLS='Bash(pyrite:*),Bash(mktemp:*),Read,Write,WebFetch,WebSearch,Agent'
USER_TOOLS=${ALLOWED_TOOLS-}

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
  ALLOWED_TOOLS       comma-separated tools passed as --allowedTools, replacing
                      the default (pyrite, files, web, sub-agents, and the
                      conductor's exact git commands for this KB and queue)

Stop it: touch the stop file (before the next tick), or Ctrl-C (now).
EOF
}

die() {
  echo "loop.sh: $1" >&2
  echo "Run loop.sh --help for usage." >&2
  exit 2
}

fail() {
  echo "loop.sh: $1" >&2
  exit 1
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

msg_file=$(mktemp)
trap 'rm -f "$msg_file"' EXIT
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

# The path pyrite has registered for a KB, read from `pyrite kb list`.
kb_dir() {
  pyrite kb list --format json | awk -v want="$1" '
    /"name": / { n = $0; sub(/.*"name": "/, "", n); sub(/".*/, "", n) }
    /"path": / && n == want { p = $0; sub(/.*"path": "/, "", p); sub(/",?[[:space:]]*$/, "", p); print p; exit }'
}

# A path that can sit inside an exact permission rule: no spaces, quotes,
# backslashes, wildcards, parentheses or commas.
rule_safe() {
  case $1 in
    '' | *[[:space:]\"\'\\*\(\),]*) return 1 ;;
  esac
}

# Grant git only when the KB and the queue are in one work tree, and then only
# the conductor's four commands with these exact paths.
git_rules=
commit_note="The KB and the queue are not in one git work tree: skip the commit and say so."
kb_path=$(kb_dir "$KB") || kb_path=
queue_path=$(kb_dir "$QUEUE") || queue_path=
if [ -n "$kb_path" ] && [ -n "$queue_path" ] && command -v git >/dev/null; then
  kb_top=$(git -C "$kb_path" rev-parse --show-toplevel 2>/dev/null) || kb_top=
  queue_top=$(git -C "$queue_path" rev-parse --show-toplevel 2>/dev/null) || queue_top=
  if [ -n "$kb_top" ] && [ "$kb_top" = "$queue_top" ] &&
    rule_safe "$kb_top" && rule_safe "$kb_path" && rule_safe "$queue_path" && rule_safe "$msg_file"; then
    add_cmd="git -C $kb_top add -- $kb_path $queue_path"
    commit_cmd="git -C $kb_top commit -F $msg_file -- $kb_path $queue_path"
    git_rules="Bash(git -C $kb_path rev-parse --show-toplevel),Bash(git -C $queue_path rev-parse --show-toplevel),Bash($add_cmd),Bash($commit_cmd)"
    commit_note="Repository: $kb_top. Write the commit message to $msg_file, then run exactly: $add_cmd ; then: $commit_cmd"
  fi
fi
stop_rule=
if rule_safe "$STOP_FILE"; then
  stop_rule="Bash(touch $STOP_FILE)"
fi
ALLOWED_TOOLS=${USER_TOOLS:-$BASE_TOOLS${stop_rule:+,$stop_rule}${git_rules:+,$git_rules}}

read -r -a agent <<<"$AGENT_CMD"
IFS=, read -r -a tools <<<"$ALLOWED_TOOLS"
started=$(date +%s)
tick=0

while :; do
  [ "$tick" -lt "$TICKS" ] || stop "tick cap ($TICKS) reached"
  [ ! -e "$STOP_FILE" ] || stop "stop file $STOP_FILE present"
  elapsed=$((($(date +%s) - started) / 60))
  [ "$elapsed" -lt "$MAX_MINUTES" ] || stop "time cap ($MAX_MINUTES min) reached"
  open=$(dispatchable_count) || fail "could not read a count from pyrite task list -k $QUEUE --dispatchable"
  [ "$open" -gt 0 ] || stop "queue $QUEUE is empty"
  before=$(done_count) || fail "could not read a count from pyrite task list -k $QUEUE --status done"
  tick=$((tick + 1))
  echo "loop.sh: tick $tick of $TICKS ($open dispatchable, up to $WORKERS workers)"
  prompt="Use the kb-research-conductor skill to run one tick on queue $QUEUE for KB $KB with at most $WORKERS workers. This is tick $tick of $TICKS. $commit_note Stop file: $STOP_FILE. Never push."
  status=0
  "${agent[@]}" "$prompt" --max-budget-usd "$BUDGET" --allowedTools "${tools[@]}" || status=$?
  [ "$status" -eq 0 ] || { echo "loop.sh: the agent exited $status; stopping." >&2; exit "$status"; }
  after=$(done_count) || fail "could not read a count from pyrite task list -k $QUEUE --status done"
  closed=$((after - before))
  echo "loop.sh: tick $tick closed $closed ticket(s)"
  [ "$closed" -gt 0 ] || stop "tick $tick closed nothing"
done
