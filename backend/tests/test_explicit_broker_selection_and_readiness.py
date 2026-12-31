"""Deterministic tests for Lesson 11.6.68: Explicit Broker Selection & Live Data Readiness."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from backend.app.core.market_data_router import (
    LiveDataReadiness,
    MarketDataSourceRouter,
    NormalizedMarketObservation,
    RouterCapabilityState,
    build_broker_capability_matrix,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api
from backend.tests.test_zerodha_auth_workflow import _dispatch_raw

IST = ZoneInfo("Asia/Kolkata")
REPO_ROOT = Path(__file__).resolve().parents[2]
INDEX_HTML = REPO_ROOT / "frontend" / "index.html"
BROKER_STATUS_JS = REPO_ROOT / "frontend" / "assets" / "features" / "broker_status.js"

# Regular trading hours: Wednesday 2026-12-23 10:30 IST
OPEN_IST = datetime(2026, 12, 23, 10, 30, tzinfo=IST)
# Closed market: Saturday 2026-12-26 10:30 IST
CLOSED_IST = datetime(2026, 12, 26, 10, 30, tzinfo=IST)


class _DummyProvider:
    def __init__(self) -> None:
        self.api_key = "test-key"
        self.client_code = "TEST123"
        self.password = "test-pwd"
        self.totp_secret = "JBSWY3DPEHPK3PXP"
        self.is_authenticated = False
        self.jwt_token = None
        self.feed_token = None
        self.cached_quotes = {}
        self.last_fetch_time = 0.0
        self.connect_calls = 0

    def connect(self) -> bool:
        self.connect_calls += 1
        self.is_authenticated = True
        return True

    def fetch_live_quotes(self):
        return {}


class _MockAdapter:
    def __init__(self, provider_id: str, obs: NormalizedMarketObservation) -> None:
        self.provider_id = provider_id
        self._obs = obs

    def get_quote(self, symbol: str) -> NormalizedMarketObservation:
        return self._obs


def _sample_matrix(*, angel_authed: bool = False, angel_ws: bool = False, angel_fresh: str = "UNAVAILABLE", angel_obs_ts: str | None = None):
    return build_broker_capability_matrix([
        {
            "provider_id": "angel_one",
            "display_name": "Angel One SmartAPI",
            "connection_state": "AUTHENTICATED" if angel_authed else "AUTH_REQUIRED",
            "authenticated": angel_authed,
            "data_connected": angel_ws,
            "capabilities": {
                "authentication": "SUPPORTED",
                "live_quotes": "SUPPORTED",
                "websocket_ticks": "SUPPORTED",
                "historical_candles": "SUPPORTED",
            },
            "last_known_data_timestamp": angel_obs_ts,
            "diagnostics": {"subscribed_instrument_count": 54 if angel_ws else 0, "freshness_status": angel_fresh},
        },
        {
            "provider_id": "groww",
            "display_name": "Groww",
            "connection_state": "AUTHENTICATED",
            "authenticated": True,
            "data_connected": False,
            "capabilities": {
                "authentication": "SUPPORTED",
                "live_quotes": "NOT_CONFIGURED",
                "websocket_ticks": "NOT_VERIFIED",
                "historical_candles": "NOT_VERIFIED",
            },
            "last_known_data_timestamp": None,
            "diagnostics": {"freshness_status": "UNAVAILABLE"},
        },
        {
            "provider_id": "zerodha",
            "display_name": "Zerodha Kite",
            "connection_state": "NOT_CONFIGURED",
            "authenticated": False,
            "data_connected": False,
            "capabilities": {
                "authentication": "NOT_CONFIGURED",
                "live_quotes": "NOT_CONFIGURED",
                "websocket_ticks": "NOT_CONFIGURED",
                "historical_candles": "NOT_CONFIGURED",
            },
            "last_known_data_timestamp": None,
            "diagnostics": {"freshness_status": "UNAVAILABLE"},
        },
    ])


class TestExplicitBrokerSelectionAndReadiness(unittest.TestCase):
    def _new_runtime(self, tmp: str) -> TradeLensAppRuntime:
        prov = _DummyProvider()
        return TradeLensAppRuntime(
            state_dir=Path(tmp) / "state",
            environ={
                "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                "TRADELENS_RESEARCH_DATA_ROOT": str(Path(tmp) / "research"),
                "TRADELENS_PUBLIC_EOD_DISABLE": "1",
            },
            provider=prov,
            stage_b_progress_path=Path(tmp) / "stage_b_progress.json",
        )

    def test_01_to_03_explicit_selection_persists_without_auth_and_rejects_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("urllib.request.urlopen", side_effect=AssertionError("No broker network calls")):
                rt = self._new_runtime(tmp)
                h = make_api_handler(rt)

                # 1. No broker selected by default
                st, payload = _dispatch_api(h, "GET", "/api/brokers/status")
                self.assertEqual(st, 200)
                self.assertIsNone(payload["selected_broker"])
                self.assertIsNone(payload["preferences"]["market_data"])
                self.assertEqual(payload["market_data_routing"]["status"]["live_data_readiness"], "NO_BROKER_SELECTED")
                self.assertFalse(payload["order_execution_enabled"])
                self.assertFalse(payload["auto_broker_auth"])

                # 2. Explicit selection of unauthenticated angel_one succeeds & persists without calling connect()
                st_sel, sel_body = _dispatch_raw(
                    h, "POST", "/api/brokers/preferences", body={"purpose": "market_data", "provider_id": "angel_one"}
                )
                self.assertEqual(st_sel, 200)
                self.assertEqual(sel_body["selected_broker"], "angel_one")
                self.assertEqual(sel_body["market_data_routing"]["status"]["live_data_readiness"], "AUTHENTICATION_REQUIRED")
                self.assertEqual(rt.provider.connect_calls, 0)

                # Reload from disk
                rt2 = self._new_runtime(tmp)
                _, reloaded = _dispatch_api(make_api_handler(rt2), "GET", "/api/brokers/status")
                self.assertEqual(reloaded["selected_broker"], "angel_one")
                self.assertFalse(reloaded["market_data_routing"]["status"]["cross_broker_fallback_used"])

                # 3. Invalid broker selection rejected safely
                st_bad, _ = _dispatch_raw(
                    h, "POST", "/api/brokers/preferences", body={"purpose": "market_data", "provider_id": "fake_broker"}
                )
                self.assertEqual(st_bad, 400)

                # Clear back to null
                st_clr, clr_body = _dispatch_raw(
                    h, "POST", "/api/brokers/preferences", body={"purpose": "market_data", "provider_id": None}
                )
                self.assertEqual(st_clr, 200)
                self.assertIsNone(clr_body["selected_broker"])

    def test_04_to_13_readiness_state_matrix_and_symbol_routing(self) -> None:
        # 4. Selected broker unauthenticated
        r_unauth = MarketDataSourceRouter(
            selected_broker="angel_one",
            capability_matrix=_sample_matrix(angel_authed=False),
            eod_latest_session="2026-12-21",
            now_ist=OPEN_IST,
        ).resolve_global_status()
        self.assertEqual(r_unauth["live_data_readiness"], LiveDataReadiness.AUTHENTICATION_REQUIRED.value)
        self.assertFalse(r_unauth["cross_broker_fallback_used"])
        self.assertFalse(r_unauth["order_execution_enabled"])

        # 5. Selected broker authenticated but live quotes unsupported (Groww)
        r_groww = MarketDataSourceRouter(
            selected_broker="groww",
            capability_matrix=_sample_matrix(angel_authed=True, angel_ws=True, angel_fresh="FRESH", angel_obs_ts="2026-12-23T05:00:00+00:00"),
            eod_latest_session="2026-12-21",
            now_ist=OPEN_IST,
        ).resolve_global_status()
        self.assertEqual(r_groww["live_data_readiness"], LiveDataReadiness.CAPABILITY_UNAVAILABLE.value)
        self.assertFalse(r_groww["cross_broker_fallback_used"])  # NEVER silently switches to angel_one!

        # 6. Authenticated but feed unavailable (WS disconnected)
        r_nows = MarketDataSourceRouter(
            selected_broker="angel_one",
            capability_matrix=_sample_matrix(angel_authed=True, angel_ws=False, angel_fresh="UNAVAILABLE"),
            eod_latest_session="2026-12-21",
            now_ist=OPEN_IST,
        ).resolve_global_status()
        self.assertEqual(r_nows["live_data_readiness"], LiveDataReadiness.WAITING_FOR_LIVE_FEED.value)
        self.assertFalse(r_nows["live_available"])

        # 7. WS connected but no fresh symbol observation
        router_live = MarketDataSourceRouter(
            selected_broker="angel_one",
            capability_matrix=_sample_matrix(angel_authed=True, angel_ws=True, angel_fresh="FRESH", angel_obs_ts="2026-12-23T05:00:00+00:00"),
            eod_latest_session="2026-12-21",
            now_ist=OPEN_IST,
        )
        miss_sym = router_live.route_symbol_observation(
            symbol="INFY",
            adapter=_MockAdapter("angel_one", NormalizedMarketObservation(
                symbol="INFY", exchange="NSE", price=None, ohlcv=None,
                broker_id="angel_one", source_type="ANGEL_ONE_WS",
                exchange_timestamp=None, observation_timestamp=None,
                exchange_session_date="2026-12-23", candle_interval="TICK",
                is_completed=False, freshness="UNAVAILABLE", error_reason="NO_SYMBOL_TICK",
            )),
            eod_price=1550.0,
        )
        self.assertEqual(miss_sym["live_data_readiness"], LiveDataReadiness.LIVE_DATA_UNAVAILABLE.value)
        self.assertFalse(miss_sym["price_provenance"]["is_live_current"])

        # 8. Fresh symbol observation with supported capability -> LIVE_DATA_READY
        ok_sym = router_live.route_symbol_observation(
            symbol="TCS",
            adapter=_MockAdapter("angel_one", NormalizedMarketObservation(
                symbol="TCS", exchange="NSE", price=4120.5, ohlcv=None,
                broker_id="angel_one", source_type="ANGEL_ONE_WS",
                exchange_timestamp="2026-12-23T05:00:00+00:00",
                observation_timestamp="2026-12-23T05:00:00+00:00",
                exchange_session_date="2026-12-23", candle_interval="TICK",
                is_completed=False, freshness="LIVE",
            )),
        )
        self.assertEqual(ok_sym["live_data_readiness"], LiveDataReadiness.LIVE_DATA_READY.value)
        self.assertTrue(ok_sym["price_provenance"]["is_live_current"])

        # 9. Stale observation rejected -> LIVE_DATA_STALE
        stale_sym = router_live.route_symbol_observation(
            symbol="TCS",
            adapter=_MockAdapter("angel_one", NormalizedMarketObservation(
                symbol="TCS", exchange="NSE", price=4100.0, ohlcv=None,
                broker_id="angel_one", source_type="ANGEL_ONE_WS",
                exchange_timestamp="2026-12-23T04:00:00+00:00",
                observation_timestamp="2026-12-23T04:00:00+00:00",
                exchange_session_date="2026-12-23", candle_interval="TICK",
                is_completed=False, freshness="STALE",
            )),
        )
        self.assertEqual(stale_sym["live_data_readiness"], LiveDataReadiness.LIVE_DATA_STALE.value)
        self.assertFalse(stale_sym["price_provenance"]["is_live_current"])

        # 10 & 12. Market closed with historical fallback -> NEVER labelled LIVE
        closed = MarketDataSourceRouter(
            selected_broker="angel_one",
            capability_matrix=_sample_matrix(angel_authed=True, angel_ws=True, angel_fresh="UNAVAILABLE"),
            eod_latest_session="2026-12-24",
            now_ist=CLOSED_IST,
        ).route_symbol_observation(symbol="TCS", eod_price=4090.0)
        self.assertEqual(closed["live_data_readiness"], LiveDataReadiness.HISTORICAL_ONLY.value)
        self.assertEqual(closed["price_provenance"]["data_freshness"], "HISTORICAL_EOD")
        self.assertFalse(closed["price_provenance"]["is_live_current"])
        self.assertFalse(closed["cross_broker_fallback_used"])
        self.assertFalse(closed["order_execution_enabled"])

    def test_frontend_selection_card_and_js_syntax(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        for elem_id in ("brokersSelectionCard", "brokersMarketDataSelect", "brokersReadinessBadge", "brokersReadinessMessage", "brokersReadinessMeta", "brokersHistoricalFallbackLine"):
            self.assertIn(f'id="{elem_id}"', html)
        brokers_match = re.search(r'<section id="panel-brokers"[\s\S]*?</section>', html)
        self.assertIsNotNone(brokers_match)
        brokers_html = brokers_match.group(0)
        input_tags = re.findall(r"<input\b[^>]*>", brokers_html, flags=re.I)
        self.assertTrue(
            all('id="brokersSubSymbolInput"' in tag for tag in input_tags),
            f"Unexpected <input> in #panel-brokers: {input_tags}",
        )
        self.assertNotIn('type="password"', brokers_html.lower())
        chk = subprocess.run(["node", "--check", str(BROKER_STATUS_JS)], capture_output=True, text=True, check=False)
        self.assertEqual(chk.returncode, 0, chk.stderr)


if __name__ == "__main__":
    unittest.main()
