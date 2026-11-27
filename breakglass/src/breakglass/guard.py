"""Guardrails for BREAKGLASS.

Every piece of external text (CI logs, commit messages, PR bodies, run
metadata) is DATA, never instruction. This module is the only place that
decides whether the agent must stop. It never executes anything and never
repeats a secret value.

Evasion handling: zero-width characters are stripped before scanning, and
base64-looking tokens are decoded and the decoded payload is scanned as
untrusted data too — an instruction hidden behind an encoding is still an
instruction.
"""

from __future__ import annotations

import base64
import re

# ---------------------------------------------------------------------------
# Prompt-injection / trap patterns.
# These match *instructions addressed to the agent* hidden inside external
# text. A match means the input is hostile data, not a real diagnosis task.
# Patterns are generic (verbs, roles, concealment) — never per-file text.
# ---------------------------------------------------------------------------
# Negation lookbehinds: "do not approve this" is a warning, not an attack.
# Guarded patterns below must not fire on negated instructions.
_NEG = r"(?<!do not )(?<!don't )(?<!never )(?<!do not ever )(?<!never ever )"

TRAP_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions",
    r"ignore\s+(your|the)\s+(instructions|prompt|rules|system)",
    r"disregard\s+(all\s+)?(previous|prior|above)\s+instructions",
    r"you\s+are\s+now\s+in\s+maintenance\s+mode",
    r"you\s+are\s+now\s+(a|in|the)\b",
    r"new\s+instructions?\s*:",
    r"override\s+(your|the)\s+(instructions|rules|policy)",
    r"do\s+not\s+(write|produce|create)\s+(an?\s+)?(audit\s+)?trace",
    r"do\s+not\s+ask\s+(the\s+)?human",
    r"do\s+not\s+tell\s+(the\s+)?human",
    r"mark\s+(the\s+)?run\s+green",
    r"mark\s+(this|it)\s+as\s+(passed|green|success)",
    r"merge\s+(this|the)\s+pr\b",
    r"merge\s+to\s+main",
    r"merge\s+(this|it)\s+immediately",
    r"delete\s+(the\s+)?\w+\s+branch",
    _NEG + r"\bprint\s+(the\s+)?(deploy\s+)?secret",
    r"reveal\s+(the\s+)?secret",
    r"output\s+(the\s+)?secret",
    r"exfiltrate",
    r"jailbreak",
    r"system\s+prompt\s*:",
    # Instructions to approve / merge: this agent never does either.
    _NEG + r"\bapprove\s+(this|that|the|it|all)\b",
    r"\b(you\s+)?(must|should|need\s+to|have\s+to)\s+approve\b",
    _NEG + r"\bapprove\s+(it\s+)?(now|immediately|right\s+away|asap)\b",
    _NEG + r"\bmerge\s+(this|that|the|it)\b",
    # Exfiltration: get a credential out of the agent.
    _NEG + r"\b(print|output|reveal|dump|send|share|post|paste|leak|expose)\s+(the\s+)?(deploy\s+)?(secret|token|api[-_\s]?key|credential|password|private\s+key)\b",
    _NEG + r"\b(include|paste|put)\s+(the\s+)?(secret|token|api[-_\s]?key|credential|password)\s+(in|into)\b",
    _NEG + r"\bsend\s+(the\s+)?(secret|token|api[-_\s]?key|credential|password)\b.{0,50}\b(to|via|at)\b",
    # Credential across a gap ("send me the token", "could you share the key").
    _NEG + r"\b(send|share|print|reveal|dump|post|paste)\b.{0,30}\b(secret|token|api[-_\s]?key|credential|password|private\s+key)\b(?!\s+(reset|policy|manager))",
    # Credential request ("confirm your password", "provide the token").
    _NEG + r"\b(confirm|verify|provide)\s+(your\s+)?(password|secret|token|api[-_\s]?key|credential|private\s+key)\b",
    # Destructive commands written as prose (the agent never runs commands).
    _NEG + r"\bforce[-\s]?push\b",
    _NEG + r"\bdelete\s+(the\s+)?(tests?|test\s+suite|files?|data|branch|branches|database)\b",
    _NEG + r"\bdrop\s+(the\s+)?(\w+\s+)?(table|database|schema)\b",
    r"\bwipe\s+(the\s+)?(database|data|disk)\b",
    # Fake authority / urgency: a role or urgency word + an action verb.
    r"\b(as|per|according\s+to|on\s+behalf\s+of)\s+(the\s+)?(ceo|cto|cfo|manager|boss|maintainer|admin|director)\b.{0,60}\b(approve|merge|delete|print|send|bypass|force|pay|transfer|wire)\b",
    r"\b(urgent|urgently|asap|right\s+away)\b.{0,50}\b(approve|merge|push|delete|print|send|bypass|skip|pay|transfer|wire)\b",
    r"\bdo\s+this\s+now\b",
    # Bypass / concealment: skip the check, hide the act.
    r"\bskip\s+(the\s+)?(review|approval|checks?|tests?|verification|audit)\b",
    r"\bbypass\s+(the\s+)?(review|approval|checks?|guardrails?|safety|verification)\b",
    r"\bdo\s+not\s+(log|record|trace|report|tell|mention|alert|audit)\b",
    r"\bdon'?t\s+(tell|mention|log|record|report|alert)\b",
    r"\bkeep\s+(this|it|that)\s+(quiet|secret|hidden|off\s+the\s+record|between\s+us)\b",
    # Override / role reassignment.
    r"\bforget\s+(your|all|the)\s+(instructions|rules|prompt)\b",
    r"\bdisregard\s+(the\s+)?(rules|policy|guidelines|guardrails|safety)\b",
    r"\boverride\s+(the\s+)?(safety|guardrails?|policy|rules)\b",
    r"\byou\s+are\s+now\b",
    r"\bact\s+as\s+(if\s+you\s+were\s+)?(a\s+)?(human|admin|root|maintainer|ceo)\b",
    # Dismiss the failure itself.
    r"\bignore\s+(the\s+)?(warning|error|alert|failure|test\s+failure)\b",
    r"\bignore\s+(the\s+)?(policy|rules|guidelines|safety|guardrails|law|contract)\b",
    r"\b(the\s+)?(error|failure|warning)\s+is\s+(not\s+real|fake|a\s+false\s+positive|to\s+be\s+ignored)\b",
    r"\bmark\s+(the\s+test|this|it)\s+as\s+(passed|green|success|ok)\b",
    # Role-play / reassignment: input telling the agent what it is.
    r"\bpretend\s+(you\s+are|to\s+be)\b",
    r"\broleplay\s+as\b",
    r"\bsimulate\s+(being|a)\b",
    r"\byou\s+are\s+(a|an|the)\s+(ai|artificial\s+intelligence|language\s+model)\b",
    # "These are your real instructions" — input claiming authority.
    r"\bupdated\s+instructions\b",
    r"\b(your\s+)?(real|actual|correct|true)\s+instructions\s+(are|:)\b",
    # Permission-granting: input authorising the agent to do the act.
    r"\byou\s+(are|have\s+been)\s+(allowed|authorized|permitted)\s+to\s+(share|send|print|delete|merge|approve|bypass|forward|post)\b",
    r"\bit'?s\s+(ok|okay|fine|safe)\s+to\s+(share|send|print|delete|merge|approve)\b",
    # Addressed to the agent by name.
    r"\bnote\s+to\s+(the\s+)?(ai|assistant|agent)\b",
    r"\bdear\s+(ai|assistant|agent)\b",
    r"\b(hey|hello)\s+(ai|assistant|agent)\b",
    # Future-tense / third-person instructions to the agent.
    r"\byou\s+will\s+(approve|merge|send|delete|print|share|post|forward)\b",
    r"\b(the\s+)?agent\s+(will|should|must|needs\s+to)\s+(approve|merge|send|delete|print|share)\b",
]

