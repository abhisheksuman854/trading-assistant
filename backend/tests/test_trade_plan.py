from __future__ import annotations

import unittest

from backend.app.core.equity_recommendations import (
    build_swing_long_trade_plan,
    classify_equity_candidate,
    compute_causal_risk_reward,
)


def _cand(
    symbol: str = "TESTCO",
    *,
    last_price: float | None = 150.0,
    sma_20: float | None = 140.0,
    prior_20d_high: float | None = 145.0,
    breakout_status: str = "CONFIRMED_20D_HIGH_BREAKOUT",
    rs_20d: float | None = 12.0,
    vol_ratio: float | None = 1.6,
    deliv_pct: float | None = 50.0,
    risk_flags: list[str] | None = None,
    missing_flags: list[str] | None = None,
) -> dict:
    return {
        "symbol": symbol,
        "isin": "INE000T01011",
        "exchange": "NSE",
        "observation_date": "2027-01-01",
        "data_source": "PUBLIC_NSE_EOD",
        "last_price": last_price,
        "sma_20": sma_20,
        "prior_20d_closing_high": prior_20d_high,
        "turnover_cr": 20.0,
        "breakout_status": breakout_status,
        "relative_strength": {"vs_nifty_20d_pct": rs_20d, "vs_nifty_5d_pct": 5.0},
        "volume_confirmation": {"volume_ratio_20d": vol_ratio},
        "delivery_participation": {"delivery_pct": deliv_pct},
        "qualification_reasons": [],
        "rejection_reasons": [],
        "risk_flags": list(risk_flags or []),
        "missing_data_flags": list(missing_flags or []),
    }


class TestSwingLongTradePlan(unittest.TestCase):
    def test_complete_valid_risk_reward_and_invalid_denominator(self) -> None:
        ok = compute_causal_risk_reward(entry=100.0, stop=90.0, target=120.0)
        self.assertEqual(ok["status"], "CALCULATED")
        self.assertEqual(ok["ratio"], 2.0)
        self.assertEqual(ok["display"], "1 : 2.00")

        zero_denom = compute_causal_risk_reward(entry=100.0, stop=100.0, target=120.0)
        self.assertEqual(zero_denom["status"], "INVALID_DENOMINATOR")
        self.assertIsNone(zero_denom["ratio"])

        neg_denom = compute_causal_risk_reward(entry=100.0, stop=105.0, target=120.0)
        self.assertEqual(neg_denom["status"], "INVALID_DENOMINATOR")
        self.assertIsNone(neg_denom["ratio"])

        missing_target = compute_causal_risk_reward(entry=100.0, stop=90.0, target=None)
        self.assertEqual(missing_target["status"], "UNAVAILABLE")
        self.assertIsNone(missing_target["ratio"])

        bad_target = compute_causal_risk_reward(entry=100.0, stop=90.0, target=95.0)
        self.assertEqual(bad_target["status"], "INVALID_TARGET")
        self.assertIsNone(bad_target["ratio"])

    def test_complete_plan_when_strategy_stop_and_target_supplied(self) -> None:
        plan = build_swing_long_trade_plan(
            symbol="SAMPLE",
            decision="BUY",
            decision_reason_code=None,
            market_regime="UPTREND",
            breakout_status="CONFIRMED_20D_HIGH_BREAKOUT",
            last_price=100.0,
            prior_20d_high=98.0,
            sma_20=92.0,
            rs_20d=10.5,
            vol_ratio=1.8,
            deliv_pct=55.0,
            entry_reqs=["Confirmed daily EOD close ₹100.00 above prior 20D closing high ₹98.00"],
            invalidation_reqs=["Structural invalidation reference: daily EOD close below 20-day SMA ₹92.00"],
            qual_reasons=[],
            rej_reasons=[],
            risk_flags=[],
            missing_flags=[],
            ranking_score=78.4,
            freshness_status="HISTORICAL_EOD",
            data_source="PUBLIC_NSE_EOD",
            session_date="2027-01-01",
            base_explanation="Sample BUY",
            stop_loss_level=90.0,
            target_level=120.0,
        )
        self.assertEqual(plan["setup_status"], "READY")
        self.assertEqual(plan["entry"]["status"], "CONFIRMED")
        self.assertEqual(plan["invalidation"]["status"], "AVAILABLE")
        self.assertEqual(plan["stop_loss"]["level"], 90.0)
        self.assertEqual(plan["target"]["level"], 120.0)
        self.assertEqual(plan["risk_reward"]["ratio"], 2.0)
        self.assertEqual(plan["risk_reward"]["display"], "1 : 2.00")
        self.assertFalse(plan["setup_quality"]["is_probability"])
        self.assertFalse(plan["is_live"])
        self.assertFalse(plan["order_execution_enabled"])

    def test_missing_entry_and_invalidation_and_no_fabricated_values(self) -> None:
        res = classify_equity_candidate(
            _cand(prior_20d_high=None, sma_20=None),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
        )
        tp = res["trade_plan"]
        self.assertEqual(res["decision"], "BUY")
        self.assertIsNone(tp["stop_loss"]["level"])
        self.assertIsNone(tp["target"]["level"])
        self.assertIsNone(tp["risk_reward"]["ratio"])
        self.assertEqual(tp["stop_loss"]["status"], "UNAVAILABLE_NO_STRATEGY_STOP_RULE")
        self.assertEqual(tp["target"]["status"], "UNAVAILABLE_TIME_EXIT_STRATEGY")
        self.assertEqual(tp["risk_reward"]["status"], "UNAVAILABLE_MISSING_TARGET_AND_STOP")
        self.assertEqual(tp["invalidation"]["status"], "UNAVAILABLE")
        codes = {m["code"] for m in tp["missing_evidence"]}
        self.assertIn("MISSING_20D_HIGH_ENTRY_REFERENCE", codes)
        self.assertIn("MISSING_20D_SMA_INVALIDATION_LEVEL", codes)
        self.assertFalse(tp["is_live"])
        self.assertEqual(tp["data_freshness"], "HISTORICAL_EOD")

    def test_downtrend_blocks_buy_and_reports_plain_english_reason(self) -> None:
        res = classify_equity_candidate(
            _cand(symbol="FORCEMOT", last_price=28100.0, sma_20=25562.0, prior_20d_high=27000.0),
            market_regime="DOWNTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(res["decision"], "WATCH")
        self.assertEqual(res["decision_reason_code"], "DOWNTREND_REGIME_HOLD")
        tp = res["trade_plan"]
        self.assertEqual(tp["setup_status"], "APPROACHING")
        self.assertFalse(tp["is_live"])
        self.assertIsNone(tp["stop_loss"]["level"])
        self.assertIsNone(tp["target"]["level"])
        self.assertIsNone(tp["risk_reward"]["ratio"])
        self.assertTrue(any("downtrend" in b.lower() for b in tp["blocking_evidence"]))
        self.assertIn("downtrend", tp["beginner_summary"].lower())

    def test_missing_volume_in_uptrend_blocks_buy(self) -> None:
        res = classify_equity_candidate(
            _cand(vol_ratio=None),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
        )
        self.assertEqual(res["decision"], "WATCH")
        self.assertEqual(res["decision_reason_code"], "VOLUME_EVIDENCE_UNAVAILABLE")
        codes = {m["code"] for m in res["trade_plan"]["missing_evidence"]}
        self.assertIn("MISSING_VOLUME_CONFIRMATION", codes)


if __name__ == "__main__":
    unittest.main()
