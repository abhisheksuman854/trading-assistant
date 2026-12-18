import hashlib
import json
import unittest
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List

from backend.app.core.breakout_intelligence import (
    compute_universe_breadth,
    evaluate_breakout_candidate,
    evaluate_breakout_intelligence,
)

EXPECTED_FROZEN_SHA256 = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


def _make_dates(count: int, start: date = date(2026, 10, 1)) -> List[str]:
    out: List[str] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _make_series(
    isin: str,
    dates: List[str],
    *,
    base_close: float = 100.0,
    step: float = 0.0,
    volume: int = 1000,
    spread: float = 2.0,
) -> Dict[str, Dict[str, Any]]:
    bars: Dict[str, Dict[str, Any]] = {}
    for i, dt in enumerate(dates):
        c = base_close + i * step
        o = c - 0.5
        h = c + spread
        l = c - spread
        bars[dt] = {
            "date": dt,
            "isin": isin,
            "symbol": isin,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": volume,
            "turnover": c * volume,
        }
    return bars


class TestBreakoutIntelligence(unittest.TestCase):
    def test_b01_correct_20_session_closing_high_breakout(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE001", dates, base_close=100.0, step=0.0, volume=1000, spread=2.0)
        # Prior 20 highs are 102.0; on last day close=104.0 > 102.0
        bars[dates[-1]].update({"open": 102.0, "high": 105.0, "low": 101.0, "close": 104.0, "volume": 1500})
        res = evaluate_breakout_candidate("INE001", bars, dates, dates[-1])
        self.assertEqual(res["breakout_state"], "CONFIRMED_BREAKOUT")
        self.assertEqual(res["prior_20_high"], 102.0)

    def test_b02_todays_high_excluded_from_previous_high(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE002", dates, base_close=100.0, step=0.0, volume=1000, spread=2.0)
        # Today's high is 110.0, close is 103.0 (> prior 20 high 102.0). If today's high were included, 103 > 110 would fail.
        bars[dates[-1]].update({"open": 101.0, "high": 110.0, "low": 100.5, "close": 103.0, "volume": 1500})
        res = evaluate_breakout_candidate("INE002", bars, dates, dates[-1])
        self.assertEqual(res["prior_20_high"], 102.0)
        self.assertEqual(res["breakout_state"], "CONFIRMED_BREAKOUT")

    def test_b03_volume_ratio_from_previous_20_sessions(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE003", dates, base_close=100.0, volume=1000)
        bars[dates[-1]].update({"open": 101.0, "high": 105.0, "low": 100.5, "close": 104.0, "volume": 2500})
        res = evaluate_breakout_candidate("INE003", bars, dates, dates[-1])
        self.assertEqual(res["volume_status"], "OK")
        self.assertEqual(res["volume_ratio"], 2.5)

    def test_b04_zero_or_missing_average_volume_handled_safely(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE004", dates, base_close=100.0, volume=0)
        bars[dates[-1]].update({"open": 101.0, "high": 105.0, "low": 100.5, "close": 104.0, "volume": 1000})
        res = evaluate_breakout_candidate("INE004", bars, dates, dates[-1])
        self.assertIsNone(res["volume_ratio"])
        self.assertEqual(res["volume_status"], "UNAVAILABLE_ZERO_AVG_VOLUME")
        self.assertEqual(res["quality_tier"], "INSUFFICIENT_DATA")

    def test_b05_correct_close_location_value(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE005", dates, base_close=100.0, volume=1000)
        # range 100..104, close 103 => (103-100)/4 = 0.75
        bars[dates[-1]].update({"open": 101.0, "high": 104.0, "low": 100.0, "close": 103.0, "volume": 1500})
        res = evaluate_breakout_candidate("INE005", bars, dates, dates[-1])
        self.assertEqual(res["clv_status"], "OK")
        self.assertEqual(res["close_location_value"], 0.75)

    def test_b06_zero_range_candle_handled_safely(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE006", dates, base_close=100.0, volume=1000)
        bars[dates[-1]].update({"open": 104.0, "high": 104.0, "low": 104.0, "close": 104.0, "volume": 1500})
        res = evaluate_breakout_candidate("INE006", bars, dates, dates[-1])
        self.assertIsNone(res["close_location_value"])
        self.assertEqual(res["clv_status"], "ZERO_RANGE_CANDLE")
        self.assertEqual(res["quality_tier"], "INSUFFICIENT_DATA")

    def test_b07_correct_atr_relative_extension(self) -> None:
        dates = _make_dates(25)
        # Flat close=100, high=102, low=98 => TR=4.0 every prior day => ATR(14) before breakout
        # On last day: low=102, high=106, close=106, prev_close=100 => TR=6.0
        # 13 days * 4.0 + 1 day * 6.0 = 58.0 / 14 = 4.142857...
        # extension = (106 - 102) / 4.142857... = 0.9655
        bars = _make_series("INE007", dates, base_close=100.0, volume=1000, spread=2.0)
        bars[dates[-1]].update({"open": 102.0, "high": 106.0, "low": 102.0, "close": 106.0, "volume": 1500})
        res = evaluate_breakout_candidate("INE007", bars, dates, dates[-1])
        self.assertAlmostEqual(res["atr_14"], 58.0 / 14.0, places=3)
        self.assertAlmostEqual(res["atr_extension"], (106.0 - 102.0) / (58.0 / 14.0), places=3)

    def test_b08_b09_b10_b11_universe_breadth_metrics(self) -> None:
        dates = _make_dates(55)
        # Stock A: uptrend (above 20-SMA and 50-SMA, advancing, new 20d high)
        a = _make_series("INE_A", dates, base_close=100.0, step=1.0, volume=1000)
        # Stock B: downtrend (below 20-SMA and 50-SMA, declining, new 20d low)
        b = _make_series("INE_B", dates, base_close=200.0, step=-1.0, volume=1000)
        # Stock C: flat above nothing? make it advance on last day above 20-SMA & 50-SMA
        c = _make_series("INE_C", dates, base_close=100.0, step=0.0, volume=1000)
        c[dates[-1]].update({"open": 100.0, "high": 103.0, "low": 99.5, "close": 103.0})

        breadth = compute_universe_breadth(dates[-1], dates, {"INE_A": a, "INE_B": b, "INE_C": c})
        self.assertEqual(breadth["eligible_count"], 3)
        self.assertEqual(breadth["pct_above_20_sma"], round(2 / 3 * 100.0, 2))
        self.assertEqual(breadth["pct_above_50_sma"], round(2 / 3 * 100.0, 2))
        self.assertEqual(breadth["advances"], 2)
        self.assertEqual(breadth["declines"], 1)
        self.assertEqual(breadth["advance_decline_ratio"], 2.0)
        self.assertEqual(breadth["new_20d_closing_highs"], 2)
        self.assertEqual(breadth["new_20d_closing_lows"], 1)

        # Zero-decline handling
        breadth_zd = compute_universe_breadth(dates[-1], dates, {"INE_A": a, "INE_C": c})
        self.assertEqual(breadth_zd["declines"], 0)
        self.assertIsNone(breadth_zd["advance_decline_ratio"])
        self.assertEqual(breadth_zd["advance_decline_status"], "ZERO_DECLINES")

    def test_b12_missing_bars_and_insufficient_history_excluded(self) -> None:
        dates = _make_dates(25)
        full = _make_series("INE_FULL", dates, base_close=100.0, step=0.5)
        short = _make_series("INE_SHORT", dates[-10:], base_close=100.0, step=0.5)
        gapped = _make_series("INE_GAP", dates, base_close=100.0, step=0.5)
        del gapped[dates[-3]]

        breadth = compute_universe_breadth(dates[-1], dates, {"INE_FULL": full, "INE_SHORT": short, "INE_GAP": gapped})
        self.assertEqual(breadth["eligible_20_sma_count"], 1)
        cand_short = evaluate_breakout_candidate("INE_SHORT", short, dates, dates[-1])
        self.assertEqual(cand_short["breakout_state"], "INSUFFICIENT_EVIDENCE")
        self.assertIn("INSUFFICIENT_ROLLING_HISTORY", cand_short["failure_risk_flags"])

    def test_b13_no_cross_date_or_future_data_leakage(self) -> None:
        dates = _make_dates(30)
        bars = _make_series("INE_CAUSAL", dates, base_close=100.0, step=0.0)
        # Future spike after target date dates[24]
        target_dt = dates[24]
        bars[dates[25]].update({"open": 120.0, "high": 150.0, "low": 120.0, "close": 145.0, "volume": 999999})
        res_without_future = evaluate_breakout_intelligence(
            target_dt, dates[:25], {"INE_CAUSAL": {d: bars[d] for d in dates[:25]}}
        )
        res_with_future = evaluate_breakout_intelligence(target_dt, dates, {"INE_CAUSAL": bars})
        self.assertEqual(res_without_future, res_with_future)

    def test_b14_invalid_ohlcv_relationships_flagged(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE_BAD", dates, base_close=100.0)
        bars[dates[-1]].update({"high": 95.0, "low": 100.0, "close": 98.0})
        res = evaluate_breakout_candidate("INE_BAD", bars, dates, dates[-1])
        self.assertEqual(res["breakout_state"], "INVALID_DATA")
        self.assertEqual(res["quality_tier"], "INSUFFICIENT_DATA")
        self.assertIn("INVALID_OHLCV_RELATIONSHIP", res["failure_risk_flags"])

    def test_b15_suspicious_discontinuity_does_not_become_breakout(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE_CA", dates, base_close=100.0)
        # +50% overnight jump (>= 35% threshold)
        bars[dates[-1]].update({"open": 150.0, "high": 155.0, "low": 149.0, "close": 154.0, "volume": 5000})
        res = evaluate_breakout_candidate("INE_CA", bars, dates, dates[-1])
        self.assertEqual(res["breakout_state"], "INVALID_DATA")
        self.assertEqual(res["quality_tier"], "INSUFFICIENT_DATA")
        self.assertIn("SUSPICIOUS_CA_DISCONTINUITY", res["failure_risk_flags"])

    def test_b16_b17_quality_classification_and_multiple_flags(self) -> None:
        dates = _make_dates(25)
        bars_hi = _make_series("INE_HI", dates, base_close=100.0, volume=1000, spread=2.0)
        bars_hi[dates[-1]].update({"open": 102.0, "high": 106.0, "low": 102.0, "close": 105.5, "volume": 2000})
        res_hi = evaluate_breakout_candidate(
            "INE_HI", bars_hi, dates, dates[-1], breadth_summary={"pct_above_20_sma": 70.0}
        )
        self.assertEqual(res_hi["quality_tier"], "HIGH_EVIDENCE")
        self.assertEqual(res_hi["failure_risk_flags"], [])

        bars_lo = _make_series("INE_LO", dates, base_close=100.0, volume=1000, spread=2.0)
        # Low volume (500 < 1000), weak close (102.5 in 102..112 => clv=0.05), weak breadth (30% < 50%)
        bars_lo[dates[-1]].update({"open": 102.0, "high": 112.0, "low": 102.0, "close": 102.5, "volume": 500})
        res_lo = evaluate_breakout_candidate(
            "INE_LO", bars_lo, dates, dates[-1], breadth_summary={"pct_above_20_sma": 30.0}
        )
        self.assertEqual(res_lo["quality_tier"], "LOW_EVIDENCE")
        self.assertIn("BELOW_AVERAGE_VOLUME", res_lo["failure_risk_flags"])
        self.assertIn("WEAK_CLOSE_LOCATION", res_lo["failure_risk_flags"])
        self.assertIn("WEAK_MARKET_BREADTH", res_lo["failure_risk_flags"])

    def test_b18_empty_and_partial_universes_valid_outputs(self) -> None:
        dates = _make_dates(25)
        empty = evaluate_breakout_intelligence(dates[-1], dates, {})
        self.assertEqual(empty["quality_tier"], "INSUFFICIENT_DATA")
        self.assertEqual(empty["universe_breadth"]["eligible_count"], 0)

        short = _make_series("INE_P", dates[-5:], base_close=100.0)
        partial = evaluate_breakout_intelligence(dates[-1], dates, {"INE_P": short})
        self.assertEqual(partial["quality_tier"], "INSUFFICIENT_DATA")
        self.assertEqual(partial["universe_breadth"]["eligible_count"], 1)
        self.assertEqual(partial["universe_breadth"]["eligible_20_sma_count"], 0)

    def test_b19_determinism_identical_inputs_identical_outputs(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE_DET", dates, base_close=100.0, volume=1000)
        bars[dates[-1]].update({"open": 102.0, "high": 106.0, "low": 101.0, "close": 105.0, "volume": 1600})
        r1 = evaluate_breakout_intelligence(dates[-1], dates, {"INE_DET": bars})
        r2 = evaluate_breakout_intelligence(dates[-1], dates, {"INE_DET": bars})
        self.assertEqual(json.dumps(r1, sort_keys=True), json.dumps(r2, sort_keys=True))

    def test_b20_frozen_c_baseline_uptrend_unchanged(self) -> None:
        cfg_path = Path(__file__).resolve().parents[2] / "scratch" / "daily_research" / "frozen_c_baseline_uptrend.json"
        digest = hashlib.sha256(cfg_path.read_bytes()).hexdigest()
        self.assertEqual(digest, EXPECTED_FROZEN_SHA256)
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(cfg["strategy_id"], "C_Baseline_Uptrend")
        self.assertFalse(cfg["signal"]["volume_filter"])
        self.assertFalse(cfg["signal"]["candle_quality_filter"])

    def test_b21_moderate_evidence_reachable_with_single_mild_flag(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE_MOD", dates, base_close=100.0, volume=1000, spread=2.0)
        # Strong close (clv=0.875), normal ATR extension, but volume_ratio=0.8 (< 1.0 => BELOW_AVERAGE_VOLUME)
        bars[dates[-1]].update({"open": 102.0, "high": 106.0, "low": 102.0, "close": 105.5, "volume": 800})
        res = evaluate_breakout_candidate(
            "INE_MOD", bars, dates, dates[-1], breadth_summary={"pct_above_20_sma": 65.0}
        )
        self.assertEqual(res["breakout_state"], "CONFIRMED_BREAKOUT")
        self.assertEqual(res["quality_tier"], "MODERATE_EVIDENCE")
        self.assertEqual(res["failure_risk_flags"], ["BELOW_AVERAGE_VOLUME"])

    def test_b22_excessive_atr_extension_prevents_high_and_moderate(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE_EXT", dates, base_close=100.0, volume=1000, spread=2.0)
        # Prior 20 high = 102.0; ATR ~ 4.0; close=115.0 => extension = 13 / ATR > 2.0
        bars[dates[-1]].update({"open": 102.0, "high": 116.0, "low": 102.0, "close": 115.0, "volume": 2000})
        res = evaluate_breakout_candidate(
            "INE_EXT", bars, dates, dates[-1], breadth_summary={"pct_above_20_sma": 75.0}
        )
        self.assertEqual(res["breakout_state"], "CONFIRMED_BREAKOUT")
        self.assertGreater(res["atr_extension"], 2.0)
        self.assertIn("EXCESSIVE_ATR_EXTENSION", res["failure_risk_flags"])
        self.assertEqual(res["quality_tier"], "LOW_EVIDENCE")

    def test_b23_standalone_no_breakout_state_and_tier(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE_NOBRK", dates, base_close=100.0, volume=1000, spread=2.0)
        # close=101.0 <= prior_20_high=102.0
        bars[dates[-1]].update({"open": 100.0, "high": 101.5, "low": 99.5, "close": 101.0, "volume": 1200})
        res = evaluate_breakout_candidate(
            "INE_NOBRK", bars, dates, dates[-1], breadth_summary={"pct_above_20_sma": 70.0}
        )
        self.assertEqual(res["breakout_state"], "NO_BREAKOUT")
        self.assertEqual(res["quality_tier"], "LOW_EVIDENCE")

    def test_b24_invalid_historical_ohlcv_at_t_minus_5_rejected(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE_HISTBAD", dates, base_close=100.0, volume=1000, spread=2.0)
        # Corrupt bar at t-5 (high < low)
        bars[dates[-6]].update({"high": 90.0, "low": 105.0, "close": 95.0})
        bars[dates[-1]].update({"open": 102.0, "high": 106.0, "low": 102.0, "close": 105.5, "volume": 2000})
        res = evaluate_breakout_candidate(
            "INE_HISTBAD", bars, dates, dates[-1], breadth_summary={"pct_above_20_sma": 75.0}
        )
        self.assertEqual(res["breakout_state"], "INVALID_DATA")
        self.assertEqual(res["quality_tier"], "INSUFFICIENT_DATA")
        self.assertIn("INVALID_OHLCV_RELATIONSHIP", res["failure_risk_flags"])

    def test_b25_missing_breadth_cannot_receive_high_evidence_and_not_mislabeled_weak(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE_NOBRD", dates, base_close=100.0, volume=1000, spread=2.0)
        bars[dates[-1]].update({"open": 102.0, "high": 106.0, "low": 102.0, "close": 105.5, "volume": 2000})
        res = evaluate_breakout_candidate("INE_NOBRD", bars, dates, dates[-1], breadth_summary=None)
        self.assertEqual(res["breakout_state"], "CONFIRMED_BREAKOUT")
        self.assertEqual(res["breadth_status"], "UNAVAILABLE")
        self.assertIn("BREADTH_UNAVAILABLE", res["failure_risk_flags"])
        self.assertNotIn("WEAK_MARKET_BREADTH", res["failure_risk_flags"])
        self.assertEqual(res["quality_tier"], "MODERATE_EVIDENCE")

    def test_b26_weak_vs_strong_supplied_breadth(self) -> None:
        dates = _make_dates(25)
        bars = _make_series("INE_BRD", dates, base_close=100.0, volume=1000, spread=2.0)
        bars[dates[-1]].update({"open": 102.0, "high": 106.0, "low": 102.0, "close": 105.5, "volume": 2000})

        weak = evaluate_breakout_candidate(
            "INE_BRD", bars, dates, dates[-1], breadth_summary={"pct_above_20_sma": 40.0}
        )
        self.assertEqual(weak["breadth_status"], "OK")
        self.assertIn("WEAK_MARKET_BREADTH", weak["failure_risk_flags"])
        self.assertEqual(weak["quality_tier"], "MODERATE_EVIDENCE")

        strong = evaluate_breakout_candidate(
            "INE_BRD", bars, dates, dates[-1], breadth_summary={"pct_above_20_sma": 65.0}
        )
        self.assertEqual(strong["breadth_status"], "OK")
        self.assertNotIn("WEAK_MARKET_BREADTH", strong["failure_risk_flags"])
        self.assertNotIn("BREADTH_UNAVAILABLE", strong["failure_risk_flags"])
        self.assertEqual(strong["quality_tier"], "HIGH_EVIDENCE")


if __name__ == "__main__":
    unittest.main()
