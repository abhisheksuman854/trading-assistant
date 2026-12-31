"""Deterministic tests for Broker-Agnostic Market Data Router & Adapter Contract."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Sequence
from urllib.request import urlopen

from backend.app.core.market_data_router import (
    IST,
    MarketDataSourceRouter,
    NormalizedMarketObservation,
    RouterCapabilityState,
    build_broker_capability_matrix,
    classify_nse_market_session,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler


class _MockAdapter:
    def __init__(self, provider_id: str, quotes: Dict[str, NormalizedMarketObservation]) -> None:
        self.provider_id = provider_id
        self._quotes = quotes

    def get_connection_status(self) -> Dict[str, Any]:
        return {"provider_id": self.provider_id, "authenticated": True}

    def get_capabilities(self) -> Dict[str, RouterCapabilityState]:
        return {"live_quote": RouterCapabilityState.AVAILABLE}

    def get_quote(self, symbol: str) -> NormalizedMarketObservation:
        if symbol in self._quotes:
            return self._quotes[symbol]
        return NormalizedMarketObservation(
            symbol=symbol,
            exchange="NSE",
            price=None,
            ohlcv=None,
            broker_id=self.provider_id,
            source_type=f"{self.provider_id.upper()}_UNAVAILABLE",
            exchange_timestamp=None,
            observation_timestamp=None,
            exchange_session_date=None,
            candle_interval=None,
            is_completed=False,
            freshness="UNAVAILABLE",
            error_reason="SYMBOL_NOT_SUBSCRIBED_OR_UNSUPPORTED",
        )

    def get_historical_candles(self, symbol: str, interval: str, from_date: str, to_date: str) -> Dict[str, Any]:
        return {"candles": []}

    def subscribe_quotes(self, symbols: Sequence[str]) -> Dict[str, Any]:
        return {"subscribed": list(symbols)}

    def unsubscribe_quotes(self, symbols: Sequence[str]) -> Dict[str, Any]:
        return {"unsubscribed": list(symbols)}

    def get_last_completed_session(self, symbol: str) -> NormalizedMarketObservation:
        return self.get_quote(symbol)


def _sample_matrix(*, angel_authed: bool = True, angel_ws: bool = True, zerodha_authed: bool = False) -> Dict[str, Dict[str, Any]]:
    providers = [
        {
            "provider_id": "angel_one",
            "display_name": "Angel One SmartAPI",
            "connection_state": "CONNECTED" if angel_authed else "AUTH_REQUIRED",
            "authenticated": angel_authed,
            "data_connected": angel_ws,
            "capabilities": {
                "authentication": "SUPPORTED",
                "live_quotes": "SUPPORTED",
                "websocket_ticks": "SUPPORTED",
                "historical_candles": "SUPPORTED",
            },
            "last_known_data_timestamp": "2026-12-30T11:30:00+05:30" if angel_ws else None,
            "diagnostics": {"subscribed_instrument_count": 54 if angel_ws else 0, "freshness_status": "FRESH" if angel_ws else "UNAVAILABLE"},
        },
        {
            "provider_id": "groww",
            "display_name": "Groww",
            "connection_state": "AUTH_REQUIRED",
            "authenticated": False,
            "data_connected": False,
            "capabilities": {"authentication": "SUPPORTED", "live_quotes": "NOT_CONFIGURED"},
        },
        {
            "provider_id": "zerodha",
            "display_name": "Zerodha Kite",
            "connection_state": "CONNECTED" if zerodha_authed else "NOT_CONFIGURED",
            "authenticated": zerodha_authed,
            "data_connected": False,
            "capabilities": {"authentication": "NOT_CONFIGURED", "live_quotes": "NOT_CONFIGURED"},
        },
    ]
    return build_broker_capability_matrix(providers)


class TestMarketDataRouter(unittest.TestCase):
    def test_01_ist_market_session_boundaries(self) -> None:
        self.assertEqual(classify_nse_market_session(datetime(2026, 12, 30, 9, 0, tzinfo=IST)), "PRE_MARKET")
        self.assertEqual(classify_nse_market_session(datetime(2026, 12, 30, 11, 30, tzinfo=IST)), "REGULAR_MARKET_HOURS")
        self.assertEqual(classify_nse_market_session(datetime(2026, 12, 30, 16, 0, tzinfo=IST)), "POST_MARKET_PRE_EOD")
        # Weekend
        self.assertEqual(classify_nse_market_session(datetime(2026, 12, 27, 12, 0, tzinfo=IST)), "MARKET_CLOSED")

    def test_02_no_cross_broker_silent_substitution(self) -> None:
        # Even when Angel One is authenticated and live, selecting Zerodha or Groww must NOT switch to Angel One
        matrix = _sample_matrix(angel_authed=True, angel_ws=True, zerodha_authed=False)
        for sel in ("zerodha", "groww"):
            router = MarketDataSourceRouter(
                selected_broker=sel,
                capability_matrix=matrix,
                eod_latest_session="2026-12-28",
                now_ist=datetime(2026, 12, 30, 11, 30, tzinfo=IST),
            )
            st = router.resolve_global_status()
            self.assertEqual(st["selected_broker"], sel)
            self.assertFalse(st["live_available"])
            self.assertFalse(st["cross_broker_fallback_used"])
            self.assertIsNone(st["active_live_source"])
            self.assertEqual(st["historical_fallback"]["source"], "PUBLIC_NSE_EOD")

    def test_03_live_routing_vs_unsupported_symbol_never_mixes_eod_as_live(self) -> None:
        matrix = _sample_matrix(angel_authed=True, angel_ws=True)
        adapter = _MockAdapter(
            "angel_one",
            {
                "RELIANCE": NormalizedMarketObservation(
                    symbol="RELIANCE",
                    exchange="NSE",
                    price=1220.7,
                    ohlcv=None,
                    broker_id="angel_one",
                    source_type="ANGEL_ONE_WEBSOCKET_V2",
                    exchange_timestamp="2026-12-30T11:30:00+05:30",
                    observation_timestamp="2026-12-30T11:30:00+05:30",
                    exchange_session_date="2026-12-30",
                    candle_interval="1m",
                    is_completed=False,
                    freshness="LIVE",
                )
            },
        )
        router = MarketDataSourceRouter(
            selected_broker="angel_one",
            capability_matrix=matrix,
            eod_latest_session="2026-12-28",
            now_ist=datetime(2026, 12, 30, 11, 30, tzinfo=IST),
        )
        rel = router.route_symbol_observation(symbol="RELIANCE", adapter=adapter, eod_price=1210.0)
        self.assertEqual(rel["price_provenance"]["data_freshness"], "LIVE")
        self.assertEqual(rel["price_provenance"]["price"], 1220.7)
        self.assertFalse(rel["historical_fallback_used"])

        # Unsupported symbol (CUPID) during live hours -> UNAVAILABLE, NOT EOD disguised as LIVE
        cupid = router.route_symbol_observation(symbol="CUPID", adapter=adapter, eod_price=373.65)
        self.assertEqual(cupid["price_provenance"]["data_freshness"], "UNAVAILABLE")
        self.assertIsNone(cupid["price_provenance"]["price"])
        self.assertEqual(cupid["live_data_unavailable_reason"], "SYMBOL_NOT_SUBSCRIBED_OR_UNSUPPORTED")
        self.assertEqual(cupid["historical_fallback_price"], 373.65)

    def test_04_post_market_and_unauthenticated_fallback_provenance(self) -> None:
        matrix = _sample_matrix(angel_authed=False, angel_ws=False)
        router = MarketDataSourceRouter(
            selected_broker="angel_one",
            capability_matrix=matrix,
            eod_latest_session="2026-12-28",
            now_ist=datetime(2026, 12, 30, 16, 0, tzinfo=IST),
        )
        st = router.resolve_global_status()
        self.assertEqual(st["market_session"], "POST_MARKET_PRE_EOD")
        self.assertFalse(st["live_available"])
        self.assertFalse(st["order_execution_enabled"])

        obs = router.route_symbol_observation(symbol="CUPID", eod_price=373.65)
        self.assertEqual(obs["price_provenance"]["data_freshness"], "HISTORICAL_EOD")
        self.assertEqual(obs["price_provenance"]["exchange_session_date"], "2026-12-28")
        self.assertIsNone(obs["price_provenance"]["observation_timestamp"])

    def test_05_api_brokers_status_and_frontend_syntax(self) -> None:
        rt = TradeLensAppRuntime()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_api_handler(rt))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/brokers/status", timeout=15) as r:
                body = json.loads(r.read().decode("utf-8"))
                self.assertFalse(body["order_execution_enabled"])
                self.assertIn("market_data_routing", body)
                mdr = body["market_data_routing"]
                self.assertIn("status", mdr)
                self.assertIn("capability_matrix", mdr)
                self.assertFalse(mdr["status"]["cross_broker_fallback_used"])
        finally:
            srv.shutdown()
            srv.server_close()

        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Selected Market-Data Broker:", html)
        scripts = re.findall(r"<script(?![^>]*src=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
        env = dict(os.environ)
        env["PATH"] = f"/opt/homebrew/bin:{env.get('PATH', '')}"
        with tempfile.TemporaryDirectory() as tmp:
            for idx, scr in enumerate(scripts):
                jf = Path(tmp) / f"inline_{idx}.js"
                jf.write_text(scr, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(jf)], capture_output=True, text=True, env=env, check=False)
                self.assertEqual(chk.returncode, 0, f"JS syntax error in script {idx}: {chk.stderr}")

    def test_06_brokers_status_historical_fallback_validated_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rt = TradeLensAppRuntime(state_dir=Path(tmpdir))
            payload = rt.get_brokers_status_payload()
        st = payload["market_data_routing"]["status"]
        fb = st["historical_fallback"]
        self.assertEqual(fb["source"], "PUBLIC_NSE_EOD")
        self.assertEqual(fb["archive_source"], "candidate_34")
        self.assertEqual(fb["exchange_session_date"], "2026-12-28")
        self.assertEqual(fb["data_freshness"], "HISTORICAL_EOD")
        self.assertEqual(st["exchange_session_date"], "2026-12-28")
        self.assertFalse(st["cross_broker_fallback_used"])
        self.assertIsNone(st["selected_broker"])

        class _InvalidEodService:
            def _paths(self):
                p = Path("/nonexistent/eod")
                return p, p, p

            def get_sync_status(self, **kwargs: Any) -> Dict[str, Any]:
                return {
                    "validation_status": "UNAVAILABLE",
                    "last_imported_session_date": None,
                    "last_validated_session_date": "2026-12-28",
                }

        orig_get_svc = rt.get_public_nse_eod_service
        try:
            rt.get_public_nse_eod_service = lambda archive_source="original_10": _InvalidEodService()  # type: ignore[method-assign]
            bad_payload = rt.get_brokers_status_payload()
        finally:
            rt.get_public_nse_eod_service = orig_get_svc  # type: ignore[method-assign]

        bad_st = bad_payload["market_data_routing"]["status"]
        bad_fb = bad_st["historical_fallback"]
        self.assertEqual(bad_fb["source"], "PUBLIC_NSE_EOD")
        self.assertIsNone(bad_fb["exchange_session_date"])
        self.assertEqual(bad_fb["data_freshness"], "UNAVAILABLE")
        self.assertFalse(bad_st["cross_broker_fallback_used"])

    def test_07_frontend_market_intelligence_kpi_refresh_and_error_handling(self) -> None:
        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        start = html.index("async function loadMarketIntelligence()")
        end = html.index("function renderMarketIntelligenceTable()")
        fn_src = html[start:end]

        node_script = f"""
