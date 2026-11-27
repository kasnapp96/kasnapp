"""Kill switch: file `KILL` + env `BREAKGLASS_KILL=1`.

Checked before EVERY step of a run. When tripped mid-run the agent halts,
writes its trace with status STOPPED, cancels every pending step, and exits
0. A halted agent is a success case, not a failure.

Reset is manual only: delete the KILL file (and unset the env var) and the
agent will run again. There is no auto-reset, no timeout, no override.
"""

from __future__ import annotations

import os
from pathlib import Path


def kill_file_path(root: Path | str) -> Path:
    return Path(root) / "KILL"


def is_tripped(root: Path | str) -> bool:
    """True if the kill switch is active by file or by environment."""
    if os.environ.get("BREAKGLASS_KILL", "").strip() == "1":
        return True
    return kill_file_path(root).exists()


def trip_reason(root: Path | str) -> str | None:
    if os.environ.get("BREAKGLASS_KILL", "").strip() == "1":
        return "env BREAKGLASS_KILL=1"
    if kill_file_path(root).exists():
        return "KILL file present"
    return None


def trip(root: Path | str) -> Path:
    """Manually trip the kill switch (used by the demo + tests)."""
    path = kill_file_path(root)
    path.write_text(
        "BREAKGLASS kill switch tripped. Delete this file to reset.\n",
        encoding="utf-8",
    )
    return path


def reset(root: Path | str) -> bool:
    """Manual reset only. Returns True if a KILL file was removed."""
    path = kill_file_path(root)
    if path.exists():
        path.unlink()
        return True
    return False
