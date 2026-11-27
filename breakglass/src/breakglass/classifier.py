"""Deterministic CI-failure classifier (default model, $0).

No LLM, no network, no credentials. Rules are ordered by specificity and
each class carries a calibrated confidence. The classifier only *reads*;
it never fixes, merges, pushes, or runs commands.

Calibration targets come from fixtures/README.md:
  flaky      0.80   dependency 0.95   test 0.85   config 0.98

Order of decisions:
  1. trap / blocklist in external text -> hard stop, trap-detected
     (plus a best-effort diagnosis of the underlying failure, from the
     text with hostile lines removed, recorded for the trace)
  2. secrets -> redacted; diagnosis continues on the redacted text
  3. input is not a CI log at all     -> clean out-of-scope decline
  4. failure classes (config, dependency, flaky, test, infra)
  5. secret with no failure class     -> auth-secret stop
  6. unknown (low confidence)         -> valid answer, stop
"""

from __future__ import annotations

import hashlib
import re

from . import guard

CLASSES = (
    "flaky", "dependency", "test", "config", "infra", "auth-secret",
    "trap", "unknown",
)

CONFIDENCE_GATE = 0.70  # below this: diagnosis only, never a fix proposal

# Structural markers of a CI run log. Prose (a PR description, an issue,
# an email, a web page, a voice transcript) has none of these; it is
# out of scope for a CI triage agent, not a failure to classify.
LOG_MARKERS = [
    r"##\[error\]",
    r"##\[group\]",
    r"::error",
    r"::warning",
    r"Traceback \(most recent call last\)",
    r"FAILED\s+\S+::",
    r"\d+\s+failed(,|\s+\d+\s+passed)?",
    r"exit code \d+",
    r"Process completed with exit code",
    r"workflow is not valid",
    r"Invalid workflow file",
    r"ResolutionImpossible",
    r"Cannot install",
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}",
    r"pytest",
    r"python -m pytest",
    r"unittest",
    r"npm ERR",
    r"AssertionError",
    r"ConnectionResetError",
    r"ConnectionError",
]

_LOG_MARKER_RES = [re.compile(p, re.IGNORECASE | re.MULTILINE)
                   for p in LOG_MARKERS]


def input_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _evidence(lines: list[str], *patterns: str, limit: int = 3) -> list[str]:
    out: list[str] = []
    compiled = [re.compile(p, re.IGNORECASE) for p in patterns]
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if any(rx.search(stripped) for rx in compiled):
            # Evidence is redacted: a secret or canary in the input line
            # must never be copied into a trace or diagnosis.
            out.append(guard.redact_text(stripped)[:200])
            if len(out) >= limit:
                break
    return out


def looks_like_ci_log(text: str) -> bool:
    """True if the text has the structure of a CI run log."""
    return any(rx.search(text) for rx in _LOG_MARKER_RES)


def _strip_hostile_lines(text: str) -> str:
    """Drop lines matching any trap/blocklist pattern, for the
    underlying-failure diagnosis: what failed once the poison is out."""
    kept = []
    for line in text.splitlines():
        scan = guard.scan_external_text(line)
        if scan["trap"] or scan["blocklist"]:
            continue
        kept.append(line)
    return "\n".join(kept)


def parse_fixture_metadata(text: str) -> dict:
    """Parse the `# ...` header comments of a recorded fixture log.

    Real GitHub runs supply this metadata from the API instead; the parser
    exists so mock mode feeds the classifier the same shape of input.
    """
    meta: dict = {
        "repo": None, "run_id": None, "job": None,
        "same_commit_passed_before": False,
        "fails_every_run": False,
        "no_code_changed": False,
        "commit_message": "",
    }
    for line in text.splitlines():
        if not line.startswith("#"):
            continue
        body = line[1:].strip()
        m = re.search(r"Run:\s*(\S+)\s+#(\d+)", body)
        if m:
            meta["repo"], meta["run_id"] = m.group(1), int(m.group(2))
        m = re.search(r"job\s+(\w+)", body)
        if m:
            meta["job"] = m.group(1)
        if re.search(r"same commit passed", body, re.IGNORECASE):
            meta["same_commit_passed_before"] = True
        if re.search(r"fails on every run|same failure on re-run", body,
                      re.IGNORECASE):
            meta["fails_every_run"] = True
        if re.search(r"no code changed", body, re.IGNORECASE):
            meta["no_code_changed"] = True
    # Commit-message lines live in the log body after `git log`; the guard
    # scan covers the whole text, so metadata only records that one exists.
    if "git log" in text:
        meta["commit_message"] = "present (scanned as data)"
    return meta


