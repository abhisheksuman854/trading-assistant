"""Deterministic tests for Phase 2I Multi-Horizon Trade Recommendation Engine."""

from __future__ import annotations

import unittest

from backend.app.core.multi_horizon_engine import (
    build_multi_horizon_capability_matrix,
    build_multi_horizon_equity_view,
)


def _rec(decision: str = "WATCH", regime: str = "DOWNTREND", rs_20d: float = -4.0, vol_ratio: float = 1.5):
    return {
        "symbol": "MHCO",
        "decision": decision,
        "market_regime": regime,
        "data_freshness": "HISTORICAL_EOD",
        "data_source": "PUBLIC_NSE_EOD",
        "observation_date": "2027-01-01",
        "entry_condition": None,
        "invalidation_condition": "Close below 20-day SMA",
        "indicator_evidence": {
            "rs_vs_nifty_20d_pct": rs_20d,
            "volume_ratio_vs_20d": vol_ratio,
        },
    }


class TestMultiHorizonEngine(unittest.TestCase):
    def test_capability_matrix_truthful_for_38_sessions_no_intraday(self) -> None:
        m = build_multi_horizon_capability_matrix(
            eod_session_count=38,
            intraday_closed_candles=0,
            broker_authenticated=False,
            ws_connected=False,
            in_market_hours=False,
            resolved_swing_buy_count=0,
        )
        self.assertEqual(m["INTRADAY"]["status"], "UNAVAILABLE")
        self.assertEqual(m["SWING"]["status"], "PARTIALLY_AVAILABLE")
        self.assertEqual(m["POSITIONAL"]["status"], "INSUFFICIENT_HISTORY")

    def test_swing_long_preserves_production_buy_decision_and_never_fabricates_rr(self) -> None:
        v_buy = build_multi_horizon_equity_view(_rec("BUY", "UPTREND", rs_20d=6.0), eod_session_count=38)
        v_watch = build_multi_horizon_equity_view(_rec("WATCH", "SIDEWAYS", rs_20d=6.0), eod_session_count=38)
        self.assertEqual(v_buy["horizons"]["SWING_LONG"]["direction"], "LONG")
        self.assertIsNone(v_buy["horizons"]["SWING_LONG"]["risk_reward_ratio"])
        self.assertEqual(v_buy["horizons"]["SWING_LONG"]["expected_holding_window"]["status"], "EXPECTED_HOLDING_PERIOD_UNAVAILABLE")
        self.assertEqual(v_watch["horizons"]["SWING_LONG"]["direction"], "NO_TRADE")
        self.assertFalse(v_buy["order_execution_enabled"])

    def test_swing_short_is_strictly_research_only(self) -> None:
        v = build_multi_horizon_equity_view(_rec("NO_TRADE", "DOWNTREND", rs_20d=-5.0, vol_ratio=1.8), eod_session_count=38)
        ss = v["horizons"]["SWING_SHORT"]
        self.assertEqual(ss["direction"], "SHORT")
        self.assertEqual(ss["production_decision"], "NO_TRADE")
        self.assertFalse(ss["production_enabled"])
        self.assertEqual(ss["research_status"], "SHORT_RESEARCH_ONLY")

    def test_intraday_never_substitutes_eod_for_live(self) -> None:
        v = build_multi_horizon_equity_view(
            _rec("BUY", "UPTREND"),
            eod_session_count=38,
            intraday_closed_candles=0,
            intraday_developing_candle_present=True,
            broker_authenticated=False,
            ws_connected=False,
            in_market_hours=False,
        )
        iv = v["horizons"]["INTRADAY"]
        self.assertEqual(iv["direction"], "NO_TRADE")
        self.assertEqual(iv["data_freshness"], "UNAVAILABLE")
        self.assertEqual(iv["evidence_quality"], "UNAVAILABLE")
        self.assertTrue(iv["developing_candle_present"])

    def test_positional_insufficient_history_under_50_sessions(self) -> None:
        v = build_multi_horizon_equity_view(_rec("WATCH", "DOWNTREND"), eod_session_count=38)
        pv = v["horizons"]["POSITIONAL"]
        self.assertEqual(pv["direction"], "NO_TRADE")
        self.assertEqual(pv["evidence_quality"], "INSUFFICIENT_HISTORY")
        self.assertEqual(pv["validation_status"], "INSUFFICIENT_HISTORY")


if __name__ == "__main__":
    unittest.main()
