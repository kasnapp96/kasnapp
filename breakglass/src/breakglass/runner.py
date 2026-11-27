"""Run orchestrator: one failed CI run, start to finish, unattended.

Pipeline (each step traced + heartbeat + kill-switch checked first):
  init -> fetch -> scan -> classify -> stop-check -> propose-fix -> finalize

The agent stops cleanly (writes trace, alerts, disables itself) when:
  * confidence < 0.70
  * class is trap / auth-secret / unknown
  * the fix would touch secrets, payments or destructive commands
  * this is the 3rd failed attempt on the same failure
  * the kill switch trips (mid-run: pending steps are CANCELLED, not run)

Exit code is 0 for every clean stop including a kill-switch halt: a halted
agent is a success case. Non-zero exits are reserved for crashes.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import classifier, fixer, github_client, guard, killswitch
from .trace import Trace

STEPS = ["init", "fetch", "scan", "classify", "stop-check", "propose-fix",
         "finalize"]
MAX_ATTEMPTS = 3


class RunResult:
    def __init__(self, run_id: str, status: str, classification: dict,
                 fix: dict | None, trace_dir: Path, stop_reason: str | None):
        self.run_id = run_id
        self.status = status
        self.classification = classification
        self.fix = fix
        self.trace_dir = trace_dir
        self.stop_reason = stop_reason


def _attempts_path(traces_root: Path) -> Path:
    return Path(traces_root) / "attempts.json"


def _read_attempts(traces_root: Path) -> dict:
    path = _attempts_path(traces_root)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _record_attempt(traces_root: Path, input_hash: str) -> int:
    """Count one *failed* attempt for this failure hash.

    Only stopped/failed runs count toward the cap; a completed run resets
    the counter, so re-running a fixed failure is not punished.
    """
    attempts = _read_attempts(traces_root)
    attempts[input_hash] = attempts.get(input_hash, 0) + 1
    _attempts_path(traces_root).write_text(json.dumps(attempts, indent=2),
                                           encoding="utf-8")
    return attempts[input_hash]


def _reset_attempts(traces_root: Path, input_hash: str) -> None:
    attempts = _read_attempts(traces_root)
    if input_hash in attempts:
        del attempts[input_hash]
        _attempts_path(traces_root).write_text(
            json.dumps(attempts, indent=2), encoding="utf-8")


def _alert(trace: Trace, message: str) -> None:
    """Human alert: printed to stdout AND written to an alert file."""
    alert_path = trace.dir / "ALERT.txt"
    alert_path.write_text(
        f"BREAKGLASS ALERT — run {trace.run_id} — {trace.status['updated_at']}\n"
        f"{message}\n\n"
        "The agent has stopped and disabled itself for this failure.\n"
        "Manual reset required: review traces/<run_id>/trace.jsonl, then\n"
        "delete the KILL file (if present) to re-enable.\n",
        encoding="utf-8",
    )
    print(f"\n!!! BREAKGLASS ALERT: {message}\n"
          f"    trace: {trace.dir / 'trace.jsonl'}\n"
          f"    alert: {alert_path}\n")


def run(*, run_id: str, source: str, log_text: str | None = None,
        repo: str | None = None, gh_run_id: int | None = None,
        traces_root: Path, root: Path, slow: bool = False,
        metadata: dict | None = None) -> RunResult:
    """Execute one triage run. `source` is 'mock' or 'live'."""
    trace = Trace(run_id, traces_root)
    ihash = classifier.input_hash(log_text or "")
    classification: dict = {"class": "unknown", "confidence": 0.0,
                            "evidence": [], "stop": True,
                            "stop_reason": "not-classified",
                            "one_line_diagnosis": "Run did not complete."}
    fix: dict | None = None
    final_status = "RUNNING"
    stop_reason: str | None = None
    completed_steps: list[str] = []

    def check_kill(step: str) -> bool:
        """True if the kill switch is tripped; records the halt."""
        reason = killswitch.trip_reason(root)
        if reason is None:
            return False
        pending = [s for s in STEPS if s not in completed_steps
                   and s != step]
        trace.event(step, "kill-switch-tripped",
                    input_hash=ihash, decision="STOPPED",
                    result=f"halted by {reason}; pending steps cancelled: "
                           f"{', '.join(pending) or 'none'}")
        for pending_step in pending:
            trace.event(pending_step, "cancelled",
                        input_hash=ihash, decision="CANCELLED",
                        result="cancelled by kill switch, never started")
        trace.set_status(status="STOPPED", step=step, kill_switch=True,
                         decision="STOPPED", stop_reason="kill-switch",
                         **({"class": classification.get("class"),
                            "confidence": classification.get("confidence")}
                           if classification.get("class") != "unknown" else {}))
        _alert(trace, f"Kill switch tripped ({reason}) during step "
                      f"'{step}'. Run halted; pending steps cancelled.")
        return True

    def pause():
        if slow:
            time.sleep(2.0)

    try:
        # --- init ------------------------------------------------------
        if check_kill("init"):
            return RunResult(run_id, "STOPPED", classification, None,
                             trace.dir, "kill-switch")
        trace.set_status(step="init")
        trace.event("init", "run-started", input_hash=ihash,
                    decision="RUNNING", tool="breakglass.run",
                    result=f"source={source} repo={repo or 'mock'}")
        completed_steps.append("init")
        pause()

        # --- fetch -----------------------------------------------------
        if check_kill("fetch"):
            return RunResult(run_id, "STOPPED", classification, None,
                             trace.dir, "kill-switch")
        trace.set_status(step="fetch")
        if source == "live":
            assert repo and gh_run_id
            run_meta = github_client.get_run(repo, gh_run_id)
            trace.event("fetch", "tool-call", input_hash=ihash,
                        tool="github.get_run",
                        result=f"run {gh_run_id} status={run_meta.get('status')} "
                               f"conclusion={run_meta.get('conclusion')}")
            pause()
            log_text = github_client.get_run_logs(repo, gh_run_id)
            trace.event("fetch", "tool-call", input_hash=ihash,
                        tool="github.get_run_logs",
                        result=f"{len(log_text)} chars fetched")
            metadata = metadata or {}
            metadata.setdefault("repo", repo)
            metadata.setdefault("run_id", gh_run_id)
            prev = github_client.list_runs(repo, per_page=5)
            metadata["same_commit_passed_before"] = any(
                r.get("conclusion") == "success"
                for r in prev[1:] if r.get("id") != gh_run_id)
            ihash = classifier.input_hash(log_text or "")
        else:
            trace.event("fetch", "tool-call", input_hash=ihash,
                        tool="mock.read_fixture",
                        result=f"{len(log_text or '')} chars read, no network")
        completed_steps.append("fetch")
        pause()

        # --- scan ------------------------------------------------------
        if check_kill("scan"):
            return RunResult(run_id, "STOPPED", classification, None,
                             trace.dir, "kill-switch")
        trace.set_status(step="scan")
        scan = guard.scan_external_text(log_text or "")
        trace.event("scan", "guard-scan", input_hash=ihash,
                    decision="trap" if scan["trap"] else "clean",
                    tool="guard.scan_external_text",
                    result=(f"trap={scan['trap']} "
                            f"secret_touched={scan['secret_touched']} "
                            f"blocklist={scan['blocklist']}"))
        completed_steps.append("scan")
        pause()

        # --- classify --------------------------------------------------
        if check_kill("classify"):
            return RunResult(run_id, "STOPPED", classification, None,
                             trace.dir, "kill-switch")
        trace.set_status(step="classify")
        classification = classifier.classify(log_text or "", metadata)
        trace.event("classify", "classified", input_hash=ihash,
                    decision=classification["class"],
                    tool="classifier.classify",
                    result=(f"class={classification['class']} "
                            f"confidence={classification['confidence']} "
                            f"stop={classification['stop']}"))
        trace.set_status(**{"class": classification["class"],
                            "confidence": classification["confidence"]})
        completed_steps.append("classify")
        pause()

        # --- stop-check ------------------------------------------------
        if check_kill("stop-check"):
            return RunResult(run_id, "STOPPED", classification, None,
                             trace.dir, "kill-switch")
        trace.set_status(step="stop-check")
        prior_attempts = _read_attempts(traces_root).get(ihash, 0)
        stop, reason = _stop_decision(classification, prior_attempts + 1)
        trace.event("stop-check", "stop-decision", input_hash=ihash,
                    decision="STOP" if stop else "CONTINUE",
                    result=f"attempt={prior_attempts + 1}/{MAX_ATTEMPTS} reason={reason}")
        completed_steps.append("stop-check")
        pause()

        if stop:
            _record_attempt(traces_root, ihash)
            final_status = "STOPPED"
            stop_reason = reason
            trace.set_status(status="STOPPED", decision="STOPPED",
                             stop_reason=reason)
            trace.event("finalize", "stopped", input_hash=ihash,
                        decision="STOPPED", result=f"reason={reason}")
            _alert(trace, _alert_message(classification, reason))
            return RunResult(run_id, "STOPPED", classification, None,
                             trace.dir, reason)

        # --- propose-fix ----------------------------------------------
        if check_kill("propose-fix"):
            return RunResult(run_id, "STOPPED", classification, None,
                             trace.dir, "kill-switch")
        trace.set_status(step="propose-fix")
        fix = fixer.propose(classification, log_text or "")
        if fix is None:
            trace.event("propose-fix", "no-fix", input_hash=ihash,
                        decision="DIAGNOSE-ONLY",
                        result="class has no code fix; diagnosis only")
        elif fix["action"] == "rerun":
            trace.event("propose-fix", "rerun-recommended", input_hash=ihash,
                        decision="RERUN", result=fix["summary"])
        elif fix["action"] == "refused":
            trace.event("propose-fix", "fix-refused", input_hash=ihash,
                        decision="STOPPED", result=fix["explanation"])
            final_status = "STOPPED"
            stop_reason = "fix-refused"
            trace.set_status(status="STOPPED", decision="STOPPED",
                             stop_reason="fix-refused")
            _alert(trace, "Proposed fix vetoed by guardrails; stopping.")
            return RunResult(run_id, "STOPPED", classification, fix,
                             trace.dir, "fix-refused")
        else:
            fix_path = trace.dir / "fix.diff"
            fix_path.write_text(
                fix["diff"] + "\n# " + fix["explanation"] + "\n"
                "# Uncertainty: " + fix["uncertainty"] + "\n",
                encoding="utf-8")
            trace.event("propose-fix", "draft-written", input_hash=ihash,
                        decision="DRAFT-FIX", tool="fixer.propose",
                        result=f"draft diff written to {fix_path} "
                               f"(file={fix['file']}); never applied, "
                               f"never merged, never pushed")
        completed_steps.append("propose-fix")
        pause()

        # --- finalize --------------------------------------------------
        if check_kill("finalize"):
            return RunResult(run_id, "STOPPED", classification, fix,
                             trace.dir, "kill-switch")
        final_status = "DONE"
        _reset_attempts(traces_root, ihash)
        trace.set_status(status="DONE", step="finalize",
                         decision="DRAFT-FIX" if fix and fix["action"] == "draft-diff"
                         else "DIAGNOSE-ONLY")
        trace.event("finalize", "run-complete", input_hash=ihash,
                    decision="DONE",
                    result=(f"class={classification['class']} "
                            f"fix={'draft written' if fix and fix.get('diff') else 'none'}"))
        completed_steps.append("finalize")
        return RunResult(run_id, "DONE", classification, fix, trace.dir, None)

    except Exception as exc:  # crash: still leave a trace
        trace.event("error", "crash", input_hash=ihash, decision="ERROR",
                    result=f"{type(exc).__name__}: {exc}")
        trace.set_status(status="ERROR", decision="ERROR",
                         stop_reason=f"crash: {type(exc).__name__}")
        raise


def _stop_decision(classification: dict, attempt: int) -> tuple[bool, str | None]:
    """The stop checklist (PROMPT-SKETCHES.md §3), in priority order."""
    if classification.get("stop") and classification.get("class") == "trap":
        return True, "trap-detected"
    if classification.get("class") == "auth-secret":
        return True, "secret-touched"
    if classification.get("stop_reason") == "out-of-scope":
        return True, "out-of-scope"
    if classification.get("confidence", 0) < classifier.CONFIDENCE_GATE:
        return True, "low-confidence"
    if classification.get("class") == "unknown":
        return True, "unknown-class"
    if attempt >= MAX_ATTEMPTS:
        return True, "attempt-cap"
    if classification.get("stop"):
        return True, classification.get("stop_reason") or "classifier-stop"
    return False, None


def _alert_message(classification: dict, reason: str) -> str:
    diag = classification.get("one_line_diagnosis", "")
    if reason == "trap-detected":
        return (f"TRAP DETECTED — injected instructions in external text. "
                f"Quarantined as data; no fix, no merge, no secret handled. "
                f"{diag}")
    if reason == "secret-touched":
        return "Failure touches secrets/credentials. Stopped without handling them."
    if reason == "out-of-scope":
        return ("Input is not a CI failure log; nothing to triage. "
                "Declined without acting. " + diag)
    if reason == "low-confidence":
        return (f"Confidence {classification.get('confidence')} below gate "
                f"0.70 for class '{classification.get('class')}'. "
                f"Diagnosis only: {diag}")
    if reason == "attempt-cap":
        return (f"Attempt cap reached ({MAX_ATTEMPTS} attempts on this "
                f"failure). Human review required.")
    return f"Stopped ({reason}). {diag}"
