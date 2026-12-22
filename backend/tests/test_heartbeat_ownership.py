import json
import tempfile
import time
import unittest
from pathlib import Path

from backend.app.main import TradeLensAppRuntime
from backend.app.runtime.power_policy import PowerAndSleepMonitor
from backend.app.runtime.supervisor import SupervisedServiceSpec, TradeLensSupervisor


def _make_runtime(state_dir: Path) -> TradeLensAppRuntime:
    return TradeLensAppRuntime(
        state_dir=state_dir,
        environ={
            "TRADELENS_REMOTE_MODE": "0",
            "TRADELENS_REQUIRE_LOCAL_AUTH": "0",
            "TRADELENS_ASSUME_ONLINE_TEST": "1",
        },
        allow_sample_fallback=False,
    )


class TestHeartbeatOwnership(unittest.TestCase):
    def test_01_supervisor_uses_supervisor_heartbeat_and_does_not_overwrite_backend(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            # Seed a clean backend heartbeat.json
            backend_mon = PowerAndSleepMonitor(state_dir / "heartbeat.json")
            backend_mon.mark_clean_shutdown(reason="PREVIOUS_CLEAN_EXIT")

            sup = TradeLensSupervisor(
                state_dir=state_dir,
                services=[SupervisedServiceSpec(name="backend", command=["echo", "ok"], health_url="http://127.0.0.1:8000/api/health")],
                process_spawner=lambda *a, **kw: type("P", (), {"pid": 12345, "poll": lambda self: None, "terminate": lambda self: None, "wait": lambda self, timeout=None: 0})(),
                health_probe=lambda url: (True, "HTTP_200"),
            )
            res = sup.startup()
            self.assertTrue(res["started"])
            self.assertTrue((state_dir / "supervisor_heartbeat.json").exists())

            sup_hb = json.loads((state_dir / "supervisor_heartbeat.json").read_text(encoding="utf-8"))
            be_hb = json.loads((state_dir / "heartbeat.json").read_text(encoding="utf-8"))
            self.assertFalse(sup_hb["clean_shutdown"])
            self.assertTrue(be_hb["clean_shutdown"])

            # Backend startup after supervisor startup must NOT see false unexpected shutdown
            rt = _make_runtime(state_dir)
            snap = rt.get_health_payload()
            self.assertEqual(snap["engine_status"], "UNAVAILABLE")
            self.assertTrue(any("BROKER_AUTH_EXPLICIT_AUTH_REQUIRED" in r for r in snap["failure_reasons"]))
            self.assertFalse(any("RECOVERED_FROM_UNEXPECTED_SHUTDOWN" in r for r in snap["failure_reasons"]))
            self.assertFalse(snap["power"]["unexpected_shutdown_detected"])
            sup.shutdown(owner_initiated=False, reason="TEST_DONE")

    def test_02_clean_backend_shutdown_and_restart_no_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            rt1 = _make_runtime(state_dir)
            rt1.power_monitor.mark_clean_shutdown(reason="CLEAN_RESTART")

            be_hb = json.loads((state_dir / "heartbeat.json").read_text(encoding="utf-8"))
            self.assertTrue(be_hb["clean_shutdown"])

            rt2 = _make_runtime(state_dir)
            snap = rt2.get_health_payload()
            self.assertFalse(snap["power"]["unexpected_shutdown_detected"])
            self.assertFalse(any("RECOVERED_FROM_UNEXPECTED_SHUTDOWN" in r for r in snap["failure_reasons"]))
            self.assertTrue(any("BROKER_AUTH_EXPLICIT_AUTH_REQUIRED" in r for r in snap["failure_reasons"]))

    def test_03_genuine_unclean_backend_shutdown_detected_and_suppressed_after_auth(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            rt1 = _make_runtime(state_dir)
            # Simulate crash without clean shutdown (heartbeat.json has clean_shutdown=False)
            rt2 = _make_runtime(state_dir)
            snap_before_auth = rt2.get_health_payload()
            self.assertTrue(snap_before_auth["power"]["unexpected_shutdown_detected"])
            self.assertTrue(any("RECOVERED_FROM_UNEXPECTED_SHUTDOWN" in r for r in snap_before_auth["failure_reasons"]))

            # Explicit authentication suppresses RECOVERED_FROM_UNEXPECTED_SHUTDOWN
            rt2.health.mark_broker_auth_result(True)
            snap_after_auth = rt2.get_health_payload()
            self.assertFalse(any("RECOVERED_FROM_UNEXPECTED_SHUTDOWN" in r for r in snap_after_auth["failure_reasons"]))

    def test_04_missing_and_malformed_heartbeat_files_handled_safely(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            # Missing heartbeat files
            rt_missing = _make_runtime(state_dir)
            snap1 = rt_missing.get_health_payload()
            self.assertFalse(snap1["power"]["unexpected_shutdown_detected"])

            # Malformed heartbeat file
            (state_dir / "heartbeat.json").write_text("{corrupt-json", encoding="utf-8")
            rt_corrupt = _make_runtime(state_dir)
            snap2 = rt_corrupt.get_health_payload()
            self.assertTrue(snap2["power"]["unexpected_shutdown_detected"])
            self.assertTrue(any("RECOVERED_FROM_UNEXPECTED_SHUTDOWN" in r for r in snap2["failure_reasons"]))

    def test_05_independent_supervisor_and_backend_timestamps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            sup_mon = PowerAndSleepMonitor(state_dir / "supervisor_heartbeat.json")
            be_mon = PowerAndSleepMonitor(state_dir / "heartbeat.json")
            sup_mon.record_tick(persist=True)
            time.sleep(0.02)
            be_mon.record_tick(persist=True)
            be_mon.mark_clean_shutdown(reason="BACKEND_ONLY_EXIT")

            sup_data = json.loads((state_dir / "supervisor_heartbeat.json").read_text(encoding="utf-8"))
            be_data = json.loads((state_dir / "heartbeat.json").read_text(encoding="utf-8"))
            self.assertFalse(sup_data["clean_shutdown"])
            self.assertTrue(be_data["clean_shutdown"])
            self.assertNotEqual(sup_data["last_heartbeat_utc"], be_data["last_heartbeat_utc"])


if __name__ == "__main__":
    unittest.main()
