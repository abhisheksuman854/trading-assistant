"""Deterministic unit tests for Phase 2H All-Market Scenario Engine."""

from __future__ import annotations

import unittest

from backend.app.core.market_scenario_engine import evaluate_market_scenario


class TestMarketScenarioEngine(unittest.TestCase):
    def test_all_five_canonical_regimes_handled(self) -> None:
        cases = [
            ("UPTREND", "UPTREND", "ELIGIBLE_ACTIVE", 2),
            ("DOWNTREND", "DOWNTREND", "WAIT_REGIME_BLOCKED", 0),
            ("SIDEWAYS", "SIDEWAYS", "WAIT_REGIME_BLOCKED", 0),
            ("TRANSITION", "TRANSITION", "WAIT_REGIME_BLOCKED", 0),
            ("INSUFFICIENT_PIVOTS", "UNAVAILABLE", "UNAVAILABLE", 0),
            ("UNAVAILABLE", "UNAVAILABLE", "UNAVAILABLE", 0),
        ]
        for raw, expected_reg, expected_bull, buy_cnt in cases:
            res = evaluate_market_scenario(
                raw_regime=raw,
                session_date="2027-01-01",
                data_freshness="HISTORICAL_EOD",
                session_count=38,
                final_buy_count=buy_cnt,
            )
            self.assertEqual(res["scenario_regime"], expected_reg, raw)
            self.assertEqual(res["strategies"]["bullish_cash"]["status"], expected_bull, raw)
            self.assertFalse(res["is_live"])
            self.assertIsNone(res["calibrated_confidence_probability"])
            self.assertFalse(res["order_execution_enabled"])

    def test_bearish_and_sideways_never_enable_production_orders(self) -> None:
        res = evaluate_market_scenario(
            raw_regime="DOWNTREND",
            session_date="2027-01-01",
            breadth_regime="WEAK_RISK_OFF_BREADTH",
            pct_above_20_sma=22.81,
            advance_decline_ratio=1.82,
            session_count=38,
            stock_buy_ready_count=15,
        )
        self.assertFalse(res["strategies"]["bearish_cash"]["production_enabled"])
        self.assertEqual(res["strategies"]["bearish_cash"]["action_guidance"], "RESEARCH_ONLY_NO_PRODUCTION_SELL")
        self.assertFalse(res["strategies"]["sideways_cash"]["production_enabled"])
        self.assertEqual(res["strategies"]["sideways_cash"]["action_guidance"], "WAIT_NO_SIDEWAYS_BUY")

    def test_derivatives_explicitly_unavailable_without_real_data(self) -> None:
        res = evaluate_market_scenario(raw_regime="DOWNTREND", session_date="2027-01-01", session_count=38)
        self.assertEqual(res["strategies"]["futures"]["status"], "DERIVATIVES_DATA_UNAVAILABLE")
        self.assertEqual(res["strategies"]["options"]["status"], "DERIVATIVES_DATA_UNAVAILABLE")
        self.assertEqual(res["data_availability_matrix"]["futures_derivatives"], "UNAVAILABLE")
        self.assertEqual(res["data_availability_matrix"]["options_chain_iv_greeks"], "UNAVAILABLE")
        self.assertEqual(res["data_availability_matrix"]["nse_eod_equity_sector_mapping"], "UNAVAILABLE")

    def test_live_freshness_refused_without_auth_and_websocket(self) -> None:
        res = evaluate_market_scenario(
            raw_regime="UPTREND",
            session_date="2027-01-01",
            data_freshness="LIVE",
            broker_authenticated=False,
            ws_connected=False,
        )
        self.assertFalse(res["is_live"])
        self.assertEqual(res["data_freshness"], "STALE_DATA")


if __name__ == "__main__":
    unittest.main()
