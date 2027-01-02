"""Deterministic tests for Phase 2E regime consistency & SIDEWAYS counterfactual shadow."""

from __future__ import annotations

import unittest

from backend.app.core.equity_recommendations import _build_equity_ranking, classify_equity_candidate
from backend.app.core.opportunity_ranking import score_opportunity
from backend.app.core.shadow_validation import evaluate_sideways_counterfactual_shadow


def _confirmed_breakout_cand(rs_20d: float = 8.0, deliv_pct: float = 55.0, vol_ratio: float = 1.6):
    return {
        "symbol": "SIDECO",
        "isin": "INE222A01011",
        "exchange": "NSE",
        "observation_date": "2027-01-01",
        "data_source": "PUBLIC_NSE_EOD",
        "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
        "last_price": 120.0,
        "turnover_cr": 15.0,
        "sma_20": 110.0,
        "prior_20d_closing_high": 118.0,
        "relative_strength": {"vs_nifty_20d_pct": rs_20d, "vs_nifty_5d_pct": 2.0},
        "volume_confirmation": {"volume_ratio_20d": vol_ratio},
        "delivery_participation": {"delivery_pct": deliv_pct},
        "risk_flags": [],
        "missing_data_flags": [],
        "evidence_completeness_pct": 90.0,
    }


class TestRegimeConsistencyAndSidewaysShadow(unittest.TestCase):
    def test_opportunity_ranking_canonical_regime_scores(self) -> None:
        expected = {
            "UPTREND": 100.0,
            "SIDEWAYS": 60.0,
            "DOWNTREND": 20.0,
            "TRANSITION": 0.0,
            "INSUFFICIENT_PIVOTS": 0.0,
            "UNAVAILABLE": 0.0,
        }
        for regime, expected_score in expected.items():
            assessment = {
                "symbol": "REG",
                "lifecycle_state": "DEVELOPING",
                "data_freshness": "HISTORICAL_EOD",
                "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
                "market_regime": regime,
                "risk_flags": [],
                "indicator_evidence": {"rs_vs_nifty_20d_pct": 5.0, "volume_ratio_vs_20d": 1.5},
            }
            res = score_opportunity(assessment)
            self.assertEqual(res["factor_breakdown"]["market_regime"], expected_score, regime)

    def test_equity_ranking_sideways_preserves_60(self) -> None:
        r_sw = _build_equity_ranking(_confirmed_breakout_cand(), regime="SIDEWAYS", freshness="HISTORICAL_EOD")
        r_tr = _build_equity_ranking(_confirmed_breakout_cand(), regime="TRANSITION", freshness="HISTORICAL_EOD")
        r_up = _build_equity_ranking(_confirmed_breakout_cand(), regime="UPTREND", freshness="HISTORICAL_EOD")
        self.assertEqual(r_up["regime_alignment"], 90.0)
        self.assertEqual(r_sw["regime_alignment"], 60.0)
        self.assertEqual(r_tr["regime_alignment"], 0.0)

    def test_production_buy_safety_sideways_never_becomes_buy(self) -> None:
        cand = _confirmed_breakout_cand(rs_20d=12.0, deliv_pct=65.0, vol_ratio=2.0)
        sw_cls = classify_equity_candidate(cand, market_regime="SIDEWAYS", freshness_status="HISTORICAL_EOD")
        up_cls = classify_equity_candidate(cand, market_regime="UPTREND", freshness_status="HISTORICAL_EOD")
        self.assertEqual(sw_cls["decision"], "WATCH")
        self.assertEqual(up_cls["decision"], "BUY")

    def test_sideways_counterfactual_shadow_filters_and_labels(self) -> None:
        pool = [
            {
                "symbol": "PASS1",
                "isin": "I1",
                "signal_date": "2026-12-10",
                "entry_date": "2026-12-11",
                "exit_date": "2026-12-14",
                "market_regime": "SIDEWAYS",
                "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
                "risk_flags": [],
                "rs_20d": 6.0,
                "delivery_pct": 50.0,
                "gross_return_pct": 3.0,
                "net_return_pct": 2.8,
                "resolved": True,
            },
            {
                "symbol": "LOWDELIV",
                "isin": "I2",
                "signal_date": "2026-12-10",
                "market_regime": "SIDEWAYS",
                "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
                "risk_flags": [],
                "rs_20d": 6.0,
                "delivery_pct": 30.0,  # filtered out
                "resolved": True,
            },
            {
                "symbol": "UNRES1",
                "isin": "I3",
                "signal_date": "2026-12-11",
                "market_regime": "SIDEWAYS",
                "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
                "risk_flags": [],
                "rs_20d": 7.0,
                "delivery_pct": 55.0,
                "resolved": False,
            },
        ]
        dates = ["2026-12-11", "2026-12-14"]
        bars = {
            "I1": {
                "2026-12-11": {"open": 100.0, "close": 102.0},
                "2026-12-14": {"open": 102.0, "close": 103.0},
            }
        }
        out = evaluate_sideways_counterfactual_shadow(pool, dates, bars, round_trip_cost_bps=20.0)
        self.assertEqual(out["shadow_label"], "SIDEWAYS_COUNTERFACTUAL_SHADOW")
        self.assertFalse(out["is_actual_buy_trade"])
        self.assertEqual(out["disclaimer"], "SHADOW ONLY — NOT A LIVE BUY SIGNAL")
        self.assertEqual(out["status"], "AVAILABLE")
        self.assertEqual(out["total_sideways_candidates_evaluated"], 3)
        self.assertEqual(out["hypothetical_signals"], 2)
        self.assertEqual(out["resolved_signals"], 1)
        self.assertEqual(out["unresolved_signals"], 1)
        self.assertEqual(out["win_rate_pct"], 100.0)
        self.assertEqual(out["avg_net_return_pct"], 2.8)

    def test_sideways_counterfactual_shadow_empty_returns_insufficient_history(self) -> None:
        out = evaluate_sideways_counterfactual_shadow([], [], {})
        self.assertEqual(out["status"], "INSUFFICIENT_HISTORY")
        self.assertIsNone(out["avg_net_return_pct"])
        self.assertFalse(out["is_actual_buy_trade"])


if __name__ == "__main__":
    unittest.main()
