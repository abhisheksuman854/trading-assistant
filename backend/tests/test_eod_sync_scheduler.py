"""Tests for automated NSE EOD synchronization & LaunchAgent scheduler (Lesson 11.6.23)."""

from __future__ import annotations

import csv
import fcntl
import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

from backend.app.data.session_clock import IST_ZONE
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.app.runtime.eod_sync import (
    LAUNCHD_LABEL,
    REPO_ROOT,
    build_eod_sync_plist,
    run_eod_sync,
)
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api
from backend.tests.test_eod_ticker_and_sync_reliability import _write_archive


def _make_nse_artifacts(dt: str, dest: Path, kind: str) -> None:
    if kind == "idx":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Index Name", "Index Date", "Open Index Value", "High Index Value", "Low Index Value", "Closing Index Value", "Volume", "Turnover (Rs. Cr.)"])
        for i in range(6):
            name = "Nifty 50" if i == 0 else ("Nifty Bank" if i == 1 else f"Nifty Sector {i}")
            w.writerow([name, dt, "25500", "25600", "25400", "25580.5", "100000", "5000"])
        dest.write_text(buf.getvalue(), encoding="utf-8")
    elif kind == "cm":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["TradDt", "ISIN", "TckrSymb", "SctySrs", "OpnPric", "HghPric", "LwPric", "ClsPric", "PrvsClsgPric", "TtlTradgVol", "TtlTrfVal"])
        for i in range(110):
            w.writerow([dt, f"INE000A{i:05d}", f"SYM{i}", "EQ", "100", "105", "99", "104", "100", "10000", "1040000"])
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr(f"cm_{dt}.csv", buf.getvalue())
    elif kind == "deliv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["SYMBOL", "SERIES", "DATE1", "TTL_TRD_QNTY", "DELIV_QTY", "DELIV_PER"])
        for i in range(110):
            w.writerow([f"SYM{i}", "EQ", dt, "10000", "5500", "55.0"])
        dest.write_text(buf.getvalue(), encoding="utf-8")


