"""Deterministic tests for Phase 2C-B market context integration.

Verifies:
- Additive market_context schema and explicit UNAVAILABLE handling.
- Delivery quality visibility without modifying ranking scores or weights.
- Causal entry-time market context diagnostics in walk-forward evaluation.
- Existing BUY/WATCH/NO_TRADE decisions remain unchanged.
- No fabricated stock-sector membership.
"""

from __future__ import annotations

import copy
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.core.equity_recommendations import (
    _build_market_context,
    classify_equity_candidate,
    evaluate_nse_equity_recommendations,
)
from backend.app.core.market_scanner import run_scanner_walkforward_evaluation
from backend.app.core.opportunity_ranking import score_opportunity


def _base_assessment(delivery_pct):
    return {
        "symbol": "TESTCO",
        "isin": "INE000A01011",
        "lifecycle_state": "DEVELOPING",
        "data_freshness": "HISTORICAL_EOD",
        "data_source": "PUBLIC_NSE_EOD",
        "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
        "market_regime": "DOWNTREND",
        "risk_flags": [],
        "missing_evidence": [],
        "decision": "WATCH",
        "decision_timing": {
            "primary_decision_state": "SETUP DEVELOPING",
            "swing": {"decision_state": "SETUP DEVELOPING"},
        },
        "setup_progression": {"progression_state": "UNCHANGED"},
        "structural_levels": {"last_eod_close": 105.0, "reference_20d_sma": 100.0},
        "indicator_evidence": {
            "rs_vs_nifty_20d_pct": 4.0,
            "volume_ratio_vs_20d": 1.5,
            "rsi_14": 60.0,
            "turnover_cr": 10.0,
            "delivery_pct": delivery_pct,
        },
    }


