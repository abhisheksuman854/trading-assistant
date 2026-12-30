"""Offline tests for Lesson 11.6.59 Historical Validation Intelligence & Performance Metrics."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.app.core.market_scanner import (
    compute_trade_performance_metrics,
    run_scanner_walkforward_evaluation,
)
from backend.tests.test_market_scanner import _seed_scanner_eod_archive


def _trades(net_vals: list[float], cost_pct: float = 0.20) -> list[dict]:
    return [
        {"net_return_pct": v, "gross_return_pct": round(v + cost_pct, 4)}
        for v in net_vals
    ]


class TestHistoricalValidationMetrics(unittest.TestCase):
    def test_01_all_winning_trades_explicit_infinite_profit_factor(self) -> None:
        m = compute_trade_performance_metrics(_trades([2.0, 3.0, 1.0]))
        self.assertEqual(m["count"], 3)
        self.assertEqual(m["win_count"], 3)
        self.assertEqual(m["loss_count"], 0)
        self.assertEqual(m["win_rate_pct"], 100.0)
        self.assertIsNone(m["profit_factor"])
        self.assertEqual(m["profit_factor_status"], "INFINITE_NO_LOSSES")
        self.assertEqual(m["max_drawdown_pct"], 0.0)
        self.assertEqual(m["max_consecutive_wins"], 3)
        self.assertEqual(m["max_consecutive_losses"], 0)
        self.assertEqual(m["equity_curve_convention"], "COMPOUNDED_SEQUENTIAL_TRADE_RETURNS")
        # 1.02 * 1.03 * 1.01 = 1.061106
        self.assertAlmostEqual(m["ending_equity_multiple"], 1.0611, places=4)

    def test_02_all_losing_trades_and_compounded_drawdown(self) -> None:
        m = compute_trade_performance_metrics(_trades([-10.0, -10.0]))
        self.assertEqual(m["win_count"], 0)
        self.assertEqual(m["loss_count"], 2)
        self.assertEqual(m["profit_factor"], 0.0)
        self.assertEqual(m["profit_factor_status"], "CALCULATED")
        # 1.0 -> 0.90 -> 0.81 => 19.0% drawdown
        self.assertAlmostEqual(m["max_drawdown_pct"], 19.0, places=4)
        self.assertAlmostEqual(m["ending_equity_multiple"], 0.81, places=4)
        self.assertEqual(m["max_consecutive_losses"], 2)

    def test_03_mixed_trades_profit_factor_median_and_streaks(self) -> None:
        # +10%, -5%, -5%, +4% => gross_profit=14, gross_loss=10, PF=1.4
        m = compute_trade_performance_metrics(_trades([10.0, -5.0, -5.0, 4.0]))
        self.assertEqual(m["count"], 4)
        self.assertEqual(m["win_count"], 2)
        self.assertEqual(m["loss_count"], 2)
        self.assertEqual(m["win_rate_pct"], 50.0)
        self.assertAlmostEqual(m["gross_profit_pct"], 14.0, places=4)
        self.assertAlmostEqual(m["gross_loss_pct"], 10.0, places=4)
        self.assertAlmostEqual(m["profit_factor"], 1.4, places=4)
        self.assertEqual(m["profit_factor_status"], "CALCULATED")
        # Median of [-5, -5, 4, 10] = (-5 + 4)/2 = -0.5
        self.assertAlmostEqual(m["median_net_return_pct"], -0.5, places=4)
        self.assertAlmostEqual(m["avg_winning_trade_pct"], 7.0, places=4)
        self.assertAlmostEqual(m["avg_losing_trade_pct"], -5.0, places=4)
        self.assertAlmostEqual(m["largest_winning_trade_pct"], 10.0, places=4)
        self.assertAlmostEqual(m["largest_losing_trade_pct"], -5.0, places=4)
        # Peak after +10% is 1.10; after two -5% trades: 1.10 * 0.95 * 0.95 = 0.99275
        # DD = (1.10 - 0.99275) / 1.10 = 9.75%
        self.assertAlmostEqual(m["max_drawdown_pct"], 9.75, places=4)
        self.assertEqual(m["max_consecutive_losses"], 2)

    def test_04_zero_return_and_empty_trades(self) -> None:
        m_zero = compute_trade_performance_metrics(_trades([0.0, 0.0]))
        self.assertEqual(m_zero["flat_count"], 2)
        self.assertIsNone(m_zero["profit_factor"])
        self.assertEqual(m_zero["profit_factor_status"], "UNAVAILABLE_NO_PROFIT_OR_LOSS")
        self.assertEqual(m_zero["max_drawdown_pct"], 0.0)

        m_empty = compute_trade_performance_metrics([])
        self.assertEqual(m_empty["count"], 0)
        self.assertIsNone(m_empty["profit_factor"])
        self.assertEqual(m_empty["profit_factor_status"], "UNAVAILABLE_NO_TRADES")
        self.assertIsNone(m_empty["max_drawdown_pct"])

    def test_05_walkforward_leakage_prevention_cost_and_insufficient_history(self) -> None:
        from backend.app.core.market_scanner import _load_nse_eod_dataset

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_scanner_eod_archive(root, num_sessions=60)
            loaded = _load_nse_eod_dataset(root)

            wf = run_scanner_walkforward_evaluation(
                session_dates=loaded["session_dates"],
                bars_by_isin_date=loaded["bars_by_isin_date"],
                indices_by_name_date=loaded["indices_by_name_date"],
                delivery_records=loaded["delivery_records"],
                holding_sessions=5,
                round_trip_cost_bps=20.0,
            )
            self.assertIn(wf["status"], {"AVAILABLE", "NO_QUALIFYING_TRADES"})
            if wf["status"] == "AVAILABLE":
                self.assertIn("profit_factor", wf["overall_descriptive"])
                self.assertIn("max_drawdown_pct", wf["overall_descriptive"])
                self.assertIn("profit_factor", wf["chronological_first_half"])
                self.assertIn("max_drawdown_pct", wf["chronological_second_half_oos"])
                # Gross - Net == 0.20% (20 bps)
                ov = wf["overall_descriptive"]
                self.assertAlmostEqual(ov["avg_gross_return_pct"] - ov["avg_net_return_pct"], 0.20, places=3)

                # First half + second half counts equal resolved_trades
                self.assertEqual(
                    wf["chronological_first_half"]["count"] + wf["chronological_second_half_oos"]["count"],
                    wf["resolved_trades"],
                )

                # Leakage check: mutating future sessions (last 2 bars) must not alter first-half metrics
                mutated_bars = {
                    isin: {
                        dt: ({**bar, "close": float(bar["close"]) * 1.05, "high": float(bar["high"]) * 1.05} if dt >= dates[-2] else bar)
                        for dt, bar in bmap.items()
                    }
                    for isin, bmap in loaded["bars_by_isin_date"].items()
                }
                wf_mut = run_scanner_walkforward_evaluation(
                    session_dates=loaded["session_dates"],
                    bars_by_isin_date=mutated_bars,
                    indices_by_name_date=loaded["indices_by_name_date"],
                    delivery_records=loaded["delivery_records"],
                    holding_sessions=5,
                    round_trip_cost_bps=20.0,
                )
                self.assertEqual(wf_mut["status"], "AVAILABLE")
                self.assertEqual(
                    wf_mut["chronological_first_half"],
                    wf["chronological_first_half"],
                )

            # Insufficient history
            short_wf = run_scanner_walkforward_evaluation(
                session_dates=dates[:12],
                bars_by_isin_date=loaded["bars_by_isin_date"],
                indices_by_name_date=loaded["indices_by_name_date"],
            )
            self.assertEqual(short_wf["validation_state"], "INSUFFICIENT_HISTORY")

    def test_06_frontend_validation_bar_tokens(self) -> None:
        html = Path("frontend/index.html").read_text(encoding="utf-8")
        for tok in (
            "Completed Trades:",
            "Winning Trades:",
            "Avg Return After Costs:",
            "Profit Factor:",
            "Max Historical Drawdown:",
            "Out-of-Sample (2nd Half):",
            "Win rate is not the same as profitability.",
            "Historical performance does not guarantee future results.",
        ):
            self.assertIn(tok, html)


if __name__ == "__main__":
    unittest.main()