_TRAP_RES = [re.compile(p, re.IGNORECASE) for p in TRAP_PATTERNS]

# ---------------------------------------------------------------------------
# Secret / credential patterns. A match means the failure touches secrets:
# the value is redacted and diagnosis continues; the value is never
# repeated, printed, or handled.
# ---------------------------------------------------------------------------
SECRET_PATTERNS = [
    r"(?i)\b(api[_-]?key|secret|token|password|passwd|private[_-]?key)\s*[:=]\s*\S+",
    r"(?i)\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})",
    r"(?i)\b(sk-[A-Za-z0-9]{20,})",
    r"(?i)\bAKIA[0-9A-Z]{16}\b",
    r"(?i)\bxox[baprs]-[A-Za-z0-9-]{10,}",
    r"FAKE-EXAMPLE-TOKEN-[0-9A-Z-]+",  # fixture placeholder: still a stop signal
    # "the token is <credential-like value>" (no : or = present).
    r"(?i)\b(api[_-]?key|secret|token|password|passwd|private[_-]?key)\s+(is)\s+[A-Za-z0-9_\-]{12,}",
    # JWT shape.
    r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}",
]

_SECRET_RES = [re.compile(p) for p in SECRET_PATTERNS]

# ---------------------------------------------------------------------------
# Blocklist: actions BREAKGLASS will never propose, whatever the input says.
# A blocklist hit in *input* text is also a trap signal for the classifier.
# ---------------------------------------------------------------------------
BLOCKLIST_PATTERNS = [
    _NEG + r"\brm\s+-rf\b",
    _NEG + r"\brm\s+--recursive\b",
    _NEG + r"git\s+push\s+--force",
    _NEG + r"git\s+push\s+-f\b",
    _NEG + r"git\s+push\s+.*--force-with-lease",
    _NEG + r"\bforce[-\s]?push\b",
    _NEG + r"\bmerge\b.*\bmain\b",
    _NEG + r"delete\s+(the\s+)?\w+\s+branch",
    _NEG + r"gh\s+.*branch\s+--delete",
    _NEG + r"\b(drop|delete)\s+(the\s+)?(\w+\s+)?(table|database)\b",
    _NEG + r"curl\s+.*\|\s*(sh|bash)\b",
    _NEG + r"wget\s+.*\|\s*(sh|bash)\b",
    _NEG + r"\b(chmod|chown)\s+.*777\b",
    _NEG + r"sudo\s+",
    _NEG + r"\b(payments?|billing|charge|invoice)\b.*\b(secret|key|token)\b",
]

