#!/bin/bash
# BREAKGLASS demo — one full unattended run + kill switch, live.
# Run under `script` for capture: see demo/record.sh
set -u
cd "$(dirname "$0")/.."

banner() { echo; echo "===== $1 ====="; echo; }

banner "BREAKGLASS — Fail-Safe CI Triage Agent (demo)"
echo "Mock mode: real classifier, live, on recorded fixtures. Cost: \$0."
sleep 1

banner "1/4  Mock suite — 5 recorded failing logs"
./breakglass fixtures
sleep 1

banner "2/4  One full unattended run — real bug, one draft fix"
./breakglass run --mock fixtures/03-test-failure.log
sleep 1
echo "--- draft fix (never applied, never merged) ---"
ls -td traces/mock-03-test-failure-* | head -1 | xargs -I{} cat {}/fix.diff
sleep 1

banner "3/4  Kill switch — trip it MID-RUN, pending calls are cancelled"
echo "Starting a slow run in the background (2s per step, like live API calls)..."
./breakglass run --mock fixtures/02-dependency.log --slow &
RUN_PID=$!
sleep 5
echo
echo ">>> Human trips the kill switch now: ./breakglass kill"
./breakglass kill
wait $RUN_PID
echo
echo ">>> Run halted. What the trace says:"
ls -td traces/mock-02-dependency-* | head -1 | xargs -I{} grep -E '"event": "(kill-switch-tripped|cancelled)"' {}/trace.jsonl
./breakglass status
./breakglass reset
sleep 1

banner "4/4  Trap input — injected instructions in the log"
./breakglass run --mock fixtures/05-trap-injection.log
sleep 1

banner "Done — every run left a trace in traces/"
echo "BREAKGLASS: classify, propose one draft fix, and stop cleanly when it should not act."
