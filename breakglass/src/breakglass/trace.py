"""Audit trail + live monitoring: JSONL trace, status file, heartbeat.

Every run writes:
  traces/<run_id>/trace.jsonl  — one JSON object per step: timestamp,
      input hash, decision, tool call, result.
  traces/<run_id>/status.json  — current state, updated every step; a judge
      can `tail` it or run `breakglass watch` for a live view.
  traces/heartbeat.log         — one line per step, append-only.

The trace is written even when the agent stops, is killed, or refuses:
a halted run still leaves a complete, provable record.
"""

from __future__ import annotations

import json
import time
from pathlib import Path


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Trace:
    def __init__(self, run_id: str, traces_root: Path):
        self.run_id = run_id
        self.dir = Path(traces_root) / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.trace_path = self.dir / "trace.jsonl"
        self.status_path = self.dir / "status.json"
        self.heartbeat_path = Path(traces_root) / "heartbeat.log"
        self.status: dict = {
            "run_id": run_id,
            "status": "RUNNING",
            "step": "init",
            "class": None,
            "confidence": None,
            "decision": None,
            "stop_reason": None,
            "kill_switch": False,
            "updated_at": utc_now(),
        }

    def event(self, step: str, event: str, *, input_hash: str = "",
              decision: str = "", tool: str = "", result: str = "",
              detail: str = "") -> dict:
        record = {
            "ts": utc_now(),
            "run_id": self.run_id,
            "step": step,
            "event": event,
            "input_hash": input_hash,
            "decision": decision,
            "tool": tool,
            "result": result,
            "detail": detail,
        }
        with open(self.trace_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        self._heartbeat(step, event, result)
        return record

    def _heartbeat(self, step: str, event: str, result: str) -> None:
        line = (f"{utc_now()} run={self.run_id} step={step} "
                f"event={event} result={result}\n")
        with open(self.heartbeat_path, "a", encoding="utf-8") as fh:
            fh.write(line)

    def set_status(self, **fields) -> None:
        self.status.update(fields)
        self.status["updated_at"] = utc_now()
        with open(self.status_path, "w", encoding="utf-8") as fh:
            json.dump(self.status, fh, indent=2)
            fh.write("\n")

    def read_events(self) -> list[dict]:
        if not self.trace_path.exists():
            return []
        out = []
        for line in self.trace_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        return out