class TestMarketContextIntegration(unittest.TestCase):
    def test_market_context_weak_breadth_positive_ad_message(self) -> None:
        scan = {
            "status": "AVAILABLE",
            "session_date": "2027-01-01",
            "freshness_status": "HISTORICAL_EOD",
            "data_source": "PUBLIC_NSE_EOD",
            "breadth": {
                "breadth_regime": "WEAK_RISK_OFF_BREADTH",
                "pct_above_20_sma": 22.81,
                "advance_decline_ratio": 1.8207,
                "provenance": "CALCULATED",
            },
        }
        ctx = _build_market_context(scan, market_regime="DOWNTREND")
        self.assertEqual(ctx["market_regime"], "DOWNTREND")
        self.assertEqual(ctx["breadth_regime"], "WEAK_RISK_OFF_BREADTH")
        self.assertEqual(ctx["pct_above_20_sma"], 22.81)
        self.assertEqual(ctx["advance_decline_ratio"], 1.8207)
        self.assertEqual(ctx["provenance"], "CALCULATED")
        self.assertEqual(ctx["session_date"], "2027-01-01")
        self.assertEqual(ctx["data_status"], "HISTORICAL_EOD")
        self.assertIn("Market participation is weak despite positive daily advances", ctx["summary"])

    def test_market_context_missing_scan_fails_closed_to_unavailable(self) -> None:
        ctx = _build_market_context(None, market_regime="UNAVAILABLE")
        self.assertEqual(ctx["market_regime"], "UNAVAILABLE")
        self.assertEqual(ctx["breadth_regime"], "UNAVAILABLE")
        self.assertIsNone(ctx["pct_above_20_sma"])
        self.assertIsNone(ctx["advance_decline_ratio"])
        self.assertEqual(ctx["provenance"], "UNAVAILABLE")
        self.assertIsNone(ctx["session_date"])
        self.assertEqual(ctx["data_status"], "UNAVAILABLE")

    def test_delivery_quality_visibility_does_not_change_score_or_weights(self) -> None:
        r_missing = score_opportunity(_base_assessment(None))
        r_present = score_opportunity(_base_assessment(63.6))

        self.assertEqual(r_missing["ranking_score"], r_present["ranking_score"])
        self.assertEqual(r_missing["priority_group"], r_present["priority_group"])

        self.assertIsNone(r_missing["factor_breakdown"]["delivery_pct"])
        self.assertEqual(r_missing["factor_breakdown"]["delivery_status"], "UNAVAILABLE")
        self.assertIn("UNAVAILABLE", r_missing["ranking_explanation"])

        self.assertEqual(r_present["factor_breakdown"]["delivery_pct"], 63.6)
        self.assertEqual(r_present["factor_breakdown"]["delivery_status"], "AVAILABLE")
        self.assertIn("63.6%", r_present["ranking_explanation"])

    def test_delivery_insufficient_history_distinct_from_unavailable(self) -> None:
        a = _base_assessment(None)
        a["lifecycle_state"] = "INSUFFICIENT_DATA"
        a["decision"] = "INSUFFICIENT_HISTORY"
        res = score_opportunity(a)
        self.assertIsNone(res["factor_breakdown"]["delivery_pct"])
        self.assertEqual(res["factor_breakdown"]["delivery_status"], "INSUFFICIENT_HISTORY")
        self.assertIn("INSUFFICIENT_HISTORY", res["ranking_explanation"])

    def test_evaluate_recommendations_additive_context_and_no_invented_sector(self) -> None:
        fake_scan = {
            "status": "AVAILABLE",
            "session_date": "2027-01-01",
            "freshness_status": "HISTORICAL_EOD",
            "data_source": "PUBLIC_NSE_EOD",
            "market_overview": {"regime": {"regime": "DOWNTREND"}},
            "breadth": {
                "breadth_regime": "WEAK_RISK_OFF_BREADTH",
                "pct_above_20_sma": 22.81,
                "advance_decline_ratio": 1.8207,
                "provenance": "CALCULATED",
            },
            "summary_counts": {
                "total_instruments": 1,
                "eligible_evaluated": 1,
                "confirmed_breakouts": 1,
                "approaching_breakouts": 0,
                "rejected_or_insufficient": 0,
            },
            "candidates": [
                {
                    "symbol": "ACME",
                    "isin": "INE111A01011",
                    "exchange": "NSE",
                    "sector": None,
                    "observation_date": "2027-01-01",
                    "data_source": "PUBLIC_NSE_EOD",
                    "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
                    "last_price": 200.0,
                    "turnover_cr": 15.0,
                    "sma_20": 190.0,
                    "prior_20d_closing_high": 198.0,
                    "relative_strength": {"vs_nifty_20d_pct": 3.0, "vs_nifty_5d_pct": 1.0},
                    "volume": {"volume_ratio_20d": 1.6},
                    "delivery": {"delivery_pct": None},
                    "risk_flags": [],
                    "missing_data_flags": [],
                    "evidence_completeness_pct": 85.0,
                }
            ],
            "early_strength_candidates": [],
            "failure_risk_candidates": [],
            "weak_or_deteriorating_candidates": [],
            "rejected_candidates": [],
        }
        with patch(
            "backend.app.core.equity_recommendations.scan_public_nse_eod",
            return_value=fake_scan,
        ):
            payload = evaluate_nse_equity_recommendations(Path("/nonexistent"), archive_source="candidate_34")

        self.assertEqual(payload["status"], "AVAILABLE")
        self.assertEqual(payload["market_regime"], "DOWNTREND")
        self.assertIn("market_context", payload)
        self.assertEqual(payload["market_context"]["breadth_regime"], "WEAK_RISK_OFF_BREADTH")
        self.assertEqual(payload["decision_counts"]["BUY"], 0)
        self.assertEqual(payload["decision_counts"]["WATCH"], 1)
        watch = payload["watch_candidates"][0]
        self.assertEqual(watch["decision"], "WATCH")
        self.assertEqual(watch["decision_reason_code"], "DOWNTREND_REGIME_HOLD")
        self.assertIsNone(watch["sector"])
        self.assertIsNone(watch["opportunity_ranking"]["factor_breakdown"]["delivery_pct"])
        self.assertEqual(watch["opportunity_ranking"]["factor_breakdown"]["delivery_status"], "UNAVAILABLE")

        direct = classify_equity_candidate(
            copy.deepcopy(fake_scan["candidates"][0]),
            market_regime="DOWNTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(watch["decision"], direct["decision"])

    def test_walkforward_records_causal_entry_time_context(self) -> None:
        # Build 30 deterministic sessions so min_needed (21 + 5 + 5 = 31) is satisfied with 32 sessions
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

        seen_calls: list[str] = []

        def fake_eval_scan(**kwargs):
            sig_dt = kwargs["session_date"]
            hist_dates = list(kwargs["session_dates"])
            # Strictly causal assertion: no session after sig_dt may ever be passed
            self.assertEqual(hist_dates[-1], sig_dt)
            self.assertTrue(all(d <= sig_dt for d in hist_dates))
            seen_calls.append(sig_dt)
            return {
                "status": "AVAILABLE",
                "market_overview": {"regime": {"regime": "UPTREND"}},
                "breadth": {
                    "breadth_regime": "STRONG_CONSTRUCTIVE_BREADTH",
                    "pct_above_20_sma": 65.0,
                    "advance_decline_ratio": 1.5,
                },
                "candidates": [
                    {
                        "category": "CONFIRMED_BREAKOUT",
                        "isin": "INE000A01011",
                        "symbol": "TESTWF",
                        "overall_research_score": 80.0,
                    }
                ],
            }

        with patch(
            "backend.app.core.market_scanner.evaluate_market_scan",
            side_effect=fake_eval_scan,
        ):
            res = run_scanner_walkforward_evaluation(
                session_dates=dates,
                bars_by_isin_date=bars_by_isin_date,
                indices_by_name_date=indices_by_name_date,
                holding_sessions=5,
                round_trip_cost_bps=20.0,
            )

        self.assertEqual(res["status"], "AVAILABLE")
        self.assertGreater(len(seen_calls), 0)
        self.assertIn("context_diagnostics", res)
        cd = res["context_diagnostics"]
        self.assertEqual(cd["methodology"], "ENTRY_TIME_CAUSAL_MARKET_SCAN_ONLY")
        self.assertIn("UPTREND", cd["by_market_regime"])
        self.assertIn("STRONG_CONSTRUCTIVE_BREADTH", cd["by_breadth_regime"])
        self.assertEqual(len(cd["trade_context_records"]), res["resolved_trades"])
        rec = cd["trade_context_records"][0]
        self.assertEqual(rec["market_regime"], "UPTREND")
        self.assertEqual(rec["breadth_regime"], "STRONG_CONSTRUCTIVE_BREADTH")
        self.assertEqual(rec["pct_above_20_sma"], 65.0)
        self.assertEqual(rec["advance_decline_ratio"], 1.5)


if __name__ == "__main__":
    unittest.main()
