"""Offline tests for Lesson 11.6.57 NIFTY Intraday & Swing Trade Recommendation Engine."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend.app.core.trade_recommendations import (
    evaluate_nifty_intraday_recommendation,
    evaluate_nifty_swing_recommendation,
    rank_recommendation_candidates,
    validate_nifty_swing_walkforward,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api


def _make_daily_trend(count: int, *, step: float = 25.0, start: float = 24000.0) -> list[dict]:
    """Build deterministic daily bars with clear k=2 pivots and non-overextended RSI."""
    bars = []
    base = datetime(2026, 10, 1, tzinfo=timezone.utc)
    # 6-bar zig-zag (+3, +4, +2, -2, -1, +1) * step creates clean k=2 swing highs & lows with RSI ~60
    pattern = (0.0, 2.0, 4.0, 1.5, -0.5, 1.0)
    for i in range(count):
        cycle = i // 6
        offset = pattern[i % 6]
        close = start + (cycle * 5.0 + offset) * step
        bars.append({
            "date": (base + timedelta(days=i)).strftime("%Y-%m-%d"),
            "open": close - step * 0.3,
            "high": close + abs(step) * 0.8 + 20.0,
            "low": close - abs(step) * 0.8 - 20.0,
            "close": close,
            "volume": 200000000,
            "is_closed": True,
        })
    return bars


def _make_1m_trend(count: int, *, step: float = 1.5, start: float = 25000.0, volume: float | None = 1000.0, last_open: bool = False) -> list[dict]:
    bars = []
    base = datetime(2026, 12, 28, 9, 15, tzinfo=timezone.utc)
    for i in range(count):
        ts = (base + timedelta(minutes=i)).isoformat()
        close = start + i * step
        bars.append({
            "timestamp": ts,
            "open": close - step * 0.4,
            "high": close + abs(step) + 3.0,
            "low": close - abs(step) - 3.0,
            "close": close,
            "volume": volume,
            "is_closed": not (last_open and i == count - 1),
        })
    return bars


class TestNiftyTradeRecommendations(unittest.TestCase):
    def test_01_swing_buy_sell_watch_and_no_trade(self) -> None:
        # BUY in steady uptrend
        up_bars = _make_daily_trend(35, step=45.0, start=24000.0)
        buy_rec = evaluate_nifty_swing_recommendation(up_bars)
        self.assertEqual(buy_rec["decision"], "BUY")
        self.assertEqual(buy_rec["market_regime"], "UPTREND")
        self.assertIsNotNone(buy_rec["stop_loss_reference"])
        self.assertIsNotNone(buy_rec["target_reference"])
        self.assertIsNone(buy_rec["ranking"]["calibrated_probability"])
        self.assertEqual(buy_rec["ranking"]["probability_status"], "UNVALIDATED_NO_CALIBRATED_PROBABILITY")
        self.assertFalse(buy_rec["order_execution_enabled"])

        # SELL in steady downtrend
        down_bars = _make_daily_trend(35, step=-45.0, start=26500.0)
        sell_rec = evaluate_nifty_swing_recommendation(down_bars)
        self.assertEqual(sell_rec["decision"], "SELL")
        self.assertEqual(sell_rec["market_regime"], "DOWNTREND")
        self.assertIsNotNone(sell_rec["stop_loss_reference"])

        # WATCH when uptrend pulls back below EMA20 or momentum cools
        pullback = list(up_bars)
        pullback[-1] = {**pullback[-1], "close": pullback[-5]["close"] - 400.0}
        watch_rec = evaluate_nifty_swing_recommendation(pullback)
        self.assertIn(watch_rec["decision"], ("WATCH", "NO_TRADE"))

        # NO_TRADE on insufficient history
        short_rec = evaluate_nifty_swing_recommendation(up_bars[:10])
        self.assertEqual(short_rec["decision"], "NO_TRADE")
        self.assertEqual(short_rec["data_freshness"], "INSUFFICIENT_HISTORY")
        self.assertIsNone(short_rec["stop_loss_reference"])
        self.assertIsNone(short_rec["structural_levels"]["support"])

    def test_02_intraday_live_gate_incomplete_candles_and_stale_eod_protection(self) -> None:
        # 125 1m bars = 25 closed 5m bars
        bars_1m = _make_1m_trend(125, step=2.0, start=25000.0, volume=1000.0, last_open=True)

        # Outside trading hours or STALE freshness -> NEVER issues BUY/SELL
        stale_rec = evaluate_nifty_intraday_recommendation(
            bars_1m, higher_tf_regime="UPTREND", data_freshness="STALE", in_trading_hours=False
        )
        self.assertEqual(stale_rec["decision"], "NO_TRADE")
        self.assertTrue(stale_rec["provisional_candle_present"])
        self.assertIn("OUTSIDE_NSE_REGULAR_HOURS", stale_rec["missing_evidence"])

        # Regime incompatibility: bullish 5m in DOWNTREND daily regime -> NO_TRADE
        incompat_rec = evaluate_nifty_intraday_recommendation(
            bars_1m, higher_tf_regime="DOWNTREND", data_freshness="LIVE", in_trading_hours=True
        )
        self.assertEqual(incompat_rec["decision"], "NO_TRADE")

        # Multi-timeframe disagreement: 15m bearish vs 5m bullish
        # Build 300 1m bars (60 x 5m, 20 x 15m): first 210 bars drop, last 90 bars bounce slightly
        down_part = _make_1m_trend(210, step=-3.0, start=26000.0, volume=1000.0)
        bounce_part = _make_1m_trend(90, step=1.5, start=25370.0, volume=1000.0)
        for idx, b in enumerate(bounce_part):
            b["timestamp"] = (datetime(2026, 12, 28, 9, 15, tzinfo=timezone.utc) + timedelta(minutes=210 + idx)).isoformat()
        mtf_disagree = evaluate_nifty_intraday_recommendation(
            down_part + bounce_part, higher_tf_regime="RANGE", data_freshness="LIVE", in_trading_hours=True
        )
        self.assertEqual(mtf_disagree["multi_timeframe"]["agreement"], "DISAGREE")
        self.assertEqual(mtf_disagree["decision"], "NO_TRADE")

    def test_03_volume_weakness_and_index_unavailable_volume(self) -> None:
        # Weak volume on latest bars -> WATCH
        bars_1m = _make_1m_trend(125, step=2.0, start=25000.0, volume=1000.0)
        for b in bars_1m[-10:]:
            b["volume"] = 100.0
        weak_rec = evaluate_nifty_intraday_recommendation(
            bars_1m, higher_tf_regime="UPTREND", data_freshness="LIVE", in_trading_hours=True
        )
        self.assertEqual(weak_rec["volume_participation"]["status"], "WEAK")
        self.assertEqual(weak_rec["decision"], "WATCH")

        # Index ticks with volume=None -> explicit UNAVAILABLE in missing_evidence
        idx_bars = _make_1m_trend(125, step=2.0, start=25000.0, volume=None)
        idx_rec = evaluate_nifty_intraday_recommendation(
            idx_bars, higher_tf_regime="UPTREND", data_freshness="LIVE", in_trading_hours=True
        )
        self.assertEqual(idx_rec["volume_participation"]["status"], "UNAVAILABLE")
        self.assertIn("INDEX_INTRADAY_VOLUME_UNAVAILABLE", idx_rec["missing_evidence"])

    def test_04_deterministic_repeatability_ranking_and_walkforward(self) -> None:
        bars = _make_daily_trend(34, step=40.0, start=24000.0)
        r1 = evaluate_nifty_swing_recommendation(bars)
        r2 = evaluate_nifty_swing_recommendation(bars)
        self.assertEqual(r1, r2)

        wf = validate_nifty_swing_walkforward(bars)
        self.assertIn("expectancy_pct", wf)
        self.assertIn("profit_factor", wf)
        self.assertIn("max_drawdown_pct", wf)
        self.assertEqual(wf["intraday_validation_status"], "UNAVAILABLE_INSUFFICIENT_MULTI_DAY_INTRADAY_HISTORY")

        ranked = rank_recommendation_candidates([
            evaluate_nifty_swing_recommendation(bars[:5]),
            evaluate_nifty_intraday_recommendation([], data_freshness="UNAVAILABLE", in_trading_hours=False),
        ])
        self.assertEqual(ranked["actionable_count"], 0)

    def test_05_api_endpoint_zero_network_and_frontend_contract(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = TradeLensAppRuntime(
                state_dir=Path(td) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(td) / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": td,
                    "ANGEL_ONE_API_KEY": "SECRET_KEY_VALUE_999",
                },
            )
            handler_cls = make_api_handler(rt)
            with patch("urllib.request.urlopen") as mock_open:
                st, data = _dispatch_api(handler_cls, "GET", "/api/recommendations/nifty?horizon=ALL")
                self.assertEqual(st, 200)
                self.assertFalse(data["order_execution_enabled"])
                self.assertTrue(data["research_only"])
                self.assertEqual(len(data["recommendations"]), 2)
                self.assertNotIn("SECRET_KEY_VALUE_999", json.dumps(data))

                st_bad, _ = _dispatch_api(handler_cls, "GET", "/api/recommendations/nifty?horizon=INVALID")
                self.assertEqual(st_bad, 400)
                mock_open.assert_not_called()

        html = Path("frontend/index.html").read_text(encoding="utf-8")
        for tok in (
            "niftyRecommendationPanel",
            "niftyRecRegimeBadge",
            "niftyRecCards",
            "niftyRecValidationBar",
            "loadNiftyRecommendations",
            "/api/recommendations/nifty",
        ):
            self.assertIn(tok, html)

        scripts = re.findall(r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
        with tempfile.TemporaryDirectory() as td:
            js_file = Path(td) / "inline_rec.mjs"
            js_file.write_text(scripts[-1], encoding="utf-8")
            chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
            self.assertEqual(chk.returncode, 0, f"Frontend inline JS syntax error:\n{chk.stderr}")

    def test_06_intraday_current_session_and_prior_session_isolation(self) -> None:
        from backend.app.data.session_clock import IST_ZONE

        # A. Valid current-session data (22 continuous 5m bars = 110 x 1m bars on 2026-12-31)
        cur_start = datetime(2026, 12, 31, 9, 15, tzinfo=IST_ZONE)
        valid_1m = [
            {
                "timestamp": (cur_start + timedelta(minutes=i)).isoformat(),
                "open": 25000.0 + i,
                "high": 25005.0 + i,
                "low": 24998.0 + i,
                "close": 25002.0 + i,
                "volume": 1000.0,
                "is_closed": True,
            }
            for i in range(110)
        ]
        now_valid = cur_start + timedelta(minutes=111)
        ok_rec = evaluate_nifty_intraday_recommendation(
            valid_1m,
            higher_tf_regime="UPTREND",
            data_freshness="LIVE",
            in_trading_hours=True,
            current_session_date="2026-12-31",
            now_ist=now_valid,
        )
        self.assertIn(ok_rec["decision"], ("BUY", "WATCH"))

        # B. Prior-session contamination: 100 bars from 2026-12-30 + only 25 bars from 2026-12-31 (5 x 5m)
        prev_start = datetime(2026, 12, 30, 9, 15, tzinfo=IST_ZONE)
        mixed_1m = [
            {
                "timestamp": (prev_start + timedelta(minutes=i)).isoformat(),
                "open": 24900.0 + i,
                "high": 24905.0 + i,
                "low": 24898.0 + i,
                "close": 24902.0 + i,
                "volume": 1000.0,
                "is_closed": True,
            }
            for i in range(100)
        ] + valid_1m[:25]
        contam_rec = evaluate_nifty_intraday_recommendation(
            mixed_1m,
            higher_tf_regime="UPTREND",
            data_freshness="LIVE",
            in_trading_hours=True,
            current_session_date="2026-12-31",
            now_ist=cur_start + timedelta(minutes=26),
        )
        self.assertEqual(contam_rec["decision"], "NO_TRADE")
        self.assertEqual(contam_rec["closed_candles_used"], 5)
        self.assertIn("PRIOR_SESSION_CONTAMINATION_INSUFFICIENT_CURRENT_BARS", contam_rec["missing_evidence"])
        self.assertEqual(contam_rec["candle_integrity"]["prior_session_bars_excluded"], 100)

        # G. Mixed sessions with >= 20 current-session bars -> isolates cleanly to 2026-12-31
        isolated_rec = evaluate_nifty_intraday_recommendation(
            mixed_1m[:100] + valid_1m,
            higher_tf_regime="UPTREND",
            data_freshness="LIVE",
            in_trading_hours=True,
            current_session_date="2026-12-31",
            now_ist=now_valid,
        )
        self.assertIn(isolated_rec["decision"], ("BUY", "WATCH"))
        self.assertEqual(isolated_rec["closed_candles_used"], 22)

    def test_07_intraday_continuity_gap_stale_bar_developing_and_timestamps(self) -> None:
        from backend.app.data.session_clock import IST_ZONE

        cur_start = datetime(2026, 12, 31, 9, 15, tzinfo=IST_ZONE)
        # D. 21 completed 5m bars, but skip bucket #10 (minutes 50..54) -> gap in lookback
        gapped_1m = [
            {
                "timestamp": (cur_start + timedelta(minutes=i)).isoformat(),
                "open": 25000.0 + i,
                "high": 25005.0 + i,
                "low": 24998.0 + i,
                "close": 25002.0 + i,
                "volume": 1000.0,
                "is_closed": True,
            }
            for i in range(110)
            if not (50 <= i < 55)
        ]
        gap_rec = evaluate_nifty_intraday_recommendation(
            gapped_1m,
            higher_tf_regime="UPTREND",
            data_freshness="LIVE",
            in_trading_hours=True,
            current_session_date="2026-12-31",
            now_ist=cur_start + timedelta(minutes=111),
        )
        self.assertEqual(gap_rec["decision"], "NO_TRADE")
        self.assertTrue(any("CONTINUITY_GAP_IN_5M_LOOKBACK" in m for m in gap_rec["missing_evidence"]))

        # C/Stale latest 5m bar: 22 bars ending at 11:05 IST, but now_ist is 11:20 IST (>360s)
        valid_1m = [
            {
                "timestamp": (cur_start + timedelta(minutes=i)).isoformat(),
                "open": 25000.0 + i,
                "high": 25005.0 + i,
                "low": 24998.0 + i,
                "close": 25002.0 + i,
                "volume": 1000.0,
                "is_closed": True,
            }
            for i in range(110)
        ]
        stale_bar_rec = evaluate_nifty_intraday_recommendation(
            valid_1m,
            higher_tf_regime="UPTREND",
            data_freshness="LIVE",
            in_trading_hours=True,
            current_session_date="2026-12-31",
            now_ist=cur_start + timedelta(minutes=125),
        )
        self.assertEqual(stale_bar_rec["decision"], "NO_TRADE")
        self.assertEqual(stale_bar_rec["data_freshness"], "STALE")
        self.assertTrue(any("STALE_LATEST_5M_BAR" in m for m in stale_bar_rec["missing_evidence"]))

        # E & F. Developing bucket (4 of 5 mins) + duplicate + out-of-order + invalid timestamps
        partial_1m = valid_1m[:95]  # 19 complete 5m bars
        # Add 4 closed bars + 1 open bar for bucket 20 -> incomplete bucket!
        for m in range(95, 99):
            partial_1m.append({
                "timestamp": (cur_start + timedelta(minutes=m)).isoformat(),
                "open": 25100.0, "high": 25105.0, "low": 25098.0, "close": 25102.0,
                "volume": 1000.0, "is_closed": True,
            })
        partial_1m.append({
            "timestamp": (cur_start + timedelta(minutes=99)).isoformat(),
            "open": 25100.0, "high": 25105.0, "low": 25098.0, "close": 25102.0,
            "volume": 1000.0, "is_closed": False,
        })
        # Inject duplicate, out-of-order, and invalid timestamp
        partial_1m.append(dict(partial_1m[10]))
        partial_1m.append({**partial_1m[5], "timestamp": (cur_start + timedelta(minutes=3, seconds=30)).isoformat()})
        partial_1m.append({"timestamp": "not-a-timestamp", "open": 25100.0, "high": 25105.0, "low": 25098.0, "close": 25102.0, "is_closed": True})

        bad_rec = evaluate_nifty_intraday_recommendation(
            partial_1m,
            higher_tf_regime="UPTREND",
            data_freshness="LIVE",
            in_trading_hours=True,
            current_session_date="2026-12-31",
            now_ist=cur_start + timedelta(minutes=100),
        )
        self.assertEqual(bad_rec["decision"], "NO_TRADE")
        self.assertEqual(bad_rec["closed_candles_used"], 19)
        self.assertEqual(bad_rec["candle_integrity"]["duplicate_timestamps_rejected"], 1)
        self.assertEqual(bad_rec["candle_integrity"]["out_of_order_rejected"], 1)
        self.assertEqual(bad_rec["candle_integrity"]["invalid_timestamps_rejected"], 1)


if __name__ == "__main__":
    unittest.main()