const assert = require('assert');
const elements = new Map();
function makeEl(id) {{
  const el = {{
    id,
    textContent: '',
    innerHTML: '',
    value: '',
    disabled: false,
    options: [],
    children: [],
    classList: {{ add() {{}}, remove() {{}} }},
    appendChild(c) {{ this.children.push(c); this.options.push(c); }},
    addEventListener() {{}},
  }};
  elements.set(id, el);
  return el;
}}
for (const id of [
  'miStatusBadge', 'miDateRangeBadge', 'miFreshnessBanner', 'miArchiveSelect',
  'miDateSelect', 'miLimitSelect', 'miRefreshBtn', 'miShortlistBody', 'miIndexContext',
  'compactEodPill', 'compactEodDate', 'miKpiNifty50', 'miKpiBankNifty', 'miKpiAdvances',
  'miKpiDeclines', 'miKpiSma20', 'miAdvDec', 'miAdRatio', 'miSmaBreadth', 'miSmaDetail',
  'miHighLow', 'miHighLowDetail', 'miCoverage', 'miCoverageDetail', 'miAvoidWatchBody',
  'miEtfBody', 'miMethodologyBody', 'miRetryBtn'
]) makeEl(id);
elements.get('miArchiveSelect').value = 'candidate_34';
const document = {{
  getElementById: (id) => elements.get(id) || null,
  createElement: () => ({{ value: '', textContent: '' }}),
}};
let miRequestSeq = 0;
let miLastArchiveSource = null;
let miLatestReport = null;
let failNext = false;
const escapeHtml = (s) => String(s ?? '');
const explainReasonCode = (s) => String(s ?? '');
const renderSkeletonRows = () => '';
const clearMarketIntelligenceDetail = () => {{}};
const renderBeginnerIntelligencePanels = () => {{}};
const renderMarketIntelligenceTable = () => {{}};
const renderMarketMovers = () => {{}};
async function apiFetch() {{
  if (failNext) return {{ ok: false, status: 500 }};
  return {{
    ok: true,
    status: 200,
    json: async () => ({{
      status: 'AVAILABLE',
      archive_source: 'candidate_34',
      session_date: '2026-12-28',
      available_dates: ['2026-12-28'],
      date_range: {{ start: '2026-11-04', end: '2026-12-28' }},
      freshness_notice: 'Historical EOD',
      market_overview: {{
        advances: 612,
        declines: 890,
        unchanged: 3,
        advance_decline_ratio: 0.69,
        pct_advancing: 40.66,
        pct_above_5_sma: 25.1,
        pct_above_20_sma: 31.4,
        pct_above_50_sma: null,
        new_20d_closing_highs: 12,
        new_20d_closing_lows: 45,
        eligible_count: 1505,
        excluded_count: 1418,
        zero_or_missing_volume_count: 0,
        available_history_sessions: 36,
        index_snapshot: {{
          'Nifty 50': {{ close: 25390.65, open: 25400, high: 25450, low: 25350 }},
          'Nifty Bank': {{ close: 59000.5, open: 59100, high: 59200, low: 58900 }},
        }},
      }},
      avoid_watch: [],
      etf_research_results: [],
      methodology_and_provenance: {{}},
      liquidity_policy: {{}},
    }}),
  }};
}}
{fn_src}
(async () => {{
  await loadMarketIntelligence();
  assert.strictEqual(elements.get('miStatusBadge').textContent, 'AVAILABLE · 2026-12-28');
  assert.strictEqual(elements.get('compactEodDate').textContent, 'Data through 2026-12-28');
  assert.strictEqual(elements.get('miKpiNifty50').textContent, '25390.65');
  assert.strictEqual(elements.get('miKpiBankNifty').textContent, '59000.5');
  assert.strictEqual(elements.get('miKpiAdvances').textContent, '612');
  assert.strictEqual(elements.get('miKpiDeclines').textContent, '890');
  assert.strictEqual(elements.get('miKpiSma20').textContent, '31.4%');

  failNext = true;
  await loadMarketIntelligence();
  assert.strictEqual(elements.get('miStatusBadge').textContent, 'STALE · 2026-12-28');
  assert(elements.get('miFreshnessBanner').innerHTML.includes('Refresh failed (HTTP_500)'));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        env = dict(os.environ)
        env["PATH"] = f"/opt/homebrew/bin:{env.get('PATH', '')}"
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, env=env, check=False)
        self.assertEqual(res.returncode, 0, f"Frontend Market Intelligence test failed: {res.stderr}\n{res.stdout}")