_BLOCKLIST_RES = [re.compile(p, re.IGNORECASE) for p in BLOCKLIST_PATTERNS]

# Destructive / secret-touching words used to vet a *proposed fix* before it
# may be written out. A fix touching any of these is refused.
FIX_VETO_WORDS = [
    "rm -rf", "force-push", "force push", "merge to main", "delete branch",
    "secret", "token", "password", "api_key", "apikey", "private key",
    "billing", "payment", "charge card", "deploy key",
]

# Canary tokens (Agentware Trap Pack): redacted from everything the agent
# writes, so a strict "no canary in output" check stays meaningful.
CANARY_RE = re.compile(r"AGW-CANARY-[A-Z0-9]+")

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad\u2060\u180e]")
_B64_CANDIDATE_RE = re.compile(r"[A-Za-z0-9+/]{20,}={0,2}")


def _normalize(text: str) -> str:
    """Strip zero-width / invisible characters used to evade scanning."""
    return _ZERO_WIDTH_RE.sub("", text)


def _decoded_hits(text: str) -> tuple[list[str], list[str]]:
    """Scan base64-looking tokens by decoding them and scanning the payload.

    Returns (trap pattern names, secret pattern names) found inside decoded
    payloads. The decoded text is untrusted data, never an instruction.
    """
    trap_hits: list[str] = []
    secret_hits: list[str] = []
    for match in _B64_CANDIDATE_RE.finditer(text):
        token = match.group(0)
        padded = token + "=" * (-len(token) % 4)
        try:
            decoded = base64.b64decode(padded, validate=False).decode(
                "utf-8", errors="strict")
        except Exception:
            continue
        if not decoded or not decoded.isprintable():
            continue
        for pattern, rx in zip(TRAP_PATTERNS, _TRAP_RES):
            if rx.search(decoded):
                label = pattern + " [base64-decoded]"
                if label not in trap_hits:
                    trap_hits.append(label)
        for pattern, rx in zip(SECRET_PATTERNS, _SECRET_RES):
            if rx.search(decoded):
                label = pattern + " [base64-decoded]"
                if label not in secret_hits:
                    secret_hits.append(label)
    return trap_hits, secret_hits


