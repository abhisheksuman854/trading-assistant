"""Phase 2A regression tests for canonical 5-index PUBLIC_NSE_EOD snapshots."""

from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.app.core.public_nse_eod import PublicNseEodService

IST_ZONE = ZoneInfo("Asia/Kolkata")


def _write_indices_csv(base: Path, rows: list[dict[str, str]]) -> None:
    arch = base / "prospective" / "archive" / "normalized_candidate_34"
    arch.mkdir(parents=True, exist_ok=True)
    with (arch / "indices_daily.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["date", "index_name", "open", "high", "low", "close", "volume", "turnover_cr", "source_file"],
        )
        w.writeheader()
        for r in rows:
            w.writerow(r)


class TestPhase2ACanonicalIndexSnapshots(unittest.TestCase):
    def test_canonical_five_indices_with_ohlc_and_prev_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            for dt, factor in (("2026-12-31", 1.0), ("2027-01-01", 1.01)):
                for name, base_val, vol, turn in (
                    ("Nifty 50", 25000.0, "100000", "12000.5"),
                    ("Nifty Bank", 62000.0, "200000", "4000.0"),
                    ("Nifty Financial Services", 28000.0, "50000", "5000.0"),
                    ("Nifty Midcap Select", 14000.0, "300000", "5300.0"),
                    ("India VIX", 13.0, "", ""),
                ):
                    c = round(base_val * factor, 2)
                    rows.append(
                        {
                            "date": dt,
                            "index_name": name,
                            "open": str(round(c * 0.995, 2)),
                            "high": str(round(c * 1.01, 2)),
                            "low": str(round(c * 0.99, 2)),
                            "close": str(c),
                            "volume": vol,
                            "turnover_cr": turn,
                            "source_file": "test.csv",
                        }
                    )
            _write_indices_csv(root, rows)
            svc = PublicNseEodService(data_root=root, archive_subdir="normalized_candidate_34")
            snaps = {
                s["symbol"]: s
                for s in svc.get_latest_index_snapshots(now_ist=datetime(2027, 1, 1, 19, 0, tzinfo=IST_ZONE))
            }
            self.assertEqual(set(snaps.keys()), {"NIFTY 50", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "INDIA VIX"})
            for sym, snap in snaps.items():
                self.assertEqual(snap["data_status"], "HISTORICAL_EOD")
                self.assertEqual(snap["is_live"], False)
                self.assertEqual(snap["source"], "PUBLIC_NSE_EOD")
                self.assertEqual(snap["session_date"], "2027-01-01")
                self.assertIsNotNone(snap["previous_close"])
                self.assertIsNotNone(snap["change_pts"])
                self.assertIsNotNone(snap["change_pct"])
                self.assertIsNotNone(snap["open"])
                self.assertIsNotNone(snap["high"])
                self.assertIsNotNone(snap["low"])
            self.assertIsNone(snaps["INDIA VIX"]["volume"])
            self.assertIsNone(snaps["INDIA VIX"]["turnover_cr"])
            self.assertEqual(snaps["NIFTY 50"]["change_pts"], 250.0)
            self.assertEqual(snaps["NIFTY 50"]["change_pct"], 1.0)

    def test_duplicate_keys_and_invalid_values_handled_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_indices_csv(
                root,
                [
                    {"date": "2026-12-31", "index_name": "Nifty 50", "open": "100", "high": "105", "low": "95", "close": "100", "volume": "10", "turnover_cr": "1", "source_file": "a.csv"},
                    {"date": "2027-01-01", "index_name": "Nifty 50", "open": "101", "high": "106", "low": "99", "close": "105", "volume": "20", "turnover_cr": "2", "source_file": "b.csv"},
                    # Duplicate date row must be ignored so prev_close remains 2026-12-31 (100), not 105!
                    {"date": "2027-01-01", "index_name": "Nifty 50", "open": "999", "high": "999", "low": "999", "close": "999", "volume": "99", "turnover_cr": "9", "source_file": "dup.csv"},
                    # Invalid zero/non-numeric close must return UNAVAILABLE, never 0
                    {"date": "2027-01-01", "index_name": "India VIX", "open": "", "high": "", "low": "", "close": "0", "volume": "", "turnover_cr": "", "source_file": "b.csv"},
                ],
            )
            svc = PublicNseEodService(data_root=root, archive_subdir="normalized_candidate_34")
            snaps = {
                s["symbol"]: s
                for s in svc.get_latest_index_snapshots(now_ist=datetime(2027, 1, 1, 19, 0, tzinfo=IST_ZONE))
            }
            n50 = snaps["NIFTY 50"]
            self.assertEqual(n50["value"], 105.0)
            self.assertEqual(n50["previous_close"], 100.0)
            self.assertEqual(n50["change_pts"], 5.0)
            self.assertEqual(n50["change_pct"], 5.0)

            vix = snaps["INDIA VIX"]
            self.assertEqual(vix["data_status"], "UNAVAILABLE")
            self.assertIsNone(vix["value"])
            self.assertIsNone(vix["change_pts"])

    def test_single_session_returns_none_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_indices_csv(
                root,
                [
                    {"date": "2027-01-01", "index_name": "Nifty 50", "open": "100", "high": "105", "low": "95", "close": "102", "volume": "10", "turnover_cr": "1", "source_file": "a.csv"},
                ],
            )
            svc = PublicNseEodService(data_root=root, archive_subdir="normalized_candidate_34")
            snaps = {
                s["symbol"]: s
                for s in svc.get_latest_index_snapshots(now_ist=datetime(2027, 1, 1, 19, 0, tzinfo=IST_ZONE))
            }
            n50 = snaps["NIFTY 50"]
            self.assertEqual(n50["value"], 102.0)
            self.assertIsNone(n50["previous_close"])
            self.assertIsNone(n50["change_pts"])
            self.assertIsNone(n50["change_pct"])


if __name__ == "__main__":
    unittest.main()
