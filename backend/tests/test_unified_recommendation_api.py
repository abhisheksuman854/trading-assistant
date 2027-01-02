"""Integration tests for Phase 2J unified recommendation API payload."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.core.equity_recommendations import evaluate_nse_equity_recommendations


class TestUnifiedRecommendationApi(unittest.TestCase):
    def test_available_payload_includes_scenario_capabilities_and_multi_horizon(self) -> None:
        fake_scan = {
            "status": "AVAILABLE",
            "session_date": "2027-01-01",
            "freshness_status": "HISTORICAL_EOD",
            "data_source": "PUBLIC_NSE_EOD",
            "market_overview": {
                "regime": {"regime": "DOWNTREND"},
                "coverage": {"session_count": 38, "latest_session": "2027-01-01"},
            },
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
                    "symbol": "UNI1",
                    "isin": "INE100A01011",
                    "exchange": "NSE",
                    "observation_date": "2027-01-01",
                    "data_source": "PUBLIC_NSE_EOD",
                    "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
                    "last_price": 200.0,
                    "turnover_cr": 15.0,
                    "sma_20": 190.0,
                    "prior_20d_closing_high": 198.0,
                    "relative_strength": {"vs_nifty_20d_pct": -3.0},
                    "volume_confirmation": {"volume_ratio_20d": 1.5},
                    "delivery_participation": {"delivery_pct": 50.0},
                    "risk_flags": [],
                    "missing_data_flags": [],
                    "evidence_completeness_pct": 90.0,
                }
            ],
            "early_strength_candidates": [],
            "failure_risk_candidates": [],
            "weak_or_deteriorating_candidates": [],
            "rejected_candidates": [],
        }
        with patch("backend.app.core.equity_recommendations.scan_public_nse_eod", return_value=fake_scan):
            payload = evaluate_nse_equity_recommendations(Path("/nonexistent"), archive_source="candidate_34")

        self.assertEqual(payload["decision_counts"]["BUY"], 0)
        self.assertEqual(payload["decision_counts"]["WATCH"], 1)
        self.assertFalse(payload["order_execution_enabled"])

        ms = payload["market_scenario"]
        self.assertEqual(ms["scenario_regime"], "DOWNTREND")
        self.assertFalse(ms["is_live"])
        self.assertEqual(ms["strategies"]["futures"]["status"], "DERIVATIVES_DATA_UNAVAILABLE")
        self.assertEqual(ms["strategies"]["options"]["status"], "DERIVATIVES_DATA_UNAVAILABLE")
        self.assertFalse(ms["strategies"]["bearish_cash"]["production_enabled"])
        self.assertFalse(ms["strategies"]["sideways_cash"]["production_enabled"])

        hc = payload["horizon_capabilities"]
        self.assertEqual(hc["INTRADAY"]["status"], "UNAVAILABLE")
        self.assertEqual(hc["SWING"]["status"], "PARTIALLY_AVAILABLE")
        self.assertEqual(hc["POSITIONAL"]["status"], "INSUFFICIENT_HISTORY")

        watch = payload["watch_candidates"][0]
        mh = watch["multi_horizon"]["horizons"]
        self.assertEqual(mh["SWING_LONG"]["direction"], "NO_TRADE")
        self.assertEqual(mh["SWING_SHORT"]["production_decision"], "NO_TRADE")
        self.assertEqual(mh["SWING_SHORT"]["research_status"], "SHORT_RESEARCH_ONLY")
        self.assertEqual(mh["INTRADAY"]["data_freshness"], "UNAVAILABLE")
        self.assertEqual(mh["POSITIONAL"]["validation_status"], "INSUFFICIENT_HISTORY")
        self.assertIsNone(mh["SWING_LONG"]["risk_reward_ratio"])

    def test_unavailable_scan_returns_explicit_unavailable_scenario(self) -> None:
        with patch(
            "backend.app.core.equity_recommendations.scan_public_nse_eod",
            return_value={"status": "UNAVAILABLE"},
        ):
            payload = evaluate_nse_equity_recommendations(Path("/nonexistent"), archive_source="candidate_34")

        self.assertEqual(payload["status"], "UNAVAILABLE")
        self.assertEqual(payload["market_scenario"]["scenario_regime"], "UNAVAILABLE")
        self.assertEqual(payload["horizon_capabilities"]["INTRADAY"]["status"], "UNAVAILABLE")
        self.assertEqual(payload["horizon_capabilities"]["POSITIONAL"]["status"], "INSUFFICIENT_HISTORY")


if __name__ == "__main__":
    unittest.main()
