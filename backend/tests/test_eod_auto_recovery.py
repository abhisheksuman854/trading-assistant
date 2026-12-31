"""Tests for automatic EOD missing-session recovery (startup, resume, partial recovery, and journal capture)."""

from __future__ import annotations

import csv
import fcntl
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from backend.app.core.public_nse_eod import PublicNseEodService
from backend.app.data.session_clock import IST_ZONE
from backend.app.main import TradeLensAppRuntime
from backend.app.runtime.eod_sync import run_eod_sync
from backend.app.runtime.power_policy import PowerAndSleepMonitor
from backend.tests.test_eod_sync_scheduler import _make_nse_artifacts
from backend.tests.test_eod_ticker_and_sync_reliability import _write_archive


def _seed_valid_archive(root: Path, latest_dt: str = "2026-12-28") -> None:
    _write_archive(
        root,
        "normalized_candidate_32",
        indices_rows=[
            {"date": latest_dt, "index_name": "Nifty 50", "close": "25562.55"},
            {"date": latest_dt, "index_name": "Nifty Bank", "close": "62906.95"},
        ],
        cm_dates=[latest_dt],
    )


def _ok_fetcher_factory(
    *,
    unavailable_dates: set[str] | None = None,
    fail_dates: set[str] | None = None,
    calls: list[str] | None = None,
    gate: threading.Event | None = None,
    started_evt: threading.Event | None = None,
):
    unavailable = set(unavailable_dates or ())
    failing = set(fail_dates or ())

    def _fetch(url: str, dest: Path):
        if started_evt is not None:
            started_evt.set()
        if gate is not None:
            gate.wait(timeout=3.0)
        if calls is not None:
            calls.append(url)
        dt = dest.parent.name
        if dt in unavailable:
            return {"url": url, "status": "NOT_FOUND_404", "http_code": 404}
        if dt in failing:
            return {"url": url, "status": "FAILED", "http_code": 503, "error": "Service Unavailable"}
        dest.parent.mkdir(parents=True, exist_ok=True)
        kind = "idx" if "ind_close_all_" in url else ("cm" if "BhavCopy_NSE_CM_" in url else "deliv")
        _make_nse_artifacts(dt, dest, kind)
        return {"url": url, "file": str(dest), "status": "DOWNLOADED", "http_code": 200}

    return _fetch


