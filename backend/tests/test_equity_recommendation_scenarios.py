"""Phase 1.5 — Deterministic Scenario Validation for Equity Recommendation Intelligence.

Isolated unit tests only: zero production archive, network, broker, or runtime_state dependencies.
Does not modify production logic; captures actual engine behavior faithfully across Scenarios A–H.
"""

from __future__ import annotations

import unittest

from backend.app.core.equity_recommendations import (
    EQUITY_STRATEGY_VERSION,
    classify_equity_candidate,
)


def _base_candidate(**overrides):
    cand = {
        "symbol": "TESTCO",
        "isin": "INE000A01011",
        "exchange": "NSE",
        "sector": "IT",
        "observation_date": "2026-12-31",
        "data_source": "PUBLIC_NSE_EOD",
        "last_price": 1050.0,
        "daily_change_pct": 2.1,
        "turnover_cr": 18.5,
        "sma_20": 1000.0,
        "prior_20d_closing_high": 1040.0,
        "above_20_sma": True,
        "category": "CONFIRMED_BREAKOUT",
        "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
        "relative_strength": {"vs_nifty_20d_pct": 4.5, "vs_nifty_5d_pct": 2.0},
        "volume_confirmation": {"volume_ratio_20d": 1.6},
        "delivery_participation": {"delivery_pct": 52.0},
        "evidence_completeness_pct": 95.0,
        "risk_penalty": 0.0,
        "risk_flags": [],
        "missing_data_flags": [],
        "qualification_reasons": ["Close above prior 20D closing high"],
        "rejection_reasons": [],
        "component_scores": {
            "trend_breakout_score": 82.0,
            "candle_quality_score": 78.0,
            "relative_strength_score": 75.0,
            "volume_confirmation_score": 80.0,
            "delivery_participation_score": 76.0,
        },
    }
    cand.update(overrides)
    return cand


def _assert_no_fabricated_trade_levels(test: unittest.TestCase, rec: dict) -> None:
    test.assertEqual(rec["strategy_version"], EQUITY_STRATEGY_VERSION)
    test.assertIsNone(rec["stop_loss_reference"])
    test.assertIsNone(rec["target_reference"])
    test.assertIsNone(rec["risk_reward_ratio"])
    test.assertIsNone(rec["ranking"]["calibrated_probability"])
    test.assertEqual(rec["ranking"]["probability_status"], "UNVALIDATED_NO_CALIBRATED_PROBABILITY")
    test.assertFalse(rec["order_execution_enabled"])
    test.assertEqual(rec["structural_levels"]["level_semantics"], "HISTORICAL_EOD_REFERENCE_ONLY_NOT_ORDER_PRICES")


