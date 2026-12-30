"""Deterministic unit, API, and frontend tests for Trade Decision Timing & Actionability."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from backend.app.config.paths import resolve_research_data_root
from backend.app.core.decision_timing import (
    DECISION_TIMING_STATES,
    build_stock_decision_timing,
    evaluate_intraday_decision_timing,
    evaluate_swing_decision_timing,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler


def _make_1m_bars(count: int, *, start_price: float = 100.0, step: float = 0.05, closed: bool = True) -> list:
    base_dt = datetime(2026, 12, 30, 9, 15, 0)
    out = []
    px = start_price
    for i in range(count):
        ts = (base_dt + timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%S+05:30")
        o = round(px, 2)
        c = round(px + step, 2)
        h = round(max(o, c) + 0.1, 2)
        l = round(min(o, c) - 0.1, 2)
        out.append({
            "timestamp": ts,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": 1000 + i * 10,
            "is_closed": closed,
        })
        px = c
    return out


class TestDecisionTiming(unittest.TestCase):
    def test_01_all_six_swing_decision_states_and_non_fabrication(self) -> None:
        # 1. INSUFFICIENT DATA
        ins = evaluate_swing_decision_timing(
            symbol="TEST",
            lifecycle_state="INSUFFICIENT_DATA",
            market_regime="UPTREND",
            data_freshness="HISTORICAL_EOD",
            session_date="2026-12-28",
            breakout_status="NONE",
            last_price=100.0,
            sma_20=98.0,
            rs_20d=2.0,
            vol_ratio=1.5,
            deliv_pct=50.0,
        )
        self.assertEqual(ins["decision_state"], "INSUFFICIENT DATA")

        # 2. THESIS INVALIDATED
        inv = evaluate_swing_decision_timing(
            symbol="TEST",
            lifecycle_state="INVALIDATED",
            market_regime="DOWNTREND",
            data_freshness="HISTORICAL_EOD",
            session_date="2026-12-28",
            breakout_status="NONE",
            last_price=90.0,
            sma_20=100.0,
            rs_20d=-6.0,
            vol_ratio=1.1,
            deliv_pct=40.0,
        )
        self.assertEqual(inv["decision_state"], "THESIS INVALIDATED")

        # 3. THESIS WEAKENING
        wk = evaluate_swing_decision_timing(
            symbol="TEST",
            lifecycle_state="WEAKENING",
            market_regime="UPTREND",
            data_freshness="HISTORICAL_EOD",
            session_date="2026-12-28",
            breakout_status="NONE",
            last_price=99.0,
            sma_20=100.0,
            rs_20d=1.0,
            vol_ratio=0.9,
            deliv_pct=40.0,
        )
        self.assertEqual(wk["decision_state"], "THESIS WEAKENING")

        # 4. ENTRY CONDITIONS MET
        ent = evaluate_swing_decision_timing(
            symbol="TEST",
            lifecycle_state="CONFIRMED",
            market_regime="UPTREND",
            data_freshness="HISTORICAL_EOD",
            session_date="2026-12-28",
            breakout_status="CONFIRMED_20D_HIGH_BREAKOUT",
            last_price=110.0,
            sma_20=100.0,
            rs_20d=4.5,
            vol_ratio=1.5,
            deliv_pct=55.0,
            rsi_14=60.0,
        )
        self.assertEqual(ent["decision_state"], "ENTRY CONDITIONS MET")

        # 5. SETUP DEVELOPING (constructive structure, missing volume confirmation)
        dev = evaluate_swing_decision_timing(
            symbol="TEST",
            lifecycle_state="DEVELOPING",
            market_regime="DOWNTREND",
            data_freshness="HISTORICAL_EOD",
            session_date="2026-12-28",
            breakout_status="APPROACHING_BREAKOUT",
            last_price=105.0,
            sma_20=100.0,
            rs_20d=2.0,
            vol_ratio=0.6,
            deliv_pct=50.0,
        )
        self.assertEqual(dev["decision_state"], "SETUP DEVELOPING")

        # 6. WAIT (developing lifecycle but negative RS + below SMA / low liquidity)
        wait = evaluate_swing_decision_timing(
            symbol="TEST",
            lifecycle_state="DEVELOPING",
            market_regime="DOWNTREND",
            data_freshness="HISTORICAL_EOD",
            session_date="2026-12-28",
            breakout_status="NONE",
            last_price=99.0,
            sma_20=100.0,
            rs_20d=-1.5,
            vol_ratio=None,
            deliv_pct=None,
        )
        self.assertEqual(wait["decision_state"], "WAIT")

        for item in (ins, inv, wk, ent, dev, wait):
            self.assertIn(item["decision_state"], DECISION_TIMING_STATES)
            self.assertIsNone(item["stop_loss_reference"])
            self.assertIsNone(item["target_reference"])
            self.assertIsNone(item["calibrated_probability"])
            self.assertFalse(item["order_execution_enabled"])

    def test_02_stale_and_missing_evidence_gates(self) -> None:
        stale = evaluate_swing_decision_timing(
            symbol="STALECO",
            lifecycle_state="CONFIRMED",
            market_regime="UPTREND",
            data_freshness="STALE",
            session_date="2026-12-28",
            breakout_status="CONFIRMED_20D_HIGH_BREAKOUT",
            last_price=110.0,
            sma_20=100.0,
            rs_20d=5.0,
            vol_ratio=2.0,
            deliv_pct=60.0,
        )
        self.assertEqual(stale["decision_state"], "INSUFFICIENT DATA")

        missing_vol_rs = evaluate_swing_decision_timing(
            symbol="NOVOLRS",
            lifecycle_state="CONFIRMED",
            market_regime="UPTREND",
            data_freshness="HISTORICAL_EOD",
            session_date="2026-12-28",
            breakout_status="CONFIRMED_20D_HIGH_BREAKOUT",
            last_price=110.0,
            sma_20=100.0,
            rs_20d=None,
            vol_ratio=None,
            deliv_pct=None,
        )
        self.assertNotEqual(missing_vol_rs["decision_state"], "ENTRY CONDITIONS MET")

    def test_03_intraday_requires_actual_live_closed_equity_candles(self) -> None:
        # Absent equity candles -> INSUFFICIENT DATA
        no_bars = evaluate_intraday_decision_timing(
            symbol="RELIANCE",
            intraday_1m_bars=[],
            higher_tf_regime="UPTREND",
            daily_lifecycle_state="CONFIRMED",
            data_freshness="LIVE",
            in_trading_hours=True,
            source_provenance="WEBSOCKET_V2_LIVE",
        )
        self.assertEqual(no_bars["decision_state"], "INSUFFICIENT DATA")

        # Stale feed -> INSUFFICIENT DATA
        bars_120 = _make_1m_bars(120)
        stale_intra = evaluate_intraday_decision_timing(
            symbol="RELIANCE",
            intraday_1m_bars=bars_120,
            higher_tf_regime="UPTREND",
            daily_lifecycle_state="CONFIRMED",
            data_freshness="STALE",
            in_trading_hours=True,
        )
        self.assertEqual(stale_intra["decision_state"], "INSUFFICIENT DATA")

        # Incomplete 1m bars excluded -> WAIT during trading hours
        unclosed = _make_1m_bars(120, closed=False)
        unclosed_res = evaluate_intraday_decision_timing(
            symbol="RELIANCE",
            intraday_1m_bars=unclosed,
            higher_tf_regime="UPTREND",
            daily_lifecycle_state="CONFIRMED",
            data_freshness="LIVE",
            in_trading_hours=True,
            source_provenance="WEBSOCKET_V2_LIVE",
        )
        self.assertEqual(unclosed_res["decision_state"], "WAIT")
        self.assertEqual(unclosed_res["closed_5m_bars"], 0)

        # Genuine LIVE closed 1m->5m/15m bars in UPTREND -> ENTRY CONDITIONS MET
        live_ok = evaluate_intraday_decision_timing(
            symbol="RELIANCE",
            intraday_1m_bars=bars_120,
            higher_tf_regime="UPTREND",
            daily_lifecycle_state="CONFIRMED",
            data_freshness="LIVE",
            in_trading_hours=True,
            source_provenance="WEBSOCKET_V2_LIVE",
        )
        self.assertEqual(live_ok["decision_state"], "ENTRY CONDITIONS MET")
        self.assertGreaterEqual(live_ok["closed_5m_bars"], 20)
        self.assertGreaterEqual(live_ok["closed_15m_bars"], 6)
        self.assertIsNone(live_ok["stop_loss_reference"])
        self.assertFalse(live_ok["order_execution_enabled"])

        # Conflicting higher-TF DOWNTREND blocks intraday ENTRY CONDITIONS MET
        dt_blocked = evaluate_intraday_decision_timing(
            symbol="RELIANCE",
            intraday_1m_bars=bars_120,
            higher_tf_regime="DOWNTREND",
            daily_lifecycle_state="DEVELOPING",
            data_freshness="LIVE",
            in_trading_hours=True,
            source_provenance="WEBSOCKET_V2_LIVE",
        )
        self.assertEqual(dt_blocked["decision_state"], "SETUP DEVELOPING")

    def test_04_api_and_frontend_integration(self) -> None:
        data_root = resolve_research_data_root()
        if not (data_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 local archive not present")
        rt = TradeLensAppRuntime()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_api_handler(rt))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?symbol=3BBLACKBIO", timeout=15) as r:
                body = json.loads(r.read().decode("utf-8"))
                dt = body["assessments"][0]["decision_timing"]
                self.assertIn(dt["primary_decision_state"], DECISION_TIMING_STATES)
                self.assertEqual(dt["swing"]["data_freshness"], "HISTORICAL_EOD")
                self.assertIsNone(dt["swing"]["stop_loss_reference"])
                self.assertFalse(dt["order_execution_enabled"])

            with urlopen(f"http://127.0.0.1:{port}/api/recommendations/equities?limit=5", timeout=15) as r:
                eq = json.loads(r.read().decode("utf-8"))
                first = (eq.get("watch_candidates") or eq.get("rejected_samples") or [])[0]
                self.assertIn("decision_timing", first)
                self.assertFalse(first["decision_timing"]["swing"]["order_execution_enabled"])

            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?symbol=ZZZZNOTREAL", timeout=15) as r:
                unk = json.loads(r.read().decode("utf-8"))
                self.assertEqual(unk["assessments"][0]["decision_timing"]["primary_decision_state"], "INSUFFICIENT DATA")

            with self.assertRaises(HTTPError) as ctx:
                urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?offset=-1", timeout=10)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            srv.shutdown()
            srv.server_close()

        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        for tok in ("decision_timing", "Blocking conditions:", "Intraday gate:"):
            self.assertIn(tok, html)
        scripts = re.findall(r"<script(?![^>]*src=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
        env = dict(os.environ)
        env["PATH"] = f"/opt/homebrew/bin:{env.get('PATH', '')}"
        with tempfile.TemporaryDirectory() as tmp:
            for idx, scr in enumerate(scripts):
                jf = Path(tmp) / f"inline_{idx}.js"
                jf.write_text(scr, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(jf)], capture_output=True, text=True, env=env, check=False)
                self.assertEqual(chk.returncode, 0, f"JS syntax error in script {idx}: {chk.stderr}")
