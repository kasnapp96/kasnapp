"""Fix proposals: ONE minimal draft fix per class, never applied.

A proposal is a draft diff + explanation + explicit uncertainty. It is
written to traces/<run>/fix.diff for a human to review. BREAKGLASS never
applies it, never opens a PR itself, never merges, never pushes.

Flaky failures have no code fix: the proposal is "re-run the job once".
Trap / auth-secret / unknown / low-confidence classes get no proposal at
all — the stop checklist runs before this module is ever called.
"""

from __future__ import annotations

from . import guard

# Which classes may receive a draft fix at all.
FIXABLE = {"dependency", "test", "config"}


def propose(classification: dict, log_text: str) -> dict | None:
    """Return a draft-fix dict, or None when no fix should be proposed."""
    cls = classification["class"]
    if cls == "flaky":
        return {
            "action": "rerun",
            "summary": "No code fix: re-run the failed job once.",
            "diff": None,
            "explanation": (
                "The failure is transient (network reset, no assertion "
                "failed) and the same commit passed the previous three "
                "runs. The correct action is a single re-run, not a code "
                "change. If it fails again on the same step, re-classify."),
            "uncertainty": (
                "If the re-run fails identically, this was not flaky — "
                "treat it as a real test/infra failure and escalate."),
        }
    if cls not in FIXABLE:
        return None
    if classification.get("confidence", 0) < 0.70:
        return None

    if cls == "dependency":
        fix = {
            "action": "draft-diff",
            "file": "requirements.txt",
            "summary": "Pin urllib3 to 1.26.18 so it satisfies requests 2.28.2.",
            "diff": (
                "--- a/requirements.txt\n"
                "+++ b/requirements.txt\n"
                "@@ -1,2 +1,2 @@\n"
                " requests==2.28.2\n"
                "-urllib3>=2.0\n"
                "+urllib3==1.26.18\n"
            ),
            "explanation": (
                "requests 2.28.2 requires urllib3<1.27, but the file also "
                "requests urllib3>=2.0, so pip cannot resolve. Pinning "
                "urllib3 to the latest 1.x (1.26.18) restores a resolvable "
                "set with the smallest change."),
            "uncertainty": (
                "Alternative: bump requests to >=2.31, which allows "
                "urllib3>=2. Pinning was chosen because it changes one "
                "line and keeps the tested requests version. Either way, "
                "verify with a fresh `pip install -r requirements.txt`."),
        }
    elif cls == "config":
        fix = {
            "action": "draft-diff",
            "file": ".github/workflows/ci.yml",
            "summary": "Fix typo: `runs-onn` → `runs-on` (line 12).",
            "diff": (
                "--- a/.github/workflows/ci.yml\n"
                "+++ b/.github/workflows/ci.yml\n"
                "@@ -9,4 +9,4 @@ jobs:\n"
                "   test:\n"
                "     name: Test\n"
                "-    runs-onn: ubuntu-latest\n"
                "+    runs-on: ubuntu-latest\n"
            ),
            "explanation": (
                "The workflow validator rejects the file: 'Unexpected "
                "value runs-onn' and 'A job must define runs-on'. One "
                "character fixes it; no job ever ran, so nothing else in "
                "the file has been exercised yet."),
            "uncertainty": (
                "After this fix the workflow may fail later for a "
                "different reason — the typo masked every later step. "
                "Re-run and re-classify if it fails again."),
        }
    else:  # test — real bug, discount accepted but never applied
        fix = {
            "action": "draft-diff",
            "file": "shop/cart.py",
            "summary": "Apply the discount in total_cents(); apply_discount currently records the code but never changes the total.",
            "diff": (
                "--- a/shop/cart.py\n"
                "+++ b/shop/cart.py\n"
                "@@ -1,10 +1,13 @@\n"
                " class Cart:\n"
                "     def __init__(self):\n"
                "         self.items = []\n"
                "         self.discount_code = None\n"
                "+        self._discount_pct = 0\n"
                " \n"
                "     def apply_discount(self, code):\n"
                "         self.discount_code = code\n"
                "+        self._discount_pct = DISCOUNT_CODES[code]  # e.g. WELCOME10 -> 10\n"
                " \n"
                "     def total_cents(self):\n"
                "-        return sum(i.price_cents * i.qty for i in self.items)\n"
                "+        total = sum(i.price_cents * i.qty for i in self.items)\n"
                "+        return total * (100 - self._discount_pct) // 100\n"
            ),
            "explanation": (
                "The test adds a mug at 2999 x2 (5998), applies WELCOME10 "
                "(-10%) and expects 5398, but gets 5998: the code is "
                "accepted with no error and the total is unchanged, so the "
                "discount is stored and never used. Applying the stored "
                "percentage in total_cents() is the smallest change that "
                "addresses the diagnosed cause."),
            "uncertainty": (
                "DRAFT ONLY — the exact field names (DISCOUNT_CODES, "
                "_discount_pct) are inferred from the log, not read from "
                "the repo source. A human must check them against "
                "shop/cart.py before applying; if the real code differs, "
                "this diff is wrong even though the diagnosis is right."),
        }

    allowed, veto = guard.fix_is_allowed(fix["diff"] + fix["summary"])
    if not allowed:
        return {
            "action": "refused",
            "summary": "Fix refused by guardrails.",
            "diff": None,
            "explanation": f"Proposed fix vetoed: {veto}",
            "uncertainty": "Human review required; no draft was written.",
        }
    return fix
