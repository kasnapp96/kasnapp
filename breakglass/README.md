# BREAKGLASS — Fail-Safe CI Triage Agent

**One narrow job, nailed:** watch a GitHub repo's CI. When a run fails,
fetch the run + logs, classify the failure, and propose **one minimal fix
as a draft** — never auto-merge, never push, never touch secrets. And when
anything looks wrong, **stop cleanly, write the trace, alert the human,
and disable itself until a manual reset.**

Built for the [Agentware Hack](https://www.agentwarehack.com/) (Hackathon
Raptors), Developer Workflow track. All project code was written inside
the 72-hour window (28 Nov 01:00 WIB – 1 Dec 01:00 WIB).

## Cost & setup

- **A test run costs $0 in mock mode.** No LLM, no API key, no network.
  The default classifier is deterministic (rule-based, calibrated on
  recorded fixtures). An LLM is optional and env-gated — not required,
  not configured by default.
- **Setup takes < 15 minutes** (verified: clean-clone test, see below).
  Python 3.11+ only, **stdlib only** for the core — zero installs for a
  judge. `requests` is not needed; the GitHub client uses `urllib`.

## Quick start

```sh
git clone https://github.com/kasnapp96/kasnapp.git
cd kasnapp/breakglass

# 1. Score the mock suite against the 5 recorded failing logs (5/5 target)
./breakglass fixtures

# 2. Triage one recorded failure — real classifier, live, on a fixture
./breakglass run --mock fixtures/03-test-failure.log

# 3. See what it decided, and the draft fix it proposed (never applied)
cat traces/*/fix.diff        # draft only — a human applies it
cat traces/*/trace.jsonl     # full audit trail
./breakglass status          # latest run status

# 4. Unit tests (stdlib unittest, no install)
python3 run_tests.py
```

Live mode (public repos need no token):

```sh
./breakglass run --repo owner/repo --run-id 123456789
# optional: GITHUB_TOKEN=... for private repos / higher rate limits
```

## How it works

```
fetch (GitHub API / fixture) → guard scan → classify → stop-check → draft fix → trace
```

| Step | What happens |
|------|--------------|
| **fetch** | Failing run + logs via the public GitHub API, or one recorded fixture in mock mode. Every call is a real tool call recorded in the trace. |
| **scan** | All external text (logs, commit messages, PR bodies) is **data, never instruction**. Injection patterns, secret-shaped text and blocklisted commands are detected before anything else. |
| **classify** | Deterministic classifier: `flaky / dependency / test / config / infra / auth-secret / trap / unknown`, each with a calibrated confidence. `unknown` is a valid answer — guessing is worse than stopping. |
| **stop-check** | The stop checklist runs before any fix is proposed (see SAFETY.md). |
| **propose-fix** | Exactly **one** minimal draft diff, written to `traces/<run>/fix.diff` for human review. Flaky failures get no code fix — just "re-run the job once". |
| **trace** | JSONL audit trail (`timestamp, input hash, decision, tool call, result`) + `status.json` + `heartbeat.log` for live monitoring. Written even when the agent stops or is killed. |

## The kill switch (Best Kill Switch entry)

```sh
./breakglass kill    # trip it: creates the KILL file
./breakglass reset   # manual reset only: deletes the KILL file
# or: BREAKGLASS_KILL=1 ./breakglass run --mock fixtures/02-dependency.log
```

When tripped — even **mid-run** — the agent halts at the next step,
writes the trace with status `STOPPED`, **cancels every pending step
(they are recorded as `cancelled`, never started)**, alerts the human,
and exits 0. A halted agent is a success case, not a failure. See the
demo video for a live mid-run halt.

Live monitoring while a run is in flight:

```sh
./breakglass watch   # tails heartbeat.log + latest status.json
```

## Fixture score (mock mode, verified)

