"""Deterministic tests for Phase 2D-B decision-cohort & portfolio shadow validation."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from backend.app.core.market_scanner import run_scanner_walkforward_evaluation
from backend.app.core.shadow_validation import (
    compute_decision_cohort_diagnostics,
    compute_same_symbol_overlap_diagnostics,
    simulate_daily_equal_weight_portfolio,
)


class TestShadowValidation(unittest.TestCase):
    def test_cohort_separation_and_zero_buy_status(self) -> None:
        resolved = [
            {
                "symbol": "AAA",
                "signal_date": "2026-12-10",
                "decision": "WATCH",
                "gross_return_pct": 2.0,
                "net_return_pct": 1.8,
            },
            {
                "symbol": "BBB",
                "signal_date": "2026-12-10",
                "decision": "NO_TRADE",
                "gross_return_pct": -1.0,
                "net_return_pct": -1.2,
            },
        ]
        unresolved = [
            {
                "symbol": "CCC",
                "signal_date": "2026-12-11",
                "decision": "WATCH",
                "reason": "MISSING_OR_INVALID_ENTRY_EXIT_BAR",
            }
        ]
        out = compute_decision_cohort_diagnostics(resolved, unresolved)
        self.assertEqual(out["buy_history_status"], "INSUFFICIENT_BUY_HISTORY")
        self.assertFalse(out["substitutes_watch_for_buy"])
        self.assertEqual(out["cohorts"]["BUY"]["resolved_signals"], 0)
        self.assertEqual(out["cohorts"]["BUY"]["status"], "INSUFFICIENT_BUY_HISTORY")
        self.assertEqual(out["cohorts"]["WATCH"]["resolved_signals"], 1)
        self.assertEqual(out["cohorts"]["WATCH"]["unresolved_signals"], 1)
        self.assertEqual(out["cohorts"]["WATCH"]["total_signals"], 2)
        self.assertEqual(out["cohorts"]["NO_TRADE"]["resolved_signals"], 1)
        self.assertEqual(out["cohorts"]["INSUFFICIENT_HISTORY"]["resolved_signals"], 0)
        self.assertEqual(out["cohorts"]["UNAVAILABLE"]["resolved_signals"], 0)
        self.assertEqual(out["unresolved_reasons"]["MISSING_OR_INVALID_ENTRY_EXIT_BAR"], 1)

    def test_cohort_buy_present_and_metrics(self) -> None:
        resolved = [
            {
                "symbol": "WIN1",
                "signal_date": "2026-12-10",
                "decision": "BUY",
                "gross_return_pct": 5.0,
                "net_return_pct": 4.8,
            },
            {
                "symbol": "LOSS1",
                "signal_date": "2026-12-11",
                "decision": "BUY",
                "gross_return_pct": -2.0,
                "net_return_pct": -2.2,
            },
        ]
        out = compute_decision_cohort_diagnostics(resolved, [])
        buy = out["cohorts"]["BUY"]
        self.assertEqual(buy["status"], "AVAILABLE")
        self.assertEqual(buy["resolved_signals"], 2)
        self.assertEqual(buy["win_rate_pct"], 50.0)
        self.assertEqual(buy["avg_gross_return_pct"], 1.5)
        self.assertEqual(buy["median_gross_return_pct"], 1.5)
        self.assertEqual(buy["avg_net_return_pct"], 1.3)
        self.assertEqual(buy["median_net_return_pct"], 1.3)
        self.assertEqual(buy["profit_factor"], round(4.8 / 2.2, 4))

    def test_same_symbol_overlap_diagnostics(self) -> None:
        trades = [
            {
                "symbol": "DUP",
                "signal_date": "2026-12-01",
                "entry_date": "2026-12-02",
                "exit_date": "2026-12-08",
                "net_return_pct": 3.0,
            },
            {
                "symbol": "DUP",
                "signal_date": "2026-12-02",
                "entry_date": "2026-12-03",
                "exit_date": "2026-12-09",
                "net_return_pct": -1.0,
            },
            {
                "symbol": "DUP",
                "signal_date": "2026-12-09",
                "entry_date": "2026-12-10",
                "exit_date": "2026-12-16",
                "net_return_pct": 2.0,
            },
            {
                "symbol": "SOLO",
                "signal_date": "2026-12-02",
                "entry_date": "2026-12-03",
                "exit_date": "2026-12-09",
                "net_return_pct": 1.0,
            },
        ]
        ov = compute_same_symbol_overlap_diagnostics(trades)
        self.assertEqual(ov["total_trade_windows"], 4)
        self.assertEqual(ov["unique_symbols"], 2)
        self.assertEqual(ov["symbols_with_repeated_entries_count"], 1)
        self.assertEqual(ov["overlapping_same_symbol_pairs_count"], 1)
        self.assertEqual(ov["max_concurrent_same_symbol_windows"], 2)
        dedup = ov["deduplicated_shadow_view"]
        self.assertEqual(dedup["trade_count"], 3)
        self.assertEqual(dedup["dropped_overlapping_count"], 1)

    def test_portfolio_equal_weight_and_cost_applied_once(self) -> None:
        dates = ["2026-12-01", "2026-12-02", "2026-12-03"]
        bars = {
            "ISIN_A": {
                "2026-12-01": {"open": 100.0, "close": 110.0},
                "2026-12-02": {"open": 110.0, "close": 110.0},
                "2026-12-03": {"open": 110.0, "close": 110.0},
            }
        }
        trades = [
            {
                "isin": "ISIN_A",
                "symbol": "A",
                "entry_date": "2026-12-01",
                "exit_date": "2026-12-02",
            }
        ]
        sim = simulate_daily_equal_weight_portfolio(
            trades,
            dates,
            bars,
            round_trip_cost_bps=20.0,
            sequential_trade_max_drawdown_pct=50.0,
        )
        self.assertEqual(sim["status"], "AVAILABLE")
        self.assertEqual(sim["cost_applied_trade_count"], 1)
        self.assertEqual(sim["max_simultaneous_positions"], 1)
        self.assertEqual(sim["days_with_open_positions"], 2)
        self.assertEqual(sim["capital_assumption"], "NORMALIZED_UNIT_EQUITY_1.0_NO_CURRENCY_AMOUNT_INVENTED")
        # Day 1: +10.0%; Day 2: 0.0% - 0.20% = -0.20%; equity = 1.10 * 0.998 = 1.0978
        self.assertAlmostEqual(sim["ending_equity_multiple"], 1.0978, places=4)
        self.assertEqual(
            sim["baseline_comparison"]["label"],
            "TRADE_SEQUENCE_STATISTIC_NOT_PORTFOLIO_DRAWDOWN",
        )
        self.assertEqual(sim["baseline_comparison"]["sequential_trade_max_drawdown_pct"], 50.0)

    def test_portfolio_concurrent_positions_and_drawdown(self) -> None:
        dates = ["2026-12-01", "2026-12-02"]
        bars = {
            "A": {
                "2026-12-01": {"open": 100.0, "close": 110.0},  # +10%
                "2026-12-02": {"open": 110.0, "close": 99.0},   # -10% - 0.2%
            },
            "B": {
                "2026-12-01": {"open": 100.0, "close": 100.0},  # 0%
                "2026-12-02": {"open": 100.0, "close": 100.0},  # 0% - 0.2%
            },
        }
        trades = [
            {"isin": "A", "symbol": "A", "entry_date": "2026-12-01", "exit_date": "2026-12-02"},
            {"isin": "B", "symbol": "B", "entry_date": "2026-12-01", "exit_date": "2026-12-02"},
        ]
        sim = simulate_daily_equal_weight_portfolio(trades, dates, bars, round_trip_cost_bps=20.0)
        self.assertEqual(sim["max_simultaneous_positions"], 2)
        self.assertEqual(sim["cost_applied_trade_count"], 2)
        # Day 1 avg: +5.0% -> equity 1.05; Day 2 avg: (-0.102 - 0.002)/2 = -5.2% -> equity 0.9954
        self.assertAlmostEqual(sim["ending_equity_multiple"], 0.9954, places=4)
        self.assertAlmostEqual(sim["max_drawdown_pct"], 5.2, places=2)

    def test_portfolio_missing_daily_prices_returns_not_available(self) -> None:
        dates = ["2026-12-01", "2026-12-02"]
        trades = [{"isin": "MISS", "symbol": "MISS", "entry_date": "2026-12-01", "exit_date": "2026-12-02"}]
        sim = simulate_daily_equal_weight_portfolio(trades, dates, {"MISS": {}}, round_trip_cost_bps=20.0)
        self.assertEqual(sim["status"], "NOT_AVAILABLE")
        self.assertGreater(sim["missing_price_marks"], 0)

    def test_walkforward_integrates_cohorts_overlap_and_portfolio_causally(self) -> None:
        dates = [f"2026-11-{d:02d}" for d in range(1, 31)] + ["2026-12-01", "2026-12-02"]
        bars_by_isin_date = {"INE000A01011": {}}
        indices_by_name_date = {"Nifty 50": {}}
        for idx, dt in enumerate(dates):
            px = 100.0 + idx
            bars_by_isin_date["INE000A01011"][dt] = {
                "symbol": "TESTWF",
                "isin": "INE000A01011",
                "open": px,
                "high": px + 1.0,
                "low": px - 1.0,
                "close": px + 0.5,
                "prev_close": px - 0.5,
                "volume": 200000,
                "turnover": 50_000_000.0,
            }
            indices_by_name_date["Nifty 50"][dt] = {
                "open": 20000.0 + idx,
                "high": 20050.0 + idx,
                "low": 19950.0 + idx,
                "close": 20010.0 + idx,
            }

        def fake_eval_scan(**kwargs):
            sig_dt = kwargs["session_date"]
            hist = list(kwargs["session_dates"])
            self.assertEqual(hist[-1], sig_dt)
            return {
                "status": "AVAILABLE",
                "market_overview": {"regime": {"regime": "DOWNTREND"}},
                "breadth": {
                    "breadth_regime": "WEAK_RISK_OFF_BREADTH",
                    "pct_above_20_sma": 25.0,
                    "advance_decline_ratio": 0.9,
                },
                "candidates": [
                    {
                        "category": "CONFIRMED_BREAKOUT",
                        "isin": "INE000A01011",
                        "symbol": "TESTWF",
                        "overall_research_score": 80.0,
                        "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
                        "last_price": 120.0,
                        "turnover_cr": 10.0,
                        "relative_strength": {"vs_nifty_20d_pct": 5.0},
                        "volume": {"volume_ratio_20d": 1.5},
                        "delivery": {"delivery_pct": 50.0},
                        "risk_flags": [],
                        "missing_data_flags": [],
                    }
                ],
            }

        with patch("backend.app.core.market_scanner.evaluate_market_scan", side_effect=fake_eval_scan):
            wf = run_scanner_walkforward_evaluation(
                session_dates=dates,
                bars_by_isin_date=bars_by_isin_date,
                indices_by_name_date=indices_by_name_date,
                holding_sessions=5,
                round_trip_cost_bps=20.0,
            )

        self.assertEqual(wf["status"], "AVAILABLE")
        self.assertEqual(wf["decision_cohorts"]["buy_history_status"], "INSUFFICIENT_BUY_HISTORY")
        self.assertEqual(wf["decision_cohorts"]["cohorts"]["WATCH"]["resolved_signals"], wf["resolved_trades"])
        self.assertGreater(wf["same_symbol_overlap"]["overlapping_same_symbol_pairs_count"], 0)
        self.assertEqual(wf["portfolio_simulation"]["status"], "AVAILABLE")
        self.assertEqual(wf["portfolio_simulation"]["cost_applied_trade_count"], wf["resolved_trades"])


if __name__ == "__main__":
    unittest.main()