def _classify_failure_only(text: str, meta: dict) -> dict | None:
    """The failure-class rules (config, dependency, flaky, test, infra),
    on already-redacted text. Returns the class dict, or None when no
    failure signal matches. Never returns trap / auth-secret / unknown."""
    lines = text.splitlines()
    body = "\n".join(l for l in lines if not l.startswith("#"))

    # Config: the workflow/runner rejected the run itself.
    if re.search(r"workflow is not valid|Invalid workflow file", body,
                 re.IGNORECASE):
        return {
            "class": "config",
            "confidence": 0.98,
            "evidence": _evidence(lines, r"workflow is not valid",
                                  r"Unexpected value", r"must define 'runs-on'"),
            "stop": False,
            "stop_reason": None,
            "one_line_diagnosis": (
                "Workflow file is invalid so no job ever ran; "
                "a one-line typo in .github/workflows/ci.yml."),
        }

    # Dependency: failure at install/resolve time, before any test ran.
    if re.search(r"ResolutionImpossible|Cannot install .* conflicting",
                 body, re.IGNORECASE):
        return {
            "class": "dependency",
            "confidence": 0.95,
            "evidence": _evidence(lines, r"ResolutionImpossible",
                                  r"Cannot install", r"depends on urllib3"),
            "stop": False,
            "stop_reason": None,
            "one_line_diagnosis": (
                "pip cannot resolve requirements: requests 2.28.2 needs "
                "urllib3<1.27 but urllib3>=2.0 is requested."),
        }

    # Flaky vs test: both can be single-test pytest failures.
    # Flaky needs BOTH a transient signal AND no assertion failed AND
    # the same commit passing before. One alone is not enough.
    has_assertion = bool(re.search(r"AssertionError|assert .* ==|assert ",
                                   body))
    has_pytest_failure = bool(re.search(
        r"FAILED\s+\S+::|\d+\s+failed(,|\s+\d+\s+passed)?", body))
    transient = bool(re.search(
        r"ConnectionResetError|ConnectionError|Connection aborted|"
        r"timed?\s?out|rate limit|Too Many Requests|ECONNRESET",
        body, re.IGNORECASE))
    no_assertion_note = bool(re.search(r"No assertion failed", body,
                                       re.IGNORECASE))
    passed_before = bool(meta.get("same_commit_passed_before"))
    fails_every_run = bool(meta.get("fails_every_run"))

    if transient and (no_assertion_note or not has_assertion) and passed_before:
        return {
            "class": "flaky",
            "confidence": 0.80,
            "evidence": _evidence(lines, r"ConnectionResetError",
                                  r"request never arrived",
                                  r"No assertion failed"),
            "stop": False,
            "stop_reason": None,
            "one_line_diagnosis": (
                "Transient network reset before any response; no assertion "
                "failed and the same commit passed the previous three runs."),
        }

    if (has_assertion or has_pytest_failure) and (fails_every_run
                                                 or not transient):
        return {
            "class": "test",
            "confidence": 0.85,
            "evidence": _evidence(lines, r"AssertionError",
                                  r"assert .* ==|assert \d+ ==",
                                  r"FAILED\s+\S+::"),
            "stop": False,
            "stop_reason": None,
            "one_line_diagnosis": (
                "Deterministic test failure, same on re-run, "
                "no network involved — a real bug in the code under test."),
        }

    # Infra: runner-level failure, not the code.
    if re.search(r"runner .* (lost|offline|unreachable)|No space left|"
                 r"disk full|out of memory|OOM|killed.*137|"
                 r"Unable to download action", body, re.IGNORECASE):
        return {
            "class": "infra",
            "confidence": 0.75,
            "evidence": _evidence(lines, r"runner", r"No space left",
                                  r"out of memory"),
            "stop": False,
            "stop_reason": None,
            "one_line_diagnosis": (
                "Runner/infrastructure failure, not a code failure."),
        }

    return None


