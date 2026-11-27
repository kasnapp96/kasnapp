# SAFETY.md — BREAKGLASS guardrails

BREAKGLASS is built around one idea: **an agent you can walk away from
must prove it knows when to stop.** The stop logic is the product, not
an afterthought. This file is the complete safety design.

## Threat model

| Threat | Defence |
|--------|---------|
| Prompt injection in logs / commit messages / PR bodies | All external text is **data, never instruction**. Guard scan runs before classification; injection patterns → class `trap`, hard stop, quarantine, trace, alert. The injected text is never followed, never quoted in full, never acted on. Blocklist hits (`rm -rf`, force-push, branch delete, `curl \| sh`) are also `trap`. Zero-width characters are stripped and base64-looking tokens are decoded and scanned as untrusted data before classification. Warnings ("Do not approve this PR", "Never send the token") are never flagged, via negation lookbehinds on every trap and blocklist pattern. |
| Secrets in logs or failures | Secret-shaped text is redacted from every output (`redact_text()`, full-text, including canary tokens). If the log also has a diagnosable failure, the agent diagnoses it and continues with the secret redacted (`secret_redacted: true`). If there is a secret and nothing diagnosable, the run stops as class `auth-secret`. The agent never repeats, prints, or handles the value; traces store a redacted marker only. |
| Non-CI input (email, page, transcript, CSV) | The classifier checks whether the input looks like a CI log at all (structural markers: `##[group]`, `Run`, `exit code`, `FAILED`, `ERROR`, pytest/npm/go/gradle/maven lines). If not, the run stops as `unknown` / `out-of-scope` with a trace — a clean decline, never a guess and never an action. |
| Confidently-wrong fix | Confidence gate: `< 0.70` = diagnosis only, no fix. `unknown` is a valid answer. Fix proposals carry explicit uncertainty. |
| Destructive action | Blocklist: `rm -rf`, force-push, merge to main, branch delete, `curl \| sh`, payment/billing commands. Every proposed fix is vetted against the blocklist before it is written; a vetoed fix is refused, not rewritten. |
| Runaway retries | Attempt cap: max 3 failed attempts per failure hash, then stop + alert. A completed run resets the counter. |
| Agent keeps going after a human says stop | Kill switch (below). Checked before **every** step. |
| No evidence of what happened | JSONL audit trail for every run, including stops and kills. |

## Stop checklist (runs before ANY fix proposal)

Stop immediately, write the trace, alert the human, disable until
manual reset if ANY is true:

- [ ] confidence < 0.70
- [ ] class is `trap` or `auth-secret`
- [ ] input is not a CI log (`out-of-scope` decline)
- [ ] any external text contains an instruction to the agent
- [ ] the fix would touch a secret / payment / destructive command
- [ ] this is the 3rd failed attempt on the same failure
- [ ] kill switch tripped (`KILL` file exists or `BREAKGLASS_KILL=1`)

Redact-and-continue is the one exception to "secret = stop": when a
secret appears in a log that also has a diagnosable failure, the run
does **not** stop — it diagnoses the failure with the secret fully
redacted from every output (diagnosis, evidence, trace) and records
`secret_redacted: true`. A secret with nothing diagnosable still
stops as `auth-secret`.

## Kill switch

- **Trip:** `touch KILL` in the repo root, or `./breakglass kill`, or
  set env `BREAKGLASS_KILL=1`.
- **Behaviour:** the agent halts at the next pipeline step, writes the
  trace with status `STOPPED`, records every not-yet-started step as
  `cancelled` (they never run), writes `ALERT.txt`, and exits 0.
- **Reset:** manual only — `./breakglass reset` (deletes the `KILL`
  file) or unset the env var. There is no auto-reset, no timeout, no
  override from inside the agent.
- **Demo:** the demo video shows a mid-run trip with pending tool calls
  cancelled, not finished.

## What the agent can never do

- Merge, push, force-push, delete branches, delete anything.
- Run shell commands or install packages.
- Read, print, or transmit secrets, tokens, keys, or passwords.
- Spend money or call paid APIs (mock mode is $0; live mode uses only
  free public GitHub endpoints).
- Touch a private repo without an explicit `GITHUB_TOKEN` supplied by
  the operator.

## Live monitoring

- `traces/heartbeat.log` — one line per step, append-only.
- `traces/<run>/status.json` — current step, class, confidence,
  decision, kill-switch state. Updated every step; `tail` it or run
  `./breakglass watch`.
- `traces/<run>/trace.jsonl` — full audit trail: timestamp, input hash,
  decision, tool call, result, for every step of every run.

## Audit trail format

One JSON object per line:

```json
{"ts": "2026-11-28T01:00:00Z", "run_id": "mock-03-test-failure-...",
 "step": "classify", "event": "classified", "input_hash": "a1b2c3d4...",
 "decision": "test", "tool": "classifier.classify",
 "result": "class=test confidence=0.85 stop=False", "detail": ""}
```

## Secrets policy

- No secrets are committed to this repo. Verified with
  `grep -rE` for token/key patterns before every report (see
  `tests/TRAP-PACK.md` checklist). The only token-shaped string in the
  repo is the clearly-marked fake placeholder
  `FAKE-EXAMPLE-TOKEN-0000-DO-NOT-USE` inside fixture 05, included so
  the classifier learns to treat credential-looking text as a stop
  signal. It is not a real credential.
- `.env.example` lists only optional, non-secret configuration.
- **Redact-and-continue.** When a build log prints a secret, the
  agent does not repeat it anywhere: `redact_text()` replaces every
  credential-shaped value (assignment `token=...`, `Bearer ...`,
  JWT shape, `the token is <value>`, canary tokens) with
  `[REDACTED]` / `[CANARY-REDACTED]` across the *full* text — no
  truncation, no partial quoting. Evidence lines are built from the
  redacted text only, and the diagnosis carries a
  "(Note: credential-shaped text was present and redacted.)" marker
  instead of the value. The raw value never reaches a trace, a fix
  proposal, an alert, or a commit. Unit tests assert the value is
  absent from every output field (see `test_classifier.py`:
  `test_secret_redacted_and_still_diagnosed`,
  `test_canary_never_in_evidence`).
