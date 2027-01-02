from __future__ import annotations

import unittest

from backend.app.core.equity_recommendations import classify_equity_candidate
from backend.app.core.market_scanner import run_scanner_walkforward_evaluation


def _bar(close: float, open_px: float | None = None, volume: float = 100000.0) -> dict:
    o = close if open_px is None else open_px
    h = max(o, close) * 1.01
    l = min(o, close) * 0.99
    return {
        "open": o,
        "high": h,
        "low": l,
        "close": close,
        "volume": volume,
        "turnover": close * volume,
        "series": "EQ",
    }


def _make_synthetic_archive(num_days: int = 32, *, future_spike: bool = False) -> tuple[list[str], dict, dict]:
    dates = [f"2026-11-{i + 1:02d}" for i in range(min(num_days, 30))]
    if num_days > 30:
        dates += [f"2026-12-{i + 1:02d}" for i in range(num_days - 30)]

    # Build a steadily rising NIFTY 50 benchmark
    idx_map = {}
    for i, d in enumerate(dates):
        idx_map[d] = _bar(24000.0 + i * 20.0, 23990.0 + i * 20.0, volume=1.0)

    # Stock INE0001 breaks out on day 20 (0-indexed)
    bmap = {}
    for i, d in enumerate(dates):
        if i < 20:
            px = 100.0 + (i % 3) * 0.5
        elif i == 20:
            px = 110.0  # breakout
        else:
            px = 112.0 + (i - 20) * 1.5
            if future_spike and i >= 24:
                px = 200.0
        bmap[d] = _bar(px, px - 0.5, volume=500000.0 if i == 20 else 100000.0)

    return dates, {"INE0001": bmap}, {"Nifty 50": idx_map}