class TestEodSyncScheduler(unittest.TestCase):
    def test_01_launchagent_plist_schedule_repo_interpreter_and_zero_secrets(self) -> None:
        plist = build_eod_sync_plist(repo_root=REPO_ROOT)
        self.assertEqual(plist["Label"], LAUNCHD_LABEL)
        self.assertEqual(plist["WorkingDirectory"], str(REPO_ROOT.resolve()))
        self.assertEqual(plist["ProgramArguments"][0], str(REPO_ROOT / "backend" / ".venv" / "bin" / "python3.12"))
        self.assertEqual(plist["ProgramArguments"][1:], ["-m", "backend.app.runtime.eod_sync", "run"])
        self.assertFalse(plist["RunAtLoad"])
        intervals = plist["StartCalendarInterval"]
        self.assertEqual(len(intervals), 5)
        self.assertEqual([i["Weekday"] for i in intervals], [1, 2, 3, 4, 5])
        for iv in intervals:
            self.assertEqual(iv["Hour"], 18)
            self.assertEqual(iv["Minute"], 30)
        serialized = json.dumps(plist)
        for forbidden in ("API_KEY", "API_SECRET", "PASSWORD", "TOTP"):
            self.assertNotIn(forbidden, serialized)

    def test_02_catch_up_recovery_idempotency_and_archive_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            log_dir = root / "logs"
            _write_archive(
                root,
                "normalized_candidate_32",
                indices_rows=[{"date": "2026-12-21", "index_name": "Nifty 50", "close": "25562.55"}],
                cm_dates=["2026-12-21"],
            )
            now_ist = datetime(2026, 12, 24, 14, 30, tzinfo=IST_ZONE)
            fetched_urls: list[str] = []

            def fake_fetch(url: str, dest: Path):
                fetched_urls.append(url)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dt = dest.parent.name
                kind = "idx" if "ind_close_all_" in url else ("cm" if "BhavCopy_NSE_CM_" in url else "deliv")
                _make_nse_artifacts(dt, dest, kind)
                return {"url": url, "file": str(dest), "status": "DOWNLOADED", "http_code": 200}

            res = run_eod_sync(
                data_root=root,
                state_dir=state_dir,
                log_dir=log_dir,
                fetcher=fake_fetch,
                backoff_seconds=0.0,
                now_ist=now_ist,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["sync_state"], "UP TO DATE")
            self.assertEqual(res["archive_source"], "candidate_34")
            self.assertEqual(res["imported_sessions"], ["2026-12-22", "2026-12-23"])
            self.assertEqual(res["last_validated_session_date"], "2026-12-23")
            self.assertEqual(res["requests_made"], 6)

            # candidate_32 untouched (still only 2026-12-21)
            c32_rows = (root / "prospective" / "archive" / "normalized_candidate_32" / "indices_daily.csv").read_text(encoding="utf-8")
            self.assertNotIn("2026-12-22", c32_rows)

            # Idempotent re-run makes 0 external requests
            res2 = run_eod_sync(
                data_root=root,
                state_dir=state_dir,
                log_dir=log_dir,
                fetcher=lambda u, d: (_ for _ in ()).throw(AssertionError("No fetch expected")),
                now_ist=now_ist,
            )
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["requests_made"], 0)

    def test_03_lock_prevents_overlap_and_partial_failure_preserves_watermark(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            log_dir = root / "logs"
            state_dir.mkdir(parents=True, exist_ok=True)
            _write_archive(
                root,
                "normalized_candidate_32",
                indices_rows=[{"date": "2026-12-21", "index_name": "Nifty 50", "close": "25562.55"}],
                cm_dates=["2026-12-21"],
            )
            now_ist = datetime(2026, 12, 24, 14, 30, tzinfo=IST_ZONE)

            # 1. Lock held -> overlapping run returns SYNCING immediately
            with (state_dir / "eod_sync.lock").open("w", encoding="utf-8") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                res_locked = run_eod_sync(data_root=root, state_dir=state_dir, log_dir=log_dir, now_ist=now_ist)
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            self.assertFalse(res_locked["ok"])
            self.assertEqual(res_locked["sync_state"], "SYNCING")

            # 2. Malformed CM ZIP fails validation -> watermark stays 2026-12-21, bounded retries respected
            attempts = []

            def bad_cm_fetch(url: str, dest: Path):
                attempts.append(url)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dt = dest.parent.name
                if "ind_close_all_" in url:
                    _make_nse_artifacts(dt, dest, "idx")
                else:
                    dest.write_bytes(b"corrupt-zip")
                return {"url": url, "file": str(dest), "status": "DOWNLOADED", "http_code": 200}

            res_bad = run_eod_sync(
                data_root=root,
                state_dir=state_dir,
                log_dir=log_dir,
                fetcher=bad_cm_fetch,
                max_retries=1,
                backoff_seconds=0.0,
                now_ist=now_ist,
            )
            self.assertFalse(res_bad["ok"])
            self.assertEqual(res_bad["sync_state"], "SYNC FAILED")
            self.assertEqual(res_bad["last_validated_session_date"], "2026-12-21")

            # 3. HTTP 404 -> WAITING FOR NSE PUBLICATION without retrying
            calls_404 = []

            def fetch_404(url: str, dest: Path):
                calls_404.append(url)
                return {"url": url, "status": "NOT_FOUND_404", "http_code": 404}

            res_404 = run_eod_sync(
                data_root=root,
                state_dir=state_dir,
                log_dir=log_dir,
                fetcher=fetch_404,
                max_retries=2,
                backoff_seconds=0.0,
                now_ist=now_ist,
            )
            self.assertFalse(res_404["ok"])
            self.assertEqual(res_404["sync_state"], "WAITING FOR NSE PUBLICATION")
            self.assertEqual(len(calls_404), 2)

    def test_04_dashboard_sync_ui_and_protected_sync_route(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_archive(
                root,
                "normalized_candidate_32",
                indices_rows=[{"date": "2026-12-21", "index_name": "Nifty 50", "close": "25562.55"}],
                cm_dates=["2026-12-21"],
            )
            rt = TradeLensAppRuntime(
                state_dir=root / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(root / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
                }
            )
            h = make_api_handler(rt)

            st_sync, body_sync = _dispatch_api(h, "GET", "/api/public-eod/sync-status")
            self.assertEqual(st_sync, 200)
            self.assertIn("sync_state", body_sync)
            self.assertIn("scheduler_installed", body_sync)

            # Remote IP blocked on POST /api/public-eod/sync
            st_ip, _ = _dispatch_api(h, "POST", "/api/public-eod/sync", client_ip="203.0.113.55")
            self.assertEqual(st_ip, 403)

            html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
            for marker in ("miSyncStatusBadge", "miSyncNowBtn", "/api/public-eod/sync", "multi-user redistribution"):
                self.assertIn(marker, html)


if __name__ == "__main__":
    unittest.main()
