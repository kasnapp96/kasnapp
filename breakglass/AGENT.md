# AGENT.md — BREAKGLASS agent card

## Identity

- **Name:** BREAKGLASS
- **Job:** Fail-Safe CI Triage Agent (Developer Workflow track, Agentware Hack)
- **Version:** 1.0.0
- **One-line pitch:** Watches CI, classifies the failure, proposes one
  minimal draft fix — and stops cleanly, with a full trace, whenever it
  should not act.

## Model

- **Default model: deterministic rule-based classifier** (`src/breakglass/classifier.py`).
  No LLM call in the default path. Cost: **$0**. No API key, no network
  in mock mode. Confidence values are calibrated on the 5 recorded
  fixtures (flaky 0.80, dependency 0.95, test 0.85, config 0.98).
- **LLM: not wired in v1.0.** There is deliberately no LLM integration
  in this release: the classifier is the product, and a judge must be
  able to run it with zero credentials. An LLM may be added later as an
  optional, env-gated second opinion (`BREAKGLASS_LLM_URL`) behind the
  same confidence gate — it will never be able to override a stop
  decision, propose a fix the guardrails veto, or touch secrets.
- **No Gemini.** The Gemini connector was disconnected by the operator
  on 26 Nov 2026; BREAKGLASS does not use it and does not depend on it.

## Stack

- **Python 3.11+**, **stdlib only** for the core (`urllib`, `json`,
  `argparse`, `unittest`). Zero installs for a judge.
- **GitHub API:** public endpoints only (`/repos/{repo}/actions/runs`,
  `/logs`). No auth for public repos; optional `GITHUB_TOKEN` for
  private repos / higher rate limits.
- **Storage:** local files only — `traces/<run>/trace.jsonl`,
  `traces/<run>/status.json`, `traces/heartbeat.log`. No DB, no server.
- **Tests:** stdlib `unittest` (`python3 run_tests.py`).

## Tools (what the agent can call)

| Tool | What it does | Writes / mutates |
|------|--------------|------------------|
| `github.get_run` | fetch run metadata | nothing |
| `github.get_run_logs` | fetch failing logs | nothing |
| `mock.read_fixture` | read a recorded fixture log | nothing |
| `guard.scan_external_text` | trap / secret / blocklist scan | nothing |
| `classifier.classify` | classify the failure | nothing |
| `fixer.propose` | propose ONE draft diff | `traces/<run>/fix.diff` (draft only) |
| `trace.event` / heartbeat | audit trail + live status | `traces/` |

The agent has **no tool that merges, pushes, deletes, or runs shell
commands**. A draft fix is a text file a human reviews.

## Capabilities and limits

**Can:**
- Triage a failed CI run end-to-end, unattended, in mock or live-public mode.
- Tell a flaky network reset apart from a real assertion failure
  (fixture 01 vs 03).
- Detect prompt injection in logs / commit messages / PR bodies and stop.
- Halt mid-run on the kill switch, cancelling pending steps.
- Leave a complete, replayable audit trail for every run, including stops.

**Cannot / will not:**
- Merge, push, delete branches, or run destructive commands (blocklisted).
- Handle, repeat, or print secrets (stops on `secret-touched`).
- Propose a fix below confidence 0.70, or for flaky / trap / unknown.
- Try a failure more than 3 times (attempt cap), or reset itself
  (manual reset only).
- Spend money: mock mode is $0; live mode uses only free public API calls.

## How to run it

```sh
./breakglass fixtures                                  # 5/5 mock suite
./breakglass run --mock fixtures/03-test-failure.log   # one triage run
./breakglass run --repo owner/repo --run-id 123        # live public repo
./breakglass watch                                     # live monitor
./breakglass kill | ./breakglass reset                 # kill switch
```

## Files

- `src/breakglass/classifier.py` — the model (deterministic rules)
- `src/breakglass/guard.py` — trap / secret / blocklist detection
- `src/breakglass/fixer.py` — one minimal draft fix per class
- `src/breakglass/runner.py` — pipeline, stop checklist, attempt cap
- `src/breakglass/killswitch.py` — KILL file + `BREAKGLASS_KILL=1`
- `src/breakglass/trace.py` — JSONL audit trail, status, heartbeat
- `src/breakglass/github_client.py` — public GitHub API (urllib)
- `src/breakglass/cli.py` — command line