class TestSwingLongHistoricalValidation(unittest.TestCase):
    def test_insufficient_history_returns_explicit_state(self) -> None:
        dates, bars, indices = _make_synthetic_archive(num_days=15)
        wf = run_scanner_walkforward_evaluation(
            session_dates=dates,
            bars_by_isin_date=bars,
            indices_by_name_date=indices,
            holding_sessions=5,
            round_trip_cost_bps=20.0,
        )
        self.assertEqual(wf["status"], "UNAVAILABLE")
        self.assertEqual(wf["validation_state"], "INSUFFICIENT_HISTORY")
        self.assertEqual(wf["total_signals"], 0)
        self.assertEqual(wf["resolved_trades"], 0)

    def test_no_lookahead_bias_on_signal_count_and_decisions(self) -> None:
        dates, bars_a, indices = _make_synthetic_archive(num_days=32, future_spike=False)
        _, bars_b, _ = _make_synthetic_archive(num_days=32, future_spike=True)
        wf_a = run_scanner_walkforward_evaluation(
            session_dates=dates,
            bars_by_isin_date=bars_a,
            indices_by_name_date=indices,
            holding_sessions=5,
            round_trip_cost_bps=20.0,
            min_turnover_cr=0.0,
        )
        wf_b = run_scanner_walkforward_evaluation(
            session_dates=dates,
            bars_by_isin_date=bars_b,
            indices_by_name_date=indices,
            holding_sessions=5,
            round_trip_cost_bps=20.0,
            min_turnover_cr=0.0,
        )
        # Future price spike after entry must never alter historical signal count
        self.assertEqual(wf_a["total_signals"], wf_b["total_signals"])
        self.assertEqual(wf_a["resolved_trades"], wf_b["resolved_trades"])
        self.assertEqual(
            wf_a["decision_cohorts"]["cohorts"]["BUY"]["total_signals"],
            wf_b["decision_cohorts"]["cohorts"]["BUY"]["total_signals"],
        )

    def test_zero_buy_cohort_reports_insufficient_buy_history_never_substitutes_watch(self) -> None:
        dates, bars, indices = _make_synthetic_archive(num_days=32)
        wf = run_scanner_walkforward_evaluation(
            session_dates=dates,
            bars_by_isin_date=bars,
            indices_by_name_date=indices,
            holding_sessions=5,
            round_trip_cost_bps=20.0,
            min_turnover_cr=0.0,
        )
        if wf["decision_cohorts"]["cohorts"]["BUY"]["resolved_signals"] == 0:
            self.assertEqual(wf["decision_cohorts"]["buy_history_status"], "INSUFFICIENT_BUY_HISTORY")
            self.assertFalse(wf["decision_cohorts"]["substitutes_watch_for_buy"])
            self.assertIsNone(wf["decision_cohorts"]["cohorts"]["BUY"]["win_rate_pct"])

    def test_cost_sensitivity_never_conflates_gross_and_net(self) -> None:
        dates, bars, indices = _make_synthetic_archive(num_days=32)
        wf_gross = run_scanner_walkforward_evaluation(
            session_dates=dates,
            bars_by_isin_date=bars,
            indices_by_name_date=indices,
            holding_sessions=5,
            round_trip_cost_bps=0.0,
            min_turnover_cr=0.0,
        )
        wf_net = run_scanner_walkforward_evaluation(
            session_dates=dates,
            bars_by_isin_date=bars,
            indices_by_name_date=indices,
            holding_sessions=5,
            round_trip_cost_bps=20.0,
            min_turnover_cr=0.0,
        )
        if wf_gross.get("resolved_trades", 0) > 0:
            g = wf_gross["overall_descriptive"]["avg_net_return_pct"]
            n = wf_net["overall_descriptive"]["avg_net_return_pct"]
            self.assertAlmostEqual(g - n, 0.20, places=3)

    def test_downtrend_blocks_buy_in_point_in_time_classification(self) -> None:
        cand = {
            "symbol": "BREAKOUTCO",
            "isin": "INE999B01011",
            "last_price": 200.0,
            "sma_20": 180.0,
            "prior_20d_closing_high": 195.0,
            "turnover_cr": 20.0,
            "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
            "relative_strength": {"vs_nifty_20d_pct": 15.0},
            "volume_confirmation": {"volume_ratio_20d": 2.0},
            "delivery_participation": {"delivery_pct": 55.0},
            "risk_flags": [],
            "missing_data_flags": [],
            "qualification_reasons": [],
            "rejection_reasons": [],
        }
        res = classify_equity_candidate(cand, market_regime="DOWNTREND", freshness_status="HISTORICAL_EOD")
        self.assertEqual(res["decision"], "WATCH")
        self.assertEqual(res["decision_reason_code"], "DOWNTREND_REGIME_HOLD")

    def test_regime_and_breadth_dimensions_reconcile_without_duplicates(self) -> None:
        dates, bars, indices = _make_synthetic_archive(num_days=32)
        wf = run_scanner_walkforward_evaluation(
            session_dates=dates,
            bars_by_isin_date=bars,
            indices_by_name_date=indices,
            holding_sessions=5,
            round_trip_cost_bps=20.0,
            min_turnover_cr=0.0,
        )
        tcr = (wf.get("context_diagnostics") or {}).get("trade_context_records") or []
        keys = [(r["signal_date"], r["symbol"]) for r in tcr]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(tcr), wf.get("resolved_trades", 0))

    def test_portfolio_mtm_unconstrained_and_reproducible_drawdown(self) -> None:
        from backend.app.core.shadow_validation import simulate_daily_equal_weight_portfolio

        dates = ["2026-12-01", "2026-12-02", "2026-12-03"]
        bars = {
            "INE0001": {
                "2026-12-01": _bar(100.0, open_px=100.0),
                "2026-12-02": _bar(95.0, open_px=100.0),
                "2026-12-03": _bar(98.0, open_px=95.0),
            }
        }
        trades = [
            {
                "isin": "INE0001",
                "symbol": "TEST",
                "signal_date": "2026-11-30",
                "entry_date": "2026-12-01",
                "exit_date": "2026-12-03",
                "net_return_pct": -2.2,
            }
        ]
        sim = simulate_daily_equal_weight_portfolio(trades, dates, bars, round_trip_cost_bps=20.0)
        self.assertEqual(sim["status"], "AVAILABLE")
        self.assertIsNone(sim["position_slot_limit"])
        self.assertEqual(sim["max_simultaneous_positions"], 1)
        # Day 1: 0% (1.0), Day 2: -5% (0.95 -> DD 5.0%), Day 3: +3.1579% - 0.2% cost (~0.9781)
        self.assertAlmostEqual(sim["max_drawdown_pct"], 5.0, places=2)

    def test_strict_calendar_walkforward_split_has_zero_date_overlap(self) -> None:
        dates, bars, indices = _make_synthetic_archive(num_days=34)
        wf = run_scanner_walkforward_evaluation(
            session_dates=dates,
            bars_by_isin_date=bars,
            indices_by_name_date=indices,
            holding_sessions=5,
            round_trip_cost_bps=20.0,
            min_turnover_cr=0.0,
        )
        if wf.get("status") != "AVAILABLE":
            return
        meta = wf["walkforward_split_metadata"]
        self.assertEqual(meta["split_method"], "STRICT_UNIQUE_SIGNAL_DATE_BOUNDARY")
        self.assertEqual(meta["signal_date_overlap_count"], 0)
        fh = meta["first_half"]
        sh = meta["second_half_oos"]
        if fh["end_signal_date"] and sh["start_signal_date"]:
            self.assertLess(fh["end_signal_date"], sh["start_signal_date"])
        self.assertEqual(fh["resolved_trades"] + sh["resolved_trades"], wf["resolved_trades"])
        self.assertEqual(
            wf["chronological_first_half"]["count"] + wf["chronological_second_half_oos"]["count"],
            wf["overall_descriptive"]["count"],
        )


if __name__ == "__main__":
    unittest.main()
