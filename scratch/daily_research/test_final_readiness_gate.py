#!/usr/bin/env python3
"""Unit tests for Final Paper Tracker Readiness Gate."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prospective_paper_tracker import (  # noqa: E402
    CA_RESUME_CLEAN_SESSIONS,
    EXPECTED_CONFIG_SHA256,
    evaluate_session,
    extend_verified_calendar,
    load_verified_calendar,
    load_verified_frozen_config,
    manual_clear_ca_suspension,
    resolve_ca_flagged_position,
)

CONFIG_PATH = Path(__file__).resolve().parent / "frozen_c_baseline_uptrend.json"


def make_uptrend_nifty(n: int) -> tuple[list[str], dict[str, dict[str, float]]]:
    from datetime import date, timedelta
    dates = []
    cur = date(2026, 10, 1)
    while len(dates) < n:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur += timedelta(days=1)
    prices = [100, 102, 105, 103, 101, 100, 99, 101, 104, 108, 106, 104, 106, 109, 112]
    while len(prices) < n:
        prices.append(prices[-1] + 0.5)
    nifty = {d: {"open": p, "high": p + 0.5, "low": p - 0.5, "close": p} for d, p in zip(dates, prices)}
    return dates, nifty


class TestFinalReadinessGate(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg, self.cfg_hash = load_verified_frozen_config(CONFIG_PATH, EXPECTED_CONFIG_SHA256)

    def _fresh_state(self) -> dict:
        return {
            "strategy_id": self.cfg["strategy_id"],
            "strategy_hash": self.cfg_hash,
            "cash_10bps": self.cfg["portfolio"]["initial_capital_inr"],
            "open_positions": [],
            "pending_signals": [],
            "closed_trades": [],
            "ca_suspended_isins": {},
            "processed_dates": {},
            "last_processed_date": None,
        }

    def test_calendar_extension_valid_holiday_unverified_and_special(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cal_path = Path(td) / "cal.json"
            cal_path.write_text(json.dumps({"verified_sessions": ["2026-12-14"]}), encoding="utf-8")

            # 1. Valid future session
            rec1 = extend_verified_calendar(cal_path, "2026-12-15", fetcher=lambda u: (200, b"data"))
            self.assertEqual(rec1["verification_status"], "VERIFIED_TRADING_SESSION")
            self.assertIn("2026-12-15", load_verified_calendar(cal_path))

            # 2. Holiday (404)
            rec2 = extend_verified_calendar(cal_path, "2026-12-25", fetcher=lambda u: (404, b""))
            self.assertEqual(rec2["verification_status"], "HOLIDAY_OR_NON_TRADING_404")
            self.assertNotIn("2026-12-25", load_verified_calendar(cal_path))

            # 3. Unverified error (503)
            rec3 = extend_verified_calendar(cal_path, "2026-12-16", fetcher=lambda u: (503, b""))
            self.assertTrue(rec3["verification_status"].startswith("UNVERIFIED_ERROR"))
            self.assertNotIn("2026-12-16", load_verified_calendar(cal_path))

            # 4. Verified special weekend session
            rec4 = extend_verified_calendar(cal_path, "2026-12-19", fetcher=lambda u: (200, b"special"), is_special_session=True)
            self.assertEqual(rec4["verification_status"], "VERIFIED_TRADING_SESSION")
            self.assertIn("2026-12-19", load_verified_calendar(cal_path))

    def test_20_session_resumption_and_pure_post_event_lookback(self) -> None:
        # 50 sessions: pre-event price = 200.0 (days 0..24), -50% split on day 25 (price = 100.0..102.0)
        # Even after 20 clean post-event sessions (day 45), pre-event high=201.0 must NOT block a post-event breakout at 103.0!
        dates, nifty = make_uptrend_nifty(50)
        bmap = {}
        for i, d in enumerate(dates):
            if i < 25:
                bmap[d] = {"date": d, "isin": "ISIN_R", "symbol": "RESM", "open": 200.0, "high": 201.0, "low": 199.0, "close": 200.0, "volume": 1000, "turnover": 200000.0}
            elif i < 46:
                bmap[d] = {"date": d, "isin": "ISIN_R", "symbol": "RESM", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 2000, "turnover": 200000.0}
            else:
                # Day 46 (21st post-event bar = 20 clean sessions after detection day 25): closes at 103.0 > post-event high 101.0 (< pre-event 201.0!)
                bmap[d] = {"date": d, "isin": "ISIN_R", "symbol": "RESM", "open": 100.0, "high": 104.0, "low": 100.0, "close": 103.0, "volume": 3000, "turnover": 309000.0}

        st = self._fresh_state()
        for idx in range(24, 47):
            st, rep = evaluate_session(dates[: idx + 1], nifty, {"ISIN_R": bmap}, st, self.cfg, self.cfg_hash)
            if idx == 25:
                self.assertEqual(st["ca_suspended_isins"]["ISIN_R"]["status"], "SUSPENDED")
            if idx == 44:  # 19 clean sessions after day 25 -> still SUSPENDED!
                self.assertEqual(st["ca_suspended_isins"]["ISIN_R"]["status"], "SUSPENDED")
            if idx == 45:  # 20th clean session -> RESUMED!
                self.assertEqual(st["ca_suspended_isins"]["ISIN_R"]["status"], "RESUMED")
                self.assertEqual(len(rep["ca_suspensions_resumed"]), 1)
            if idx == 46:
                # Pure post-event breakout at 103.0 must trigger (pre-event 201.0 did NOT leak into breakout or ATR!)
                self.assertEqual(rep["accepted_signals_count"], 1)
                self.assertLess(rep["accepted_signals"][0]["atr_14"], 5.0)

    def test_manual_clearance_enforces_20_sessions(self) -> None:
        dates, nifty = make_uptrend_nifty(35)
        bmap = {
            d: {"date": d, "isin": "ISIN_MC", "symbol": "MC", "open": 50.0 if i >= 25 else 100.0, "high": 51.0 if i >= 25 else 101.0, "low": 49.0 if i >= 25 else 99.0, "close": 50.0 if i >= 25 else 100.0, "volume": 1000, "turnover": 100000.0}
            for i, d in enumerate(dates)
        }
        st = self._fresh_state()
        st, _ = evaluate_session(dates[:26], nifty, {"ISIN_MC": bmap}, st, self.cfg, self.cfg_hash)
        with self.assertRaises(ValueError):
            manual_clear_ca_suspension(st, "ISIN_MC", "alice", "2026-11-10T00:00:00Z", "check", "nse", dates[:30], {"ISIN_MC": bmap})

    def test_open_position_ca_lifecycle_and_resolution(self) -> None:
        dates, nifty = make_uptrend_nifty(40)
        bmap = {}
        for i, d in enumerate(dates):
            if i < 24:
                bmap[d] = {"date": d, "isin": "ISIN_OP", "symbol": "OPCA", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000, "turnover": 100000.0}
            elif i == 24:
                bmap[d] = {"date": d, "isin": "ISIN_OP", "symbol": "OPCA", "open": 100.0, "high": 106.0, "low": 100.0, "close": 105.0, "volume": 2000, "turnover": 210000.0}
            elif i == 25:
                bmap[d] = {"date": d, "isin": "ISIN_OP", "symbol": "OPCA", "open": 105.0, "high": 106.0, "low": 104.0, "close": 105.5, "volume": 1000, "turnover": 105000.0}
            elif i == 26:
                # -50% split while open (normally would hit SL, must NOT close as ordinary LOSS!)
                bmap[d] = {"date": d, "isin": "ISIN_OP", "symbol": "OPCA", "open": 52.0, "high": 53.0, "low": 51.0, "close": 52.5, "volume": 2000, "turnover": 105000.0}
            else:
                # Subsequent bars (even another jump on i==28) must keep it flagged & unresolved past horizon
                p = 25.0 if i >= 28 else 52.5
                bmap[d] = {"date": d, "isin": "ISIN_OP", "symbol": "OPCA", "open": p, "high": p + 1, "low": p - 1, "close": p, "volume": 2000, "turnover": 100000.0}

        st = self._fresh_state()
        for idx in range(24, 37):
            st, rep = evaluate_session(dates[: idx + 1], nifty, {"ISIN_OP": bmap}, st, self.cfg, self.cfg_hash)

        self.assertEqual(len(st["closed_trades"]), 0)
        self.assertEqual(len(st["open_positions"]), 1)
        self.assertEqual(st["open_positions"][0]["status"], "UNRESOLVED_CA_REVIEW_REQUIRED")
        self.assertEqual(st["open_positions"][0]["last_clean_pre_ca_price"], 105.5)

        resolved = resolve_ca_flagged_position(
            st, "ISIN_OP", "alice", "2026-12-15T00:00:00Z", "1:1 bonus verified", "NSE circular", 105.0, dates[36]
        )
        self.assertEqual(resolved["outcome"], "CA_REVIEW_RESOLVED")
        self.assertEqual(len(st["open_positions"]), 0)
        self.assertEqual(len(st["closed_trades"]), 1)


if __name__ == "__main__":
    unittest.main()
