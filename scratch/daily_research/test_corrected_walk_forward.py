#!/usr/bin/env python3
"""Unit tests for the corrected daily breakout walk-forward simulator."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_corrected_walk_forward import (  # noqa: E402
    compute_trailing_atr,
    evaluate_bar_exit,
    is_in_excluded_window,
    run_portfolio_simulation,
)


class TestExecutionRules(unittest.TestCase):
    def test_stop_gap_through_exits_at_open(self) -> None:
        bar = {"open": 92.0, "high": 95.0, "low": 91.0, "close": 94.0}
        outcome, price = evaluate_bar_exit(bar, sl=95.0, tgt=110.0, is_entry_bar=False)
        self.assertEqual(outcome, "LOSS")
        self.assertEqual(price, 92.0)

    def test_target_gap_through_exits_at_open(self) -> None:
        bar = {"open": 115.0, "high": 116.0, "low": 112.0, "close": 114.0}
        outcome, price = evaluate_bar_exit(bar, sl=95.0, tgt=110.0, is_entry_bar=False)
        self.assertEqual(outcome, "WIN")
        self.assertEqual(price, 115.0)

    def test_same_bar_ambiguity_is_stop_first(self) -> None:
        bar = {"open": 100.0, "high": 112.0, "low": 94.0, "close": 108.0}
        outcome, price = evaluate_bar_exit(bar, sl=95.0, tgt=110.0, is_entry_bar=False)
        self.assertEqual(outcome, "LOSS")
        self.assertEqual(price, 95.0)

    def test_entry_bar_does_not_gap_through(self) -> None:
        bar = {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0}
        outcome, price = evaluate_bar_exit(bar, sl=95.0, tgt=110.0, is_entry_bar=True)
        self.assertIsNone(outcome)
        self.assertIsNone(price)

    def test_excluded_window(self) -> None:
        excl = {"ISIN1": [(10, 40)]}
        self.assertTrue(is_in_excluded_window("ISIN1", 25, excl))
        self.assertFalse(is_in_excluded_window("ISIN1", 41, excl))


class TestPortfolioAndSuspension(unittest.TestCase):
    def _make_dates(self, n: int) -> list[str]:
        return [f"2025-01-{i+1:02d}" for i in range(n)]

    def test_suspension_does_not_exit_at_prev_close(self) -> None:
        dates = self._make_dates(35)
        bars = {}
        # Flat 100 for 0..19, breakout at 20 (close=110), entry at 21 (open=110), then suspended 22..34!
        for i, d in enumerate(dates):
            if i <= 19:
                bars[d] = {"date": d, "isin": "ISIN_S", "symbol": "SUSP", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000, "turnover": 100000.0}
            elif i == 20:
                bars[d] = {"date": d, "isin": "ISIN_S", "symbol": "SUSP", "open": 100.0, "high": 111.0, "low": 100.0, "close": 110.0, "volume": 5000, "turnover": 550000.0}
            elif i == 21:
                bars[d] = {"date": d, "isin": "ISIN_S", "symbol": "SUSP", "open": 110.0, "high": 111.0, "low": 109.0, "close": 110.5, "volume": 1000, "turnover": 110000.0}
            # Suspended after day 21!
        reg_map = {d: "UPTREND" for d in dates}
        res = run_portfolio_simulation(
            dates, {"ISIN_S": bars}, {}, reg_map, start_idx=20, end_idx=34, cost_bps=10.0
        )
        self.assertEqual(res["summary"]["closed_trades"], 0)
        self.assertEqual(res["summary"]["unresolved_open"], 1)
        self.assertEqual(res["unresolved_positions"][0]["status"], "UNRESOLVED_SUSPENDED")
        self.assertGreater(res["unresolved_positions"][0]["stale_days"], 0)

    def test_capacity_limit_and_10bps_cost(self) -> None:
        dates = self._make_dates(35)
        bars_by_isin = {}
        # Create 12 symbols all breaking out on day 20, max_slots=10 -> 2 rejected
        for s_idx in range(12):
            sym = f"SYM{s_idx:02d}"
            isin = f"ISIN{s_idx:02d}"
            bmap = {}
            for i, d in enumerate(dates):
                if i <= 19:
                    bmap[d] = {"date": d, "isin": isin, "symbol": sym, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000, "turnover": float(100000 + s_idx * 1000)}
                elif i == 20:
                    bmap[d] = {"date": d, "isin": isin, "symbol": sym, "open": 100.0, "high": 105.0, "low": 100.0, "close": 104.0, "volume": 2000, "turnover": float(200000 + s_idx * 1000)}
                else:
                    # Flat after entry -> expires on 10th session at 104.0
                    bmap[d] = {"date": d, "isin": isin, "symbol": sym, "open": 104.0, "high": 104.5, "low": 103.5, "close": 104.0, "volume": 1000, "turnover": 104000.0}
            bars_by_isin[isin] = bmap

        reg_map = {d: "UPTREND" for d in dates}
        res = run_portfolio_simulation(
            dates, bars_by_isin, {}, reg_map, start_idx=20, end_idx=34, cost_bps=10.0, max_slots=10
        )
        self.assertEqual(res["summary"]["closed_trades"], 10)
        self.assertEqual(res["summary"]["skipped_capacity"], 2)
        # Flat trade from 104->104 with 10 bps round-trip cost should have ~ -0.10% net return
        self.assertAlmostEqual(res["closed_trades"][0]["net_ret_pct"], -0.10, places=2)


if __name__ == "__main__":
    unittest.main()