class TestEquityRecommendationScenarios(unittest.TestCase):
    def test_scenario_a_strong_breakout_in_uptrend(self) -> None:
        rec = classify_equity_candidate(
            _base_candidate(),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(rec["decision"], "BUY")
        self.assertEqual(rec["data_freshness"], "HISTORICAL_EOD")
        self.assertIn("1040.00", rec["entry_condition"])
        self.assertIn("1000.00", rec["invalidation_condition"])
        self.assertIn("DOWNTREND", rec["invalidation_condition"])
        _assert_no_fabricated_trade_levels(self, rec)

    def test_scenario_b_breakout_without_volume_confirmation(self) -> None:
        rec = classify_equity_candidate(
            _base_candidate(volume_confirmation={"volume_ratio_20d": 0.85}),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
        )
        # Below 1.20x threshold in UPTREND -> held as WATCH with distinct reason code
        self.assertEqual(rec["decision"], "WATCH")
        self.assertEqual(rec["decision_reason_code"], "VOLUME_CONFIRMATION_BELOW_THRESHOLD")
        self.assertEqual(rec["explanation"], "Volume confirmation is below the required 1.2x level.")
        self.assertIn("1.20x", rec["entry_condition"])
        self.assertIn("0.85x", rec["entry_condition"])
        self.assertIn("1000.00", rec["invalidation_condition"])
        _assert_no_fabricated_trade_levels(self, rec)

    def test_scenario_c_approaching_20d_high(self) -> None:
        rec = classify_equity_candidate(
            _base_candidate(
                last_price=1032.0,
                breakout_status="APPROACHING_20D_HIGH",
                category="APPROACHING_BREAKOUT",
                volume_confirmation={"volume_ratio_20d": 1.05},
            ),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(rec["decision"], "WATCH")
        self.assertIn("prior 20D closing high", rec["entry_condition"])
        self.assertIn("1040.00", rec["entry_condition"])
        self.assertIn("1.20x", rec["entry_condition"])
        self.assertIn("20-day SMA", rec["invalidation_condition"])
        _assert_no_fabricated_trade_levels(self, rec)

    def test_scenario_d_downtrend_market_regime_veto(self) -> None:
        rec = classify_equity_candidate(
            _base_candidate(),
            market_regime="DOWNTREND",
            freshness_status="HISTORICAL_EOD",
        )
        # Counter-trend confirmed breakout is held as WATCH, never forced to BUY
        self.assertEqual(rec["decision"], "WATCH")
        self.assertIn("Counter-Trend", rec["explanation"])
        self.assertIn("DOWNTREND", rec["entry_condition"])
        self.assertIn("shifts from DOWNTREND to UPTREND", rec["entry_condition"])
        _assert_no_fabricated_trade_levels(self, rec)

    def test_scenario_e_failed_breakout_invalidation(self) -> None:
        rec = classify_equity_candidate(
            _base_candidate(
                last_price=985.0,
                above_20_sma=False,
                breakout_status="FAILED_BREAKOUT",
                category="FAILURE_RISK",
                risk_flags=["FAILED_BREAKOUT"],
                rejection_reasons=["Closed back below prior 20D high"],
            ),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(rec["decision"], "NO_TRADE")
        self.assertEqual(rec["setup_progression"]["progression_state"], "INVALIDATED")
        self.assertIsNone(rec["stop_loss_reference"])
        _assert_no_fabricated_trade_levels(self, rec)

    def test_scenario_f_insufficient_history(self) -> None:
        rec = classify_equity_candidate(
            _base_candidate(
                sma_20=None,
                prior_20d_closing_high=None,
                missing_data_flags=["INSUFFICIENT_20D_HISTORY"],
                risk_flags=["INSUFFICIENT_HISTORY"],
                rejection_reasons=["Only 12 sessions available"],
            ),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(rec["decision"], "INSUFFICIENT_HISTORY")
        self.assertIn("INSUFFICIENT_20D_HISTORY", rec["missing_evidence"])
        self.assertEqual(rec["price_provenance"]["data_freshness"], "INSUFFICIENT_HISTORY")
        _assert_no_fabricated_trade_levels(self, rec)

    def test_scenario_g_missing_volume_and_delivery_current_behavior_documented(self) -> None:
        # Phase 1.5A policy: vol_ratio is None in UPTREND MUST be held as WATCH (never BUY).
        rec_up = classify_equity_candidate(
            _base_candidate(
                volume_confirmation={},
                delivery_participation={},
                missing_data_flags=["MISSING_VOLUME", "MISSING_DELIVERY"],
            ),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(rec_up["decision"], "WATCH")
        self.assertEqual(rec_up["decision_reason_code"], "VOLUME_EVIDENCE_UNAVAILABLE")
        self.assertEqual(
            rec_up["explanation"],
            "Volume data is unavailable. The breakout is not eligible for BUY confirmation until volume evidence is available.",
        )
        self.assertIsNone(rec_up["indicator_evidence"]["volume_ratio_vs_20d"])
        self.assertIsNone(rec_up["indicator_evidence"]["delivery_pct"])
        self.assertIn("MISSING_VOLUME", rec_up["missing_evidence"])
        self.assertIn("MISSING_VOLUME_CONFIRMATION", rec_up["missing_evidence"])
        self.assertIn("MISSING_DELIVERY", rec_up["missing_evidence"])
        self.assertIn("Verified volume evidence", rec_up["entry_condition"])
        _assert_no_fabricated_trade_levels(self, rec_up)

        # Phase 2E contract: canonical SIDEWAYS regime remains WATCH-only in production (never BUY)
        rec_sideways = classify_equity_candidate(
            _base_candidate(
                relative_strength={"vs_nifty_20d_pct": 6.5, "vs_nifty_5d_pct": 2.0},
                volume_confirmation={},
                delivery_participation={},
                missing_data_flags=["MISSING_VOLUME", "MISSING_DELIVERY"],
            ),
            market_regime="SIDEWAYS",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(rec_sideways["decision"], "WATCH")
        self.assertIn("SIDEWAYS", rec_sideways["entry_condition"])
        self.assertIn("WATCH-only", rec_sideways["entry_condition"])
        _assert_no_fabricated_trade_levels(self, rec_sideways)

        # Even with rs_20d >= 5.0 and delivery >= 45%, SIDEWAYS remains WATCH in production
        rec_sideways_strong = classify_equity_candidate(
            _base_candidate(
                relative_strength={"vs_nifty_20d_pct": 6.5, "vs_nifty_5d_pct": 2.0},
                volume_confirmation={},
                delivery_participation={"delivery_pct": 48.0},
            ),
            market_regime="SIDEWAYS",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(rec_sideways_strong["decision"], "WATCH")
        _assert_no_fabricated_trade_levels(self, rec_sideways_strong)

    def test_scenario_h_stale_or_unavailable_data(self) -> None:
        rec_unavail = classify_equity_candidate(
            _base_candidate(last_price=None),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(rec_unavail["decision"], "UNAVAILABLE")
        self.assertEqual(rec_unavail["price_provenance"]["data_freshness"], "UNAVAILABLE")
        _assert_no_fabricated_trade_levels(self, rec_unavail)

        rec_fresh_unavail = classify_equity_candidate(
            _base_candidate(),
            market_regime="UPTREND",
            freshness_status="UNAVAILABLE",
        )
        self.assertEqual(rec_fresh_unavail["decision"], "UNAVAILABLE")
        _assert_no_fabricated_trade_levels(self, rec_fresh_unavail)


    def test_scenario_i_downtrend_regime_hold_reason_code(self) -> None:
        rec = classify_equity_candidate(
            _base_candidate(
                symbol="FORCEMOT",
                relative_strength={"vs_nifty_20d_pct": 24.05, "vs_nifty_5d_pct": 5.96},
                volume_confirmation={"volume_ratio_vs_20d": 1.56},
                delivery_participation={"delivery_pct": 19.58},
            ),
            market_regime="DOWNTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(rec["decision"], "WATCH")
        self.assertEqual(rec["decision_reason_code"], "DOWNTREND_REGIME_HOLD")
        self.assertIn("WATCH (Counter-Trend): FORCEMOT shows a confirmed 20D breakout", rec["explanation"])
        self.assertIn("DOWNTREND", rec["explanation"])
        _assert_no_fabricated_trade_levels(self, rec)


if __name__ == "__main__":
    unittest.main()
