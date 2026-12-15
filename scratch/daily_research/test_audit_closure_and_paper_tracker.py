#!/usr/bin/env python3
"""
Isolated unit tests closing audit coverage gaps and verifying the prospective
EOD paper tracker (without modifying test_corrected_walk_forward.py).
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prospective_paper_tracker import (  # noqa: E402
    causal_nifty_regime,
    config_sha256,
    evaluate_session,
)
from run_corrected_walk_forward import (  # noqa: E402
    classify_nifty_regimes,
    run_portfolio_simulation,
)


class TestAuditClosureEdgeCases(unittest.TestCase):
    def _make_dates(self, n: int) -> list[str]:
        return [f"2025-03-{i+1:02d}" for i in range(n)]

    def test_expired_horizon_exits_at_10th_session_close(self) -> None:
        dates = self._make_dates(35)
        bmap = {}
        for i, d in enumerate(dates):
            if i <= 19:
                bmap[d] = {"date": d, "isin": "ISIN_E", "symbol": "EXP", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000, "turnover": 100000.0}
            elif i == 20:
                bmap[d] = {"date": d, "isin": "ISIN_E", "symbol": "EXP", "open": 100.0, "high": 106.0, "low": 100.0, "close": 105.0, "volume": 2000, "turnover": 210000.0}
            elif i == 30:
                # 10th session after entry (entry=21, 10th session=30): close=107.0 -> EXPIRED_HORIZON
                bmap[d] = {"date": d, "isin": "ISIN_E", "symbol": "EXP", "open": 105.0, "high": 107.5, "low": 104.5, "close": 107.0, "volume": 1000, "turnover": 107000.0}
            else:
                bmap[d] = {"date": d, "isin": "ISIN_E", "symbol": "EXP", "open": 105.0, "high": 105.5, "low": 104.5, "close": 105.0, "volume": 1000, "turnover": 105000.0}

        reg = {d: "UPTREND" for d in dates}
        res = run_portfolio_simulation(dates, {"ISIN_E": bmap}, {}, reg, start_idx=20, end_idx=34, cost_bps=10.0)
        self.assertEqual(res["summary"]["closed_trades"], 1)
        tr = res["closed_trades"][0]
        self.assertEqual(tr["outcome"], "EXPIRED_HORIZON")
        self.assertEqual(tr["holding_bars"], 10)
        self.assertEqual(tr["exit_price"], 107.0)

    def test_missing_next_bar_skips_entry(self) -> None:
        dates = self._make_dates(30)
        bmap = {}
        for i, d in enumerate(dates):
            if i == 21:
                continue  # Missing next-session open bar!
            c = 105.0 if i == 20 else 100.0
            h = 106.0 if i == 20 else 101.0
            bmap[d] = {"date": d, "isin": "ISIN_M", "symbol": "MISS", "open": 100.0, "high": h, "low": 99.0, "close": c, "volume": 1000, "turnover": 100000.0}
        reg = {d: "UPTREND" for d in dates}
        res = run_portfolio_simulation(dates, {"ISIN_M": bmap}, {}, reg, start_idx=20, end_idx=29, cost_bps=10.0)
        self.assertEqual(res["summary"]["closed_trades"], 0)
        self.assertEqual(res["summary"]["skipped_missing_next_bar"], 1)

    def test_isin_rename_continuity(self) -> None:
        dates = self._make_dates(35)
        bmap = {}
        for i, d in enumerate(dates):
            sym = "OLDNAME" if i < 15 else "NEWNAME"
            c = 105.0 if i == 20 else 100.0
            h = 106.0 if i == 20 else 101.0
            bmap[d] = {"date": d, "isin": "INE214T01019", "symbol": sym, "open": 100.0, "high": h, "low": 99.0, "close": c, "volume": 1000, "turnover": 100000.0}
        reg = {d: "UPTREND" for d in dates}
        res = run_portfolio_simulation(dates, {"INE214T01019": bmap}, {}, reg, start_idx=20, end_idx=34, cost_bps=10.0)
        self.assertEqual(res["summary"]["closed_trades"], 1)
        self.assertEqual(res["closed_trades"][0]["symbol"], "NEWNAME")

    def test_deterministic_turnover_and_symbol_tie_breaking(self) -> None:
        dates = self._make_dates(35)
        bars_by_isin = {}
        # 2 symbols with identical turnover, ZZZ vs AAA -> AAA must win the single slot!
        for sym, isin in [("ZZZ", "ISIN_Z"), ("AAA", "ISIN_A")]:
            bmap = {}
            for i, d in enumerate(dates):
                c = 105.0 if i == 20 else 100.0
                h = 106.0 if i == 20 else 101.0
                bmap[d] = {"date": d, "isin": isin, "symbol": sym, "open": 100.0, "high": h, "low": 99.0, "close": c, "volume": 1000, "turnover": 500000.0}
            bars_by_isin[isin] = bmap
        reg = {d: "UPTREND" for d in dates}
        res = run_portfolio_simulation(dates, bars_by_isin, {}, reg, start_idx=20, end_idx=34, cost_bps=10.0, max_slots=1)
        self.assertEqual(res["summary"]["closed_trades"], 1)
        self.assertEqual(res["summary"]["skipped_capacity"], 1)
        self.assertEqual(res["closed_trades"][0]["symbol"], "AAA")

    def test_transition_regime_classification(self) -> None:
        # Build synthetic Nifty 50 series: UPTREND pivots then lower-high/lower-low pivot -> TRANSITION
        # Construct 20 bars with clear swings
        prices = [
            100, 102, 105, 102, 100,  # SH1=105 @ idx 2
            101, 98, 101, 104, 108,   # SL1=98 @ idx 6, SH2=108 @ idx 9
            105, 102, 104, 106, 104,  # SL2=102 @ idx 11 (confirmed at 13 -> UPTREND!), SH3=106 @ idx 13 (<108)
            101, 99, 96, 99, 101,     # SL3=96 @ idx 17 (<102, confirmed at 19 -> DOWNTREND -> TRANSITION!)
        ]
        dates = self._make_dates(len(prices))
        nifty = {d: {"open": p, "high": p + 0.5, "low": p - 0.5, "close": p} for d, p in zip(dates, prices)}
        reg_map = classify_nifty_regimes(dates, nifty)
        self.assertIn("UPTREND", reg_map.values())
        self.assertIn("TRANSITION", reg_map.values())
        self.assertEqual(causal_nifty_regime(dates, nifty), reg_map[dates[-1]])


class TestProspectivePaperTracker(unittest.TestCase):
    def test_no_trade_when_regime_not_uptrend(self) -> None:
        cfg_path = Path(__file__).resolve().parent / "frozen_c_baseline_uptrend.json"
        cfg = json.loads(cfg_path.read_text())
        cfg_hash = config_sha256(cfg_path)
        dates = [f"2025-04-{i+1:02d}" for i in range(25)]
        nifty = {d: {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0} for d in dates}
        bmap = {
            d: {
                "date": d, "isin": "ISIN_T", "symbol": "TEST",
                "open": 100.0, "high": 106.0 if i == 24 else 101.0,
                "low": 99.0, "close": 105.0 if i == 24 else 100.0,
                "volume": 1000, "turnover": 100000.0,
            }
            for i, d in enumerate(dates)
        }
        state = {"strategy_id": cfg["strategy_id"], "strategy_hash": cfg_hash, "cash_10bps": 1000000.0, "open_positions": [], "pending_signals": [], "closed_trades": [], "last_processed_date": None}
        _, rep = evaluate_session(dates, nifty, {"ISIN_T": bmap}, state, cfg, cfg_hash)
        self.assertEqual(rep["trade_decision"], "NO TRADE")
        self.assertEqual(rep["raw_breakout_signals_count"], 1)
        self.assertEqual(rep["accepted_signals_count"], 0)
        self.assertEqual(rep["rejected_by_regime_count"], 1)


if __name__ == "__main__":
    unittest.main()
