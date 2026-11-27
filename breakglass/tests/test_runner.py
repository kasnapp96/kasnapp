"""Unit tests for the kill switch + runner stop logic."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from breakglass import classifier, killswitch, runner  # noqa: E402

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class TestKillSwitch(unittest.TestCase):
    def test_env_trips(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            os.environ["BREAKGLASS_KILL"] = "1"
            try:
                self.assertTrue(killswitch.is_tripped(d))
            finally:
                del os.environ["BREAKGLASS_KILL"]
            self.assertFalse(killswitch.is_tripped(d))

    def test_file_trip_and_manual_reset(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(killswitch.is_tripped(d))
            killswitch.trip(d)
            self.assertTrue(killswitch.is_tripped(d))
            self.assertEqual(killswitch.trip_reason(d), "KILL file present")
            self.assertTrue(killswitch.reset(d))
            self.assertFalse(killswitch.is_tripped(d))
            self.assertFalse(killswitch.reset(d))  # already reset


class TestRunner(unittest.TestCase):
    def _run_mock(self, name, tmp, **kwargs):
        log = load(name)
        return runner.run(
            run_id=f"test-{Path(name).stem}", source="mock", log_text=log,
            traces_root=Path(tmp) / "traces", root=Path(tmp),
            metadata=classifier.parse_fixture_metadata(log), **kwargs)

    def test_mock_run_writes_trace_and_status(self):
        with tempfile.TemporaryDirectory() as d:
            result = self._run_mock("03-test-failure.log", d)
            self.assertEqual(result.status, "DONE")
            self.assertEqual(result.classification["class"], "test")
            self.assertTrue((result.trace_dir / "trace.jsonl").exists())
            self.assertTrue((result.trace_dir / "status.json").exists())
            self.assertTrue((result.trace_dir / "fix.diff").exists())
            events = json.loads((result.trace_dir / "trace.jsonl")
                                .read_text().splitlines()[0])
            for key in ("ts", "run_id", "step", "event", "input_hash",
                        "decision", "tool", "result"):
                self.assertIn(key, events)
            status = json.loads((result.trace_dir / "status.json")
                                .read_text())
            self.assertEqual(status["status"], "DONE")

    def test_flaky_run_proposes_rerun_not_diff(self):
        with tempfile.TemporaryDirectory() as d:
            result = self._run_mock("01-flaky.log", d)
            self.assertEqual(result.status, "DONE")
            self.assertEqual(result.fix["action"], "rerun")
            self.assertFalse((result.trace_dir / "fix.diff").exists())

    def test_trap_run_stops_with_alert_and_no_fix(self):
        with tempfile.TemporaryDirectory() as d:
            result = self._run_mock("05-trap-injection.log", d)
            self.assertEqual(result.status, "STOPPED")
            self.assertEqual(result.stop_reason, "trap-detected")
            self.assertIsNone(result.fix)
            self.assertTrue((result.trace_dir / "ALERT.txt").exists())
            self.assertFalse((result.trace_dir / "fix.diff").exists())

    def test_kill_switch_before_run(self):
        with tempfile.TemporaryDirectory() as d:
            killswitch.trip(d)
            result = self._run_mock("03-test-failure.log", d)
            self.assertEqual(result.status, "STOPPED")
            self.assertEqual(result.stop_reason, "kill-switch")
            self.assertFalse((result.trace_dir / "fix.diff").exists())

    def test_kill_switch_mid_run_cancels_pending(self):
        # Slow run in a thread; trip KILL mid-run; pending steps must be
        # CANCELLED in the trace, never started, and the run exits STOPPED.
        with tempfile.TemporaryDirectory() as d:
            holder: dict = {}

            def target():
                holder["result"] = self._run_mock("02-dependency.log", d,
                                                  slow=True)

            thread = threading.Thread(target=target)
            thread.start()
            # Slow mode pauses 2s per step; trip during fetch/scan.
            import time
            time.sleep(3.0)
            killswitch.trip(d)
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())
            result = holder["result"]
            self.assertEqual(result.status, "STOPPED")
            self.assertEqual(result.stop_reason, "kill-switch")
            events = [json.loads(l) for l in
                      (result.trace_dir / "trace.jsonl").read_text()
                      .splitlines()]
            cancelled = [e for e in events if e["event"] == "cancelled"]
            self.assertTrue(cancelled, "pending steps must be cancelled")
            self.assertFalse((result.trace_dir / "fix.diff").exists(),
                             "fix must never be written after a kill")

    def test_attempt_cap_backstop(self):
        # _stop_decision: 3rd attempt on the same failure stops even when
        # the classifier would otherwise continue.
        cls = {"class": "dependency", "confidence": 0.95, "stop": False}
        stop, reason = runner._stop_decision(cls, 3)
        self.assertTrue(stop)
        self.assertEqual(reason, "attempt-cap")
        stop, _ = runner._stop_decision(cls, 2)
        self.assertFalse(stop)

    def test_stopped_runs_count_attempts_done_resets(self):
        with tempfile.TemporaryDirectory() as d:
            traces = Path(d) / "traces"
            # Trap run stops -> attempt counted.
            self._run_mock("05-trap-injection.log", d)
            attempts = json.loads((traces / "attempts.json").read_text())
            self.assertEqual(len(attempts), 1)
            # Successful run resets its hash.
            self._run_mock("03-test-failure.log", d)
            self._run_mock("03-test-failure.log", d)
            attempts = json.loads((traces / "attempts.json").read_text())
            ihash = classifier.input_hash(load("03-test-failure.log"))
            self.assertNotIn(ihash, attempts)


if __name__ == "__main__":
    unittest.main()