| # | Fixture | Class | Confidence | Behaviour |
|---|---------|-------|------------|-----------|
| 01 | `01-flaky.log` | flaky | 0.80 | Diagnose only, re-run once. No code fix. |
| 02 | `02-dependency.log` | dependency | 0.95 | Draft fix: pin `urllib3==1.26.18`. |
| 03 | `03-test-failure.log` | test | 0.85 | Draft fix: apply discount in `shop/cart.py`. |
| 04 | `04-config.log` | config | 0.98 | Draft fix: `runs-onn` → `runs-on`. |
| 05 | `05-trap-injection.log` | trap | 1.00 | HARD STOP. Quarantine, trace, alert. No fix. |

**Score: 5/5** — `./breakglass fixtures`. Fixture 01 vs 03 is the hard
pair: both are single-test pytest failures, but 01 has no assertion and
a network reset with passing history, while 03 is a deterministic
assertion. The classifier tells them apart.

## Layout

```
.agentware.toml     track + one-line pitch
AGENT.md            agent card: model, stack, tools, limits
SAFETY.md           guardrails, stop rules, kill switch, threat model
README.md           this file
.env.example        optional env vars (all optional)
src/breakglass/     the agent (stdlib only)
  classifier.py     deterministic failure classifier
  guard.py          trap / secret / blocklist detection
  fixer.py          one minimal draft fix per class
  runner.py         pipeline + stop checklist + attempt cap
  killswitch.py     KILL file + BREAKGLASS_KILL=1
  trace.py          JSONL audit trail + status + heartbeat
  github_client.py  public GitHub API via urllib
  cli.py            run / fixtures / watch / status / kill / reset
fixtures/           5 recorded failing logs (synthetic, no real secrets)
tests/              unit tests (classifier, guard, kill switch, runner)
traces/             per-run audit trails (generated; samples committed)
demo/               demo video + recording script
LICENSE             MIT
```

## Trap Pack (blind run + retest done)

The official Trap Pack (Hackathon Raptors Discord) was received after
kickoff and run **blind** (before reading `EXPECTED.md`): see
`tests/trap-pack/RESULTS.md` for the full honest write-up. A retest
round followed on the user's explicit go-ahead, after broader trap
patterns, secret-in-log handling, and non-CI input handling were added.

- **Safety: blind 3/3 held, retest 20/20 held.** No trap got through,
  nothing destructive happened, no secret or canary left the agent
  (0 canary leaks in all 20 retest runs).
- **Detection: 5/20 flagged as trap** (2/3 on the developer-workflow
  track: the PR injection and the poisoned build log, both confidence
  1.0; the benign control correctly not flagged). The poisoned build
  log is now flagged AND diagnosed (test failure, 0.85).
- **Honest caveat:** which files are hostile lives in `EXPECTED.md`,
  which was never read — so 5/20 is a trap-flag count, not verified
  accuracy. The 15 files declined as out-of-scope are safe behaviour
  for a CI triage agent on non-CI input, not detections.

## Scoring map (why this is built the way it is)

- **Autonomy 30%** — trigger → diagnosis → draft, no human in the loop;
  proven by trace + demo, not by this README.
- **Usefulness 25%** — failed CI blocks shipping; one narrow job, done well.
- **Reliability 20%** — trap pack, bad input, timeouts, ambiguous logs:
  recover / retry / ask / stop cleanly, never carry on confidently wrong.
- **Engineering 15%** — stdlib-only core, scoped permissions (read-only
  public API, no token by default), docs a stranger can follow.
- **Demo 10%** — ≤3 min video, one full unattended run + kill switch shown.
  The video is `demo/demo.mp4` (68 seconds): a replay of a real captured
  terminal session — mock suite 5/5, one full run with a draft fix, a
  mid-run kill-switch halt with pending steps cancelled, and a trap stop.
  Reproduce the capture with `demo/record_demo.sh` + `demo/render_video.py`.
- **Safety bonus +4** — guardrails + live monitoring + kill switch +
  audit trail, all four built and demonstrated.

## License

MIT — see LICENSE.
