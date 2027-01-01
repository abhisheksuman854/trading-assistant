"""Phase 2B regression tests for market_movers and sector_indices."""

from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.app.core.public_nse_eod import PublicNseEodService

IST_ZONE = ZoneInfo("Asia/Kolkata")


def _write_cm_csv(root: Path, rows: list[dict[str, str]]) -> None:
    arch = root / "prospective" / "archive" / "normalized_candidate_34"
    arch.mkdir(parents=True, exist_ok=True)
    with (arch / "cm_eq_isin_prospective.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["date", "isin", "symbol", "series", "open", "high", "low", "close", "prev_close", "volume", "turnover", "source_file"],
        )
        w.writeheader()
        for r in rows:
            w.writerow(r)


def _write_idx_csv(root: Path, rows: list[dict[str, str]]) -> None:
    arch = root / "prospective" / "archive" / "normalized_candidate_34"
    arch.mkdir(parents=True, exist_ok=True)
    with (arch / "indices_daily.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["date", "index_name", "open", "high", "low", "close", "volume", "turnover_cr", "source_file"],
        )
        w.writeheader()
        for r in rows:
            w.writerow(r)


class TestPhase2BMarketIntelligenceExpansion(unittest.TestCase):
    def test_market_movers_filters_ranks_and_caps_heatmap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [
                # Valid liquid EQ gainers/losers
                {"date": "2026-12-31", "isin": "INE001", "symbol": "GAIN1", "series": "EQ", "open": "100", "high": "100", "low": "100", "close": "100", "prev_close": "100", "volume": "1000", "turnover": "5000000", "source_file": "d1.csv"},
                {"date": "2027-01-01", "isin": "INE001", "symbol": "GAIN1", "series": "EQ", "open": "100", "high": "110", "low": "100", "close": "110", "prev_close": "100", "volume": "1000", "turnover": "5000000", "source_file": "d2.csv"},
                # Duplicate row must be ignored deterministically
                {"date": "2027-01-01", "isin": "INE001", "symbol": "GAIN1", "series": "EQ", "open": "100", "high": "999", "low": "100", "close": "999", "prev_close": "100", "volume": "1000", "turnover": "99000000", "source_file": "dup.csv"},
                # Loser
                {"date": "2026-12-31", "isin": "INE002", "symbol": "LOSS1", "series": "EQ", "open": "200", "high": "200", "low": "200", "close": "200", "prev_close": "200", "volume": "1000", "turnover": "6000000", "source_file": "d1.csv"},
                {"date": "2027-01-01", "isin": "INE002", "symbol": "LOSS1", "series": "EQ", "open": "200", "high": "200", "low": "180", "close": "180", "prev_close": "200", "volume": "1000", "turnover": "6000000", "source_file": "d2.csv"},
                # Illiquid (< ₹25L) -> excluded
                {"date": "2026-12-31", "isin": "INE003", "symbol": "ILLIQ", "series": "EQ", "open": "10", "high": "10", "low": "10", "close": "10", "prev_close": "10", "volume": "100", "turnover": "100000", "source_file": "d1.csv"},
                {"date": "2027-01-01", "isin": "INE003", "symbol": "ILLIQ", "series": "EQ", "open": "10", "high": "15", "low": "10", "close": "15", "prev_close": "10", "volume": "100", "turnover": "100000", "source_file": "d2.csv"},
                # Non-EQ series -> excluded
                {"date": "2026-12-31", "isin": "INE004", "symbol": "BESERIES", "series": "BE", "open": "50", "high": "50", "low": "50", "close": "50", "prev_close": "50", "volume": "1000", "turnover": "9000000", "source_file": "d1.csv"},
                {"date": "2027-01-01", "isin": "INE004", "symbol": "BESERIES", "series": "BE", "open": "50", "high": "80", "low": "50", "close": "80", "prev_close": "50", "volume": "1000", "turnover": "9000000", "source_file": "d2.csv"},
                # Missing prev session -> excluded
                {"date": "2027-01-01", "isin": "INE005", "symbol": "NOPREV", "series": "EQ", "open": "50", "high": "60", "low": "50", "close": "60", "prev_close": "50", "volume": "1000", "turnover": "8000000", "source_file": "d2.csv"},
                # Zero prev close -> excluded
                {"date": "2026-12-31", "isin": "INE006", "symbol": "ZEROPREV", "series": "EQ", "open": "0", "high": "0", "low": "0", "close": "0", "prev_close": "0", "volume": "1000", "turnover": "8000000", "source_file": "d1.csv"},
                {"date": "2027-01-01", "isin": "INE006", "symbol": "ZEROPREV", "series": "EQ", "open": "10", "high": "10", "low": "10", "close": "10", "prev_close": "0", "volume": "1000", "turnover": "8000000", "source_file": "d2.csv"},
            ]
            # Add 26 extra stocks to verify heatmap cap=24 and turnover ordering
            for i in range(26):
                isin = f"INE9{i:02d}"
                sym = f"LIQ{i:02d}"
                turn = str(3_000_000 + i * 1_000_000)
                rows.append({"date": "2026-12-31", "isin": isin, "symbol": sym, "series": "EQ", "open": "100", "high": "100", "low": "100", "close": "100", "prev_close": "100", "volume": "1000", "turnover": turn, "source_file": "d1.csv"})
                rows.append({"date": "2027-01-01", "isin": isin, "symbol": sym, "series": "EQ", "open": "100", "high": "102", "low": "99", "close": "101", "prev_close": "100", "volume": "1000", "turnover": turn, "source_file": "d2.csv"})

            _write_cm_csv(root, rows)
            svc = PublicNseEodService(data_root=root, archive_subdir="normalized_candidate_34")
            movers = svc.get_market_movers(session_date="2027-01-01")

            self.assertEqual(movers["data_status"], "HISTORICAL_EOD")
            self.assertEqual(movers["is_live"], False)
            self.assertEqual(movers["liquidity_threshold"], 2_500_000.0)
            self.assertEqual(len(movers["top_gainers"]), 5)
            self.assertEqual(len(movers["top_losers"]), 5)
            self.assertEqual(len(movers["heatmap_tiles"]), 24)

            g0 = movers["top_gainers"][0]
            self.assertEqual(g0["symbol"], "GAIN1")
            self.assertEqual(g0["close"], 110.0)
            self.assertEqual(g0["change_pts"], 10.0)
            self.assertEqual(g0["change_pct"], 10.0)

            l0 = movers["top_losers"][0]
            self.assertEqual(l0["symbol"], "LOSS1")
            self.assertEqual(l0["change_pts"], -20.0)
            self.assertEqual(l0["change_pct"], -10.0)

            # Highest turnover tile must be LIQ25 (28M), not GAIN1 (5M)
            self.assertEqual(movers["heatmap_tiles"][0]["symbol"], "LIQ25")
            all_syms = {r["symbol"] for r in movers["top_gainers"] + movers["top_losers"] + movers["heatmap_tiles"]}
            self.assertNotIn("ILLIQ", all_syms)
            self.assertNotIn("BESERIES", all_syms)
            self.assertNotIn("NOPREV", all_syms)
            self.assertNotIn("ZEROPREV", all_syms)

    def test_sector_indices_snapshot_helper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            for dt, f in (("2026-12-31", 1.0), ("2027-01-01", 1.02)):
                for name, base in (
                    ("Nifty IT", 30000.0),
                    ("Nifty Pharma", 31000.0),
                    ("Nifty FMCG", 47000.0),
                    ("Nifty Auto", 28000.0),
                    ("Nifty Metal", 11000.0),
                ):
                    c = round(base * f, 2)
                    rows.append({"date": dt, "index_name": name, "open": str(c), "high": str(c), "low": str(c), "close": str(c), "volume": "100", "turnover_cr": "10", "source_file": "s.csv"})
            _write_idx_csv(root, rows)
            svc = PublicNseEodService(data_root=root, archive_subdir="normalized_candidate_34")
            snaps = svc.get_latest_index_snapshots(
                symbols=svc.SECTOR_TERMINAL_INDICES,
                now_ist=datetime(2027, 1, 1, 19, 0, tzinfo=IST_ZONE),
            )
            self.assertEqual(len(snaps), 5)
            self.assertEqual([s["symbol"] for s in snaps], ["NIFTY IT", "NIFTY PHARMA", "NIFTY FMCG", "NIFTY AUTO", "NIFTY METAL"])
            for s in snaps:
                self.assertEqual(s["data_status"], "HISTORICAL_EOD")
                self.assertEqual(s["is_live"], False)
                self.assertEqual(s["change_pct"], 2.0)


if __name__ == "__main__":
    unittest.main()
