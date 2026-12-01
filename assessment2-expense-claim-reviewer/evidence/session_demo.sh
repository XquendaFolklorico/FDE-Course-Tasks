#!/usr/bin/env bash
# Reproduces the R3 evidence: intake -> review -> follow-up -> full restart -> follow-ups.
# Every step is a SEPARATE Python process, so nothing survives in memory between them;
# only the files (inbox/, outbox/, state/sessions.json) and the SDK's saved session do.
#   bash evidence/session_demo.sh            (writes evidence/session_restart_transcript.txt)
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
OUT=evidence/session_restart_transcript.txt
step() { echo; echo "================================================================"; echo "## $*"; echo "## $(date -u +%FT%TZ)"; echo "================================================================"; }
run() { echo "\$ $*"; "$@" 2>&1 | grep -v "claude.ai connectors"; }

{
step "1. INTAKE: submit a new claim from the command line (process 1)"
run $PY -m expense_app submit --employee "Omar Haddad" --expense-date 2026-11-24 --category travel \
  --vendor Uber --amount 38.50 --currency USD --receipt no --pre-approval "" \
  --description "Ride share from the hotel to the Dell customer site in Round Rock for the quarterly review."
CLAIM=$(ls -t inbox/CLM-5*.json | head -1 | xargs basename | sed 's/.json//')
echo "Saved file on disk:"; run cat "inbox/$CLAIM.json"

step "2. REVIEW $CLAIM with the agent (process 2)"
run $PY -m expense_app review "$CLAIM"

step "3. FOLLOW-UP #1 (process 3)"
run $PY -m expense_app ask "$CLAIM" "What exactly does the employee need to send us, and why?"

step "4. FULL RESTART: no application process is running; only files remain"
echo "\$ ps -C python,python3 -o pid=,args= | grep -- '-m expense_app' || echo 'no expense_app process running'"
ps -C python,python3 -o pid=,args= | grep -- '-m expense_app' || echo 'no expense_app process running'
echo "Saved session mapping (state/sessions.json -> $CLAIM):"
$PY -c "import json;print(json.load(open('state/sessions.json'))['$CLAIM'])"

step "5. FOLLOW-UP #2 after the restart, with NEW facts -> decision must be updated (process 4)"
run $PY -m expense_app ask "$CLAIM" "Update: the employee has now emailed the Uber receipt. It shows vendor Uber, date 24 November 2026 and amount USD 38.50. Please update your review."

step "6. FOLLOW-UP #3 (process 5): does the agent still know the claim and its history?"
run $PY -m expense_app ask "$CLAIM" "Remind me: which claim are we discussing, what did you recommend first, and what is the recommendation now?"

step "7. The saved decision file after the follow-ups (revision bumped)"
run cat "outbox/$CLAIM.json"
} | tee "$OUT"
