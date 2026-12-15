#!/usr/bin/env python3
"""Unit tests for prospective tracker causality hardening."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prospective_paper_tracker import (  # noqa: E402
    EXPECTED_CONFIG_SHA256,
    evaluate_session,
    load_verified_frozen_config,
)

CONFIG_PATH = Path(__file__).resolve().parent / "frozen_c_baseline_uptrend.json"


def make_uptrend_nifty(dates: list[str]) -> dict[str, dict[str, float]]:
    # Construct clear HH/HL k=2 pivots so last bars are UPTREND
    # 25+ bars with rising swings
    base_prices = [
        100, 102, 105, 103, 101,  # SH1=105 @2
        100, 99, 101, 104, 108,   # SL1=99 @6, SH2=108 @9
        106, 104, 106, 109, 112,  # SL2=104 @11 -> confirmed at 13 -> UPTREND!
    ]
    while len(base_prices) < len(dates):
        base_prices.append(base_prices[-1] + 0.5)
    return {d: {"open": p, "high": p + 0.5, "low": p - 0.5, "close": p} for d, p in zip(dates, base_prices)}


class TestCausalityHardening(unittest.TestCase):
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

    def test_01_frozen_config_hash_verification(self) -> None:
        self.assertEqual(self.cfg_hash, EXPECTED_CONFIG_SHA256)
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.json"
            bad.write_text("{}", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                load_verified_frozen_config(bad, EXPECTED_CONFIG_SHA256)

    def test_02_future_ca_cannot_alter_past_signal(self) -> None:
        dates = [f"2026-11-{i+1:02d}" for i in range(26)]
        nifty = make_uptrend_nifty(dates)
        # Breakout on day 24 (index 24), normal bar on day 24, then -50% split on day 25!
        bmap = {}
        for i, d in enumerate(dates):
            if i < 24:
                bmap[d] = {"date": d, "isin": "ISIN_CA", "symbol": "CASYM", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000, "turnover": 100000.0}
            elif i == 24:
                bmap[d] = {"date": d, "isin": "ISIN_CA", "symbol": "CASYM", "open": 100.0, "high": 106.0, "low": 100.0, "close": 105.0, "volume": 2000, "turnover": 210000.0}
            else:
                bmap[d] = {"date": d, "isin": "ISIN_CA", "symbol": "CASYM", "open": 52.0, "high": 53.0, "low": 51.0, "close": 52.5, "volume": 2000, "turnover": 105000.0}

        # Run as-of day 24 WITH day 25 present in bars_by_isin_date vs WITHOUT day 25
        st1, rep1 = evaluate_session(dates[:25], nifty, {"ISIN_CA": bmap}, self._fresh_state(), self.cfg, self.cfg_hash)
        bmap_no_future = {k: v for k, v in bmap.items() if k < dates[25]}
        st2, rep2 = evaluate_session(dates[:25], nifty, {"ISIN_CA": bmap_no_future}, self._fresh_state(), self.cfg, self.cfg_hash)
        self.assertEqual(rep1["accepted_signals_count"], 1)
        self.assertEqual(rep1["accepted_signals"], rep2["accepted_signals"])

    def test_03_detection_date_suspends_new_signals_and_flags_open_position(self) -> None:
        dates = [f"2026-11-{i+1:02d}" for i in range(27)]
        nifty = make_uptrend_nifty(dates)
        bmap = {}
        for i, d in enumerate(dates):
            if i < 24:
                bmap[d] = {"date": d, "isin": "ISIN_CA", "symbol": "CASYM", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000, "turnover": 100000.0}
            elif i == 24:
                bmap[d] = {"date": d, "isin": "ISIN_CA", "symbol": "CASYM", "open": 100.0, "high": 106.0, "low": 100.0, "close": 105.0, "volume": 2000, "turnover": 210000.0}
            elif i == 25:
                # Normal entry day 25
                bmap[d] = {"date": d, "isin": "ISIN_CA", "symbol": "CASYM", "open": 105.0, "high": 106.0, "low": 104.0, "close": 105.5, "volume": 1000, "turnover": 105000.0}
            else:
                # Day 26: -50% split while position is OPEN!
                bmap[d] = {"date": d, "isin": "ISIN_CA", "symbol": "CASYM", "open": 52.0, "high": 53.0, "low": 51.0, "close": 52.5, "volume": 2000, "turnover": 105000.0}

        st = self._fresh_state()
        st, _ = evaluate_session(dates[:25], nifty, {"ISIN_CA": bmap}, st, self.cfg, self.cfg_hash)
        st, _ = evaluate_session(dates[:26], nifty, {"ISIN_CA": bmap}, st, self.cfg, self.cfg_hash)
        self.assertEqual(len(st["open_positions"]), 1)

        st, rep26 = evaluate_session(dates[:27], nifty, {"ISIN_CA": bmap}, st, self.cfg, self.cfg_hash)
        self.assertEqual(len(rep26["ca_events_detected"]), 1)
        self.assertEqual(rep26["universe_reconciliation"]["excluded_ca_suspended"], 1)
        self.assertEqual(len(rep26["ca_flagged_open_positions"]), 1)
        self.assertEqual(st["ca_suspended_isins"]["ISIN_CA"]["status"], "SUSPENDED")

    def test_04_weekend_special_session_accepted_and_unverified_rejected(self) -> None:
        dates = [f"2026-11-{i+1:02d}" for i in range(24)] + ["2026-11-08"]
        dates = sorted(set(dates))
        nifty = make_uptrend_nifty(dates)
        cal = set(dates)
        _, rep = evaluate_session(dates, nifty, {}, self._fresh_state(), self.cfg, self.cfg_hash, verified_calendar=cal)
        self.assertEqual(rep["session_date"], dates[-1])

        cal_missing = cal - {dates[-1]}
        with self.assertRaises(ValueError):
            evaluate_session(dates, nifty, {}, self._fresh_state(), self.cfg, self.cfg_hash, verified_calendar=cal_missing)

    def test_05_universe_count_vs_top100_selection(self) -> None:
        dates = [f"2026-11-{i+1:02d}" for i in range(25)]
        nifty = make_uptrend_nifty(dates)
        bars_by_isin = {}
        for idx in range(120):
            isin = f"ISIN{idx:03d}"
            bars_by_isin[isin] = {
                d: {"date": d, "isin": isin, "symbol": f"S{idx:03d}", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000, "turnover": float(100000 + idx)}
                for d in dates
            }
        _, rep = evaluate_session(dates, nifty, bars_by_isin, self._fresh_state(), self.cfg, self.cfg_hash)
        u = rep["universe_reconciliation"]
        self.assertEqual(u["total_valid_eq_isins"], 120)
        self.assertEqual(u["eligible_18_of_20_isins"], 120)
        self.assertEqual(u["actual_top_100_selected"], 100)
        self.assertEqual(u["selected_isins_scanned"], 100)

    def test_06_idempotent_rerun_and_immutable_prior_observation(self) -> None:
        dates = [f"2026-11-{i+1:02d}" for i in range(25)]
        nifty = make_uptrend_nifty(dates)
        bmap = {d: {"date": d, "isin": "ISIN_1", "symbol": "SYM1", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000, "turnover": 100000.0} for d in dates}
        st = self._fresh_state()
        st, rep1 = evaluate_session(dates, nifty, {"ISIN_1": bmap}, st, self.cfg, self.cfg_hash)
        self.assertFalse(rep1["idempotent_skip"])

        # Mutate input bar and rerun same date -> must return immutable cached observation
        bmap_mut = copy.deepcopy(bmap)
        bmap_mut[dates[-1]]["close"] = 999.0
        st, rep2 = evaluate_session(dates, nifty, {"ISIN_1": bmap_mut}, st, self.cfg, self.cfg_hash)
        self.assertTrue(rep2["idempotent_skip"])
        self.assertEqual(rep2["universe_reconciliation"], rep1["universe_reconciliation"])


if __name__ == "__main__":
    unittest.main()
