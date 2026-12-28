"""Tests for zero-cost NSE EOD market snapshot ticker & sync reliability (Lessons 11.6.21 & 11.6.22)."""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
from unittest import mock
from datetime import datetime
from pathlib import Path

from backend.app.core.public_nse_eod import PublicNseEodService
from backend.app.data.session_clock import IST_ZONE
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api


def _write_archive(
    root: Path,
    subdir: str,
    indices_rows: list[dict],
    cm_dates: list[str],
) -> None:
    norm_dir = root / "prospective" / "archive" / subdir
    norm_dir.mkdir(parents=True, exist_ok=True)
    with (norm_dir / "indices_daily.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["date", "index_name", "open", "high", "low", "close", "volume", "turnover", "source_file"],
        )
        w.writeheader()
        for r in indices_rows:
            w.writerow(r)
    with (norm_dir / "cm_eq_isin_prospective.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "symbol", "isin", "series", "close"])
        w.writeheader()
        for dt in cm_dates:
            w.writerow({"date": dt, "symbol": "RELIANCE", "isin": "INE002A01018", "series": "EQ", "close": "1240.0"})
    with (norm_dir / "delivery_prospective.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["session_date", "symbol", "series", "delivery_pct"])
        w.writeheader()


class TestEodTickerAndSyncReliability(unittest.TestCase):
    def test_01_valid_nifty_and_banknifty_eod_snapshot_and_missing_prev_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_archive(
                root,
                "normalized_candidate_32",
                indices_rows=[
                    {"date": "2026-12-18", "index_name": "Nifty 50", "close": "25728.55"},
                    {"date": "2026-12-21", "index_name": "Nifty 50", "close": "25562.55"},
                    {"date": "2026-12-18", "index_name": "Nifty Bank", "close": "63909.60"},
                    {"date": "2026-12-21", "index_name": "Nifty Bank", "close": "62906.95"},
                ],
                cm_dates=["2026-12-18", "2026-12-21"],
            )
            svc = PublicNseEodService(data_root=root, archive_subdir="normalized_candidate_32")
            snaps = svc.get_latest_index_snapshots(now_ist=datetime(2026, 12, 22, 10, 0, tzinfo=IST_ZONE))
            by_sym = {s["symbol"]: s for s in snaps}

            n50 = by_sym["NIFTY 50"]
            self.assertEqual(n50["value"], 25562.55)
            self.assertEqual(n50["previous_close"], 25728.55)
            self.assertEqual(n50["change_pts"], -166.0)
            self.assertEqual(n50["change_pct"], -0.65)
            self.assertEqual(n50["session_date"], "2026-12-21")
            self.assertEqual(n50["presentation_status"], "HISTORICAL_EOD")
            self.assertEqual(n50["data_status"], "HISTORICAL_EOD")
            self.assertNotIn("LIVE", n50["presentation_status"])

            bn = by_sym["BANKNIFTY"]
            self.assertEqual(bn["value"], 62906.95)
            self.assertEqual(bn["presentation_status"], "HISTORICAL_EOD")

            # Single-session archive -> previous_close and change must be None, never 0
            _write_archive(
                root,
                "normalized",
                indices_rows=[{"date": "2026-12-21", "index_name": "Nifty 50", "close": "25562.55"}],
                cm_dates=["2026-12-21"],
            )
            svc_single = PublicNseEodService(data_root=root, archive_subdir="normalized")
            snaps_single = {s["symbol"]: s for s in svc_single.get_latest_index_snapshots(now_ist=datetime(2026, 12, 22, 10, 0, tzinfo=IST_ZONE))}
            self.assertIsNone(snaps_single["NIFTY 50"]["previous_close"])
            self.assertIsNone(snaps_single["NIFTY 50"]["change_pts"])
            self.assertIsNone(snaps_single["NIFTY 50"]["change_pct"])
            self.assertEqual(snaps_single["BANKNIFTY"]["presentation_status"], "UNAVAILABLE")
            self.assertIsNone(snaps_single["BANKNIFTY"]["value"])

    def test_02_stale_detection_and_missing_sessions_calendar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_archive(
                root,
                "normalized",
                indices_rows=[{"date": "2026-12-11", "index_name": "Nifty 50", "close": "25500.0"}],
                cm_dates=["2026-12-11"],
            )
            svc = PublicNseEodService(data_root=root, archive_subdir="normalized")
            # On 2026-12-24 14:30 IST, expected latest completed is 2026-12-23 (>5 trading days after 2026-12-11)
            now_ist = datetime(2026, 12, 24, 14, 30, tzinfo=IST_ZONE)
            snaps = {s["symbol"]: s for s in svc.get_latest_index_snapshots(now_ist=now_ist)}
            self.assertEqual(snaps["NIFTY 50"]["presentation_status"], "STALE")
            self.assertTrue(snaps["NIFTY 50"]["is_stale"])

            sync = svc.get_sync_status(archive_source="original_10", now_ist=now_ist)
            self.assertEqual(sync["expected_latest_session_date"], "2026-12-23")
            self.assertEqual(sync["availability_status"], "STALE_MISSING_SESSIONS")
            self.assertIn("2026-12-22", sync["missing_sessions"])
            self.assertIn("2026-12-23", sync["missing_sessions"])
            self.assertNotIn("2026-12-24", sync["missing_sessions"])

    def test_03_sync_missing_sessions_watermark_atomic_and_retry_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_archive(
                root,
                "normalized_candidate_32",
                indices_rows=[{"date": "2026-12-21", "index_name": "Nifty 50", "close": "25562.55"}],
                cm_dates=["2026-12-21"],
            )
            svc = PublicNseEodService(data_root=root, archive_subdir="normalized_candidate_32")
            state_path = root / "state" / "eod_sync_status.json"
            now_ist = datetime(2026, 12, 24, 14, 30, tzinfo=IST_ZONE)

            # Failed acquisition must NOT advance watermark and must respect max_retries
            attempts = []

            def failing_acquire(dt: str):
                attempts.append(dt)
                raise RuntimeError("NSE upstream timeout")

            res_fail = svc.sync_missing_sessions(
                acquire_fn=failing_acquire,
                sync_state_path=state_path,
                archive_source="candidate_32",
                max_retries=1,
                now_ist=now_ist,
            )
            self.assertFalse(res_fail["ok"])
            self.assertEqual(attempts, ["2026-12-22", "2026-12-22"])
            self.assertEqual(res_fail["last_validated_session_date"], "2026-12-21")

            # Partial import: 2026-12-22 succeeds, 2026-12-23 returns 404 (no retry)
            calls2 = []

            def partial_acquire(dt: str):
                calls2.append(dt)
                if dt == "2026-12-22":
                    return {"status": "ACQUIRED", "date": dt}
                raise FileNotFoundError("404 not published")

            res_part = svc.sync_missing_sessions(
                acquire_fn=partial_acquire,
                sync_state_path=state_path,
                archive_source="candidate_32",
                max_retries=2,
                now_ist=now_ist,
            )
            self.assertFalse(res_part["ok"])
            self.assertEqual(calls2, ["2026-12-22", "2026-12-23"])
            self.assertEqual(res_part["acquired_sessions"], ["2026-12-22"])
            self.assertEqual(res_part["last_validated_session_date"], "2026-12-22")

    def test_04_api_indices_and_sync_status_routes_distinguish_live_vs_eod(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_archive(
                root,
                "normalized_candidate_32",
                indices_rows=[
                    {"date": "2026-12-18", "index_name": "Nifty 50", "close": "25728.55"},
                    {"date": "2026-12-21", "index_name": "Nifty 50", "close": "25562.55"},
                    {"date": "2026-12-18", "index_name": "Nifty Bank", "close": "63909.60"},
                    {"date": "2026-12-21", "index_name": "Nifty Bank", "close": "62906.95"},
                ],
                cm_dates=["2026-12-18", "2026-12-21"],
            )
            rt = TradeLensAppRuntime(
                state_dir=root / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(root / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
                }
            )
            h = make_api_handler(rt)

            st_idx, body_idx = _dispatch_api(h, "GET", "/api/indices")
            self.assertEqual(st_idx, 200)
            self.assertEqual(body_idx["data_status"], "UNAVAILABLE")
            self.assertEqual(body_idx["live_feed_status"], "UNAVAILABLE")
            self.assertEqual(body_idx["eod_snapshot_status"], "HISTORICAL_EOD")
            self.assertEqual(body_idx["eod_session_date"], "2026-12-21")
            self.assertEqual(body_idx["eod_archive_source"], "candidate_32")
            self.assertEqual(len(body_idx["indices"]), 2)
            self.assertEqual(body_idx["indices"][0]["presentation_status"], "HISTORICAL_EOD")

            with mock.patch(
                "backend.app.runtime.eod_sync.inspect_scheduler_status",
                return_value={"scheduler_installed": False, "scheduler_enabled": False},
            ):
                st_sync, body_sync = _dispatch_api(h, "GET", "/api/public-eod/sync-status")
            self.assertEqual(st_sync, 200)
            self.assertEqual(body_sync["archive_source"], "candidate_32")
            self.assertEqual(body_sync["last_imported_session_date"], "2026-12-21")
            self.assertFalse(body_sync["scheduler_active"])

            # Frontend contains honest HISTORICAL_EOD ticker labeling (moved to ux_mode.js in Lesson 11.6.28)
            html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
            ux_js = (Path(__file__).resolve().parents[2] / "frontend" / "assets" / "core" / "ux_mode.js").read_text(encoding="utf-8")
            self.assertIn("HISTORICAL_EOD", html)
            self.assertIn("HISTORICAL DAILY", ux_js)
            self.assertIn("Live Feed: UNAVAILABLE", html)


if __name__ == "__main__":
    unittest.main()