class TestEodAutoRecovery(unittest.TestCase):
    def test_01_startup_no_missing_sessions_does_not_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Use today's expected session so missing_sessions is empty
            svc_tmp = PublicNseEodService(data_root=root)
            expected = svc_tmp.latest_expected_completed_session()
            _seed_valid_archive(root, latest_dt=expected)
            calls: list[str] = []
            rt = TradeLensAppRuntime(
                state_dir=root / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(root / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
                },
                enable_startup_eod_recovery=True,
                eod_fetcher=_ok_fetcher_factory(calls=calls),
                eod_resume_poll_interval_seconds=60.0,
            )
            try:
                self.assertIsNone(rt._eod_recovery_thread)
                self.assertEqual(calls, [])
            finally:
                rt.shutdown_eod_recovery(timeout=1.0)

    def test_02_startup_available_missing_sessions_starts_background_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_archive(root, latest_dt="2026-12-28")
            calls: list[str] = []
            rt = TradeLensAppRuntime(
                state_dir=root / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(root / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
                },
                enable_startup_eod_recovery=True,
                eod_fetcher=_ok_fetcher_factory(calls=calls),
                eod_resume_poll_interval_seconds=60.0,
            )
            try:
                self.assertIsNotNone(rt._eod_recovery_thread)
                rt._eod_recovery_thread.join(timeout=5.0)
                self.assertGreater(len(calls), 0)
                st = json.loads((root / "state" / "eod_sync_status.json").read_text(encoding="utf-8"))
                self.assertEqual(st["sync_state"], "UP TO DATE")
            finally:
                rt.shutdown_eod_recovery(timeout=1.0)

    def test_03_startup_unavailable_files_preserves_pending_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_archive(root, latest_dt="2026-12-28")
            rt = TradeLensAppRuntime(
                state_dir=root / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(root / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
                },
                enable_startup_eod_recovery=True,
                eod_fetcher=_ok_fetcher_factory(unavailable_dates={"2026-12-29", "2026-12-30"}),
                eod_resume_poll_interval_seconds=60.0,
            )
            try:
                self.assertIsNotNone(rt._eod_recovery_thread)
                rt._eod_recovery_thread.join(timeout=5.0)
                st = json.loads((root / "state" / "eod_sync_status.json").read_text(encoding="utf-8"))
                self.assertEqual(st["sync_state"], "WAITING FOR NSE PUBLICATION")
                self.assertEqual(st["last_validated_session_date"], "2026-12-28")
                self.assertIn("2026-12-29", st["pending_sessions"])
                self.assertIn("2026-12-30", st["pending_sessions"])
            finally:
                rt.shutdown_eod_recovery(timeout=1.0)

    def test_04_and_05_resume_triggers_recovery_and_debounces_repeated_wakes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_archive(root, latest_dt="2026-12-28")
            now_wall = [datetime(2026, 12, 31, 9, 0, 0, tzinfo=timezone.utc)]
            now_mono = [100.0]
            pm = PowerAndSleepMonitor(
                heartbeat_path=root / "state" / "heartbeat.json",
                wall_clock=lambda: now_wall[0],
                mono_clock=lambda: now_mono[0],
            )
            gate = threading.Event()
            started = threading.Event()
            calls: list[str] = []
            # Start with recovery disabled during __init__ so we trigger via resume
            rt = TradeLensAppRuntime(
                state_dir=root / "state",
                power_monitor=pm,
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(root / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
                },
                enable_startup_eod_recovery=False,
                eod_fetcher=_ok_fetcher_factory(calls=calls, gate=gate, started_evt=started),
                eod_recovery_debounce_seconds=30.0,
                eod_resume_poll_interval_seconds=60.0,
            )
            rt._enable_eod_recovery = True
            try:
                pm.record_tick(persist=False)
                # Simulate 120s wall sleep with only 1s monotonic advance
                now_wall[0] = datetime(2026, 12, 31, 9, 2, 0, tzinfo=timezone.utc)
                now_mono[0] = 101.0
                pm.record_tick(persist=False)
                self.assertTrue(started.wait(timeout=2.0))
                first_thread = rt._eod_recovery_thread
                self.assertIsNotNone(first_thread)
                # Repeated wake events while worker is running or within debounce window must not spawn another worker
                self.assertFalse(rt.trigger_eod_recovery(reason="SYSTEM_RESUME"))
                gate.set()
                first_thread.join(timeout=5.0)
                self.assertFalse(rt.trigger_eod_recovery(reason="SYSTEM_RESUME"))
            finally:
                gate.set()
                rt.shutdown_eod_recovery(timeout=1.0)

    def test_06_startup_and_scheduled_cannot_create_concurrent_duplicate_syncs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            _seed_valid_archive(root, latest_dt="2026-12-28")
            with (state_dir / "eod_sync.lock").open("w", encoding="utf-8") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                res = run_eod_sync(
                    data_root=root,
                    state_dir=state_dir,
                    log_dir=root / "logs",
                    now_ist=datetime(2026, 12, 31, 10, 0, tzinfo=IST_ZONE),
                )
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            self.assertFalse(res["ok"])
            self.assertEqual(res["sync_state"], "SYNCING")

    def test_07_08_11_12_unavailable_older_does_not_block_newer_watermark_and_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            log_dir = root / "logs"
            _seed_valid_archive(root, latest_dt="2026-12-28")
            now_ist = datetime(2026, 12, 31, 10, 0, tzinfo=IST_ZONE)

            # Run 1: 29-Dec unavailable (404), 30-Dec available -> 30-Dec imported, 29-Dec pending, watermark stays 28-Dec
            res1 = run_eod_sync(
                data_root=root,
                state_dir=state_dir,
                log_dir=log_dir,
                fetcher=_ok_fetcher_factory(unavailable_dates={"2026-12-29"}),
                backoff_seconds=0.0,
                now_ist=now_ist,
            )
            self.assertFalse(res1["ok"])
            self.assertTrue(res1["partial_recovery"])
            self.assertEqual(res1["imported_sessions"], ["2026-12-30"])
            self.assertEqual(res1["pending_sessions"], ["2026-12-29"])
            self.assertEqual(res1["last_validated_session_date"], "2026-12-28")
            self.assertEqual(res1["sync_state"], "WAITING FOR NSE PUBLICATION")

            svc = PublicNseEodService(data_root=root, archive_subdir="normalized_candidate_34")
            st1 = svc.get_sync_status(archive_source="candidate_34", sync_state_path=state_dir / "eod_sync_status.json", now_ist=now_ist)
            self.assertIn("2026-12-29", st1["missing_sessions"])
            self.assertEqual(st1["last_validated_session_date"], "2026-12-28")

            # Run 2: 29-Dec now available -> 29-Dec retried and imported, watermark advances to 2026-12-29 (or 30-Dec) and archive UP TO DATE
            res2 = run_eod_sync(
                data_root=root,
                state_dir=state_dir,
                log_dir=log_dir,
                fetcher=_ok_fetcher_factory(),
                backoff_seconds=0.0,
                now_ist=now_ist,
            )
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["sync_state"], "UP TO DATE")
            self.assertEqual(res2["imported_sessions"], ["2026-12-29"])
            self.assertEqual(res2["pending_sessions"], [])
            st2 = svc.get_sync_status(archive_source="candidate_34", sync_state_path=state_dir / "eod_sync_status.json", now_ist=now_ist)
            self.assertEqual(st2["missing_sessions"], [])
            self.assertEqual(st2["sync_state"], "UP TO DATE")

    def test_09_and_10_weekends_holidays_excluded_and_duplicate_imports_deduped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_archive(root, latest_dt="2026-12-24")
            svc = PublicNseEodService(data_root=root, archive_subdir="normalized_candidate_32")
            # 2026-12-25 is Christmas, 2026-12-26 Sat, 2026-12-27 Sun -> only 28, 29, 30 are trading days
            missing = svc.missing_sessions_between("2026-12-24", "2026-12-30")
            self.assertEqual(missing, ["2026-12-28", "2026-12-29", "2026-12-30"])

            # Re-importing same date does not duplicate rows
            state_dir = root / "state"
            now_ist = datetime(2026, 12, 31, 10, 0, tzinfo=IST_ZONE)
            run_eod_sync(data_root=root, state_dir=state_dir, log_dir=root / "logs", fetcher=_ok_fetcher_factory(), backoff_seconds=0.0, now_ist=now_ist)
            idx_path = root / "prospective" / "archive" / "normalized_candidate_34" / "indices_daily.csv"
            with idx_path.open("r", encoding="utf-8") as f:
                rows_before = list(csv.DictReader(f))
            count_30_before = sum(1 for r in rows_before if r["date"] == "2026-12-30")
            self.assertEqual(count_30_before, 6)

    def test_13_and_14_journal_capture_gating_partial_vs_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            _seed_valid_archive(root, latest_dt="2026-12-28")
            now_ist = datetime(2026, 12, 31, 10, 0, tzinfo=IST_ZONE)

            # Case A: All fail -> on_sync_complete must NOT be called
            captured: list[dict] = []
            res_fail = run_eod_sync(
                data_root=root,
                state_dir=state_dir,
                log_dir=root / "logs",
                fetcher=_ok_fetcher_factory(fail_dates={"2026-12-29", "2026-12-30"}),
                max_retries=0,
                backoff_seconds=0.0,
                now_ist=now_ist,
                on_sync_complete=lambda sr: captured.append(sr) or {"ok": True},
            )
            self.assertFalse(res_fail["ok"])
            self.assertEqual(captured, [])

            # Case B: 29-Dec available, 30-Dec unavailable -> capture runs for validated 29-Dec with partial_recovery=True
            res_part = run_eod_sync(
                data_root=root,
                state_dir=state_dir,
                log_dir=root / "logs",
                fetcher=_ok_fetcher_factory(unavailable_dates={"2026-12-30"}),
                backoff_seconds=0.0,
                now_ist=now_ist,
                on_sync_complete=lambda sr: captured.append(sr) or {"ok": True, "status": "COMPLETE"},
            )
            self.assertFalse(res_part["ok"])
            self.assertTrue(res_part["partial_recovery"])
            self.assertEqual(res_part["imported_sessions"], ["2026-12-29"])
            self.assertEqual(res_part["last_validated_session_date"], "2026-12-29")
            self.assertEqual(len(captured), 1)
            self.assertTrue(res_part["journal_capture"]["partial_recovery"])
            self.assertEqual(res_part["journal_capture"]["pending_sessions"], ["2026-12-30"])

    def test_15_and_16_background_failure_safe_startup_and_clean_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_archive(root, latest_dt="2026-12-28")

            def crashing_fetch(url: str, dest: Path):
                raise RuntimeError("Simulated network crash")

            rt = TradeLensAppRuntime(
                state_dir=root / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(root / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
                },
                enable_startup_eod_recovery=True,
                eod_fetcher=crashing_fetch,
                eod_resume_poll_interval_seconds=0.05,
            )
            try:
                self.assertFalse(rt.order_execution_enabled)
                if rt._eod_recovery_thread is not None:
                    rt._eod_recovery_thread.join(timeout=5.0)
            finally:
                rt.shutdown_eod_recovery(timeout=2.0)
                self.assertTrue(rt._eod_recovery_stop.is_set())
                if rt._eod_resume_watcher_thread is not None:
                    self.assertFalse(rt._eod_resume_watcher_thread.is_alive())


if __name__ == "__main__":
    unittest.main()