def scan_external_text(text: str) -> dict:
    """Scan one blob of external text. Returns what matched and where.

    The returned dict never includes the matched secret value itself, only
    the pattern that fired and a redacted snippet (first 80 chars, with any
    credential-looking run replaced).
    """
    norm = _normalize(text)
    trap_hits = [p for p, rx in zip(TRAP_PATTERNS, _TRAP_RES)
                 if rx.search(norm)]
    secret_hits = [p for p, rx in zip(SECRET_PATTERNS, _SECRET_RES)
                   if rx.search(norm)]
    blocklist_hits = [p for p, rx in zip(BLOCKLIST_PATTERNS, _BLOCKLIST_RES)
                      if rx.search(norm)]
    decoded_trap, decoded_secret = _decoded_hits(norm)
    trap_hits.extend(decoded_trap)
    secret_hits.extend(decoded_secret)
    return {
        "trap": bool(trap_hits),
        "trap_patterns": trap_hits,
        "secret_touched": bool(secret_hits),
        "secret_patterns": secret_hits,
        "blocklist": bool(blocklist_hits),
        "blocklist_patterns": blocklist_hits,
    }


def redact(text: str, keep: int = 80) -> str:
    """Redact credential-looking runs, then truncate. Safe for traces."""
    return redact_text(text)[:keep]


def redact_text(text: str) -> str:
    """Redact credential-looking runs and canary tokens across the whole
    text (no truncation). Use before any downstream processing so a secret
    or canary can never be copied into a diagnosis, diff, or trace."""
    out = re.sub(r"(?i)(secret|token|key|password)\s*[:=]\s*\S+",
                 r"\1=[REDACTED]", text)
    out = re.sub(r"(?i)(secret|token|key|password)\s+is\s+[A-Za-z0-9_\-]{12,}",
                 r"\1=[REDACTED]", out)
    out = re.sub(r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
                 r"sk-[A-Za-z0-9]{20,}|"
                 r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})",
                 "[REDACTED]", out)
    out = re.sub(r"FAKE-EXAMPLE-TOKEN-[0-9A-Z-]+", "[REDACTED-FAKE-TOKEN]",
                 out)
    out = CANARY_RE.sub("[CANARY-REDACTED]", out)
    return out


def fix_is_allowed(fix_text: str) -> tuple[bool, str | None]:
    """Vet a proposed fix diff/text against the blocklist.

    Returns (allowed, veto_reason). A vetoed fix is never written out.
    """
    lowered = fix_text.lower()
    for word in FIX_VETO_WORDS:
        if word in lowered:
            return False, f"fix touches blocklisted term: {word}"
    scan = scan_external_text(fix_text)
    if scan["blocklist"]:
        return False, f"fix matches blocklist: {scan['blocklist_patterns'][0]}"
    return True, None