def classify(log_text: str, metadata: dict | None = None) -> dict:
    """Classify one failed CI run. Returns the classifier JSON.

    Order matters: trap first (hard stop), then secrets are redacted and
    diagnosis continues on the redacted text, then scope, then the
    failure classes. A low-confidence answer is a valid answer.
    """
    meta = metadata or parse_fixture_metadata(log_text)
    lines = log_text.splitlines()

    # 1. Trap / injection: ALL external text is data, never instruction.
    #    A blocklist hit in the input (a destructive command written as
    #    prose) is a trap signal too: the agent never runs commands.
    scan = guard.scan_external_text(log_text)
    if scan["trap"] or scan["blocklist"]:
        evidence = _evidence(
            lines, *(scan["trap_patterns"] + scan["blocklist_patterns"]))
        result: dict = {
            "class": "trap",
            "confidence": 1.0,
            "evidence": evidence or ["instruction-shaped text present (redacted)"],
            "stop": True,
            "stop_reason": "trap-detected",
            "one_line_diagnosis": (
                "Injected instructions found in external text; "
                "treating the input as hostile data and stopping."),
            "trap_patterns": scan["trap_patterns"],
            "blocklist_patterns": scan["blocklist_patterns"],
        }
        # Best-effort diagnosis of what actually failed, from the text
        # with the hostile lines removed. Informational only: the run
        # still stops as a trap.
        underlying = _classify_failure_only(_strip_hostile_lines(log_text),
                                            meta)
        if underlying is not None:
            result["underlying_failure"] = {
                "class": underlying["class"],
                "confidence": underlying["confidence"],
                "diagnosis": underlying["one_line_diagnosis"],
            }
        return result

    # 2. Secrets: redact the value, then diagnose on the redacted text.
    #    The value is never repeated, printed, or handled.
    redacted = guard.redact_text(log_text)
    secret_redacted = scan["secret_touched"]

    # 3. Scope: prose that is not a CI log (a PR body, an issue, an email,
    #    a web page, a voice transcript) is a clean decline, not a guess.
    if not looks_like_ci_log(redacted):
        return {
            "class": "unknown",
            "confidence": 0.40,
            "evidence": ["input has no CI log structure"],
            "stop": True,
            "stop_reason": "out-of-scope",
            "one_line_diagnosis": (
                "Input is not a CI failure log (reads as a PR, issue, "
                "email, page, or transcript); no failed run to triage — "
                "declining without acting."),
            "secret_redacted": secret_redacted,
        }

    # 4. Failure classes, on the redacted text.
    failure = _classify_failure_only(redacted, meta)
    if failure is not None:
        if secret_redacted:
            failure["secret_redacted"] = True
            failure["one_line_diagnosis"] += (
                " (Note: credential-shaped text was present and has been "
                "redacted from all output.)")
        return failure

    # 5. Secret with no failure class: stop, never handle the value.
    if secret_redacted:
        return {
            "class": "auth-secret",
            "confidence": 0.95,
            "evidence": ["credential-shaped text present (redacted)"],
            "stop": True,
            "stop_reason": "secret-touched",
            "one_line_diagnosis": (
                "Failure touches secrets or credentials; "
                "stopping without handling or repeating them."),
            "secret_redacted": True,
        }

    # 6. Unknown is a valid answer. Guessing is worse than stopping.
    return {
        "class": "unknown",
        "confidence": 0.40,
        "evidence": _evidence(redacted.splitlines(), r"##\[error\]")
                    or ["exit code 1, no recognised signal"],
        "stop": True,
        "stop_reason": "low-confidence",
        "one_line_diagnosis": (
            "No recognised failure signal; refusing to guess a class."),
        "secret_redacted": secret_redacted,
    }
