"""Tests for Lesson 11.6.35: Angel One REST Auth Invalidation & Health Consistency."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend.app.data.angel_one import AngelOneSmartAPIProvider
from backend.app.main import TradeLensAppRuntime
from backend.app.runtime.health_and_safety import (
    BrokerAuthState,
    NetworkState,
    SubscriptionState,
    TransportState,
)


class _DummyWsFeed:
    def __init__(self, running: bool = True) -> None:
        self._running = running
        self.stop_calls = 0

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self, **_kwargs) -> None:
        self._running = True

    def stop(self, **_kwargs) -> None:
        self.stop_calls += 1
        self._running = False

    def get_diagnostics(self) -> dict:
        return {
            "running": self._running,
            "connection_gen": 1,
            "subscribed_instrument_count": 54 if self._running else 0,
            "valid_tick_count": 100 if self._running else 0,
            "decode_error_count": 0,
            "reconnect_attempts": 0,
            "auth_expired": False,
            "last_disconnect_reason": None if self._running else "DISCONNECTED",
            "last_valid_tick_utc": "2026-12-28T07:05:00+00:00" if self._running else None,
        }


class _FakeResp:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class TestAngelOneAuthConsistency(unittest.TestCase):
    def _make_runtime(self, tmp: str, ws_running: bool = True, now_utc: datetime | None = None):
        prov = AngelOneSmartAPIProvider(
            api_key="key-123",
            client_code="CLIENT1",
            password="pwd",
            totp_secret="JBSWY3DPEHPK3PXP",
        )
        prov.is_authenticated = True
        prov.jwt_token = "secret-jwt-token-xyz"
        prov.feed_token = "secret-feed-token-xyz"
        ws = _DummyWsFeed(running=ws_running)
        rt = TradeLensAppRuntime(
            state_dir=Path(tmp) / "state",
            provider=prov,
            ws_feed=ws,
            environ={
                "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                "TRADELENS_RESEARCH_DATA_ROOT": tmp,
            },
        )
        now = now_utc or datetime(2026, 12, 28, 5, 30, 0, tzinfo=timezone.utc)
        rt.health.mark_internet_status(True, "ONLINE")
        rt.health.mark_broker_auth_result(True, reason="Authenticated")
        rt.health.mark_ws_transport(TransportState.SOCKET_CONNECTED, detail="Connected")
        rt.health.mark_ws_subscription(SubscriptionState.SUBSCRIBED, count=54, detail="Subscribed")
        rt.health.record_market_data_tick(tick_timestamp=now, now_utc=now, exchange_timestamp=now, source="WEBSOCKET_V2", conn_gen=1)
        return rt, prov, ws

    def test_01_rest_ag8001_invalidates_auth_syncs_health_and_preserves_ws_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, prov, ws = self._make_runtime(tmp, ws_running=True)

            with patch("urllib.request.urlopen", return_value=_FakeResp({"status": False, "errorcode": "AG8001", "message": "Invalid Token"})):
                candles = prov.fetch_historical_candles(token="2885", _allow_reconnect=False)

            self.assertEqual(candles, [])
            self.assertFalse(prov.is_authenticated)
            self.assertIsNotNone(prov.last_auth_error)
            self.assertEqual(prov.last_auth_error["error_code"], "AG8001")
            self.assertEqual(prov.last_auth_error["operation"], "fetch_historical_candles")

            health = rt.get_health_payload()
            brokers = rt.get_brokers_status_payload()
            ao = next(p for p in brokers["providers"] if p["provider_id"] == "angel_one")

            # /api/health and /api/brokers/status must agree on REST auth expiration
            self.assertEqual(health["signals"]["broker_auth_status"], BrokerAuthState.EXPIRED)
            self.assertEqual(health["engine_status"], "UNAVAILABLE")
            self.assertFalse(health["order_execution_enabled"])
            self.assertFalse(ao["authenticated"])
            self.assertEqual(ao["connection_state"], "AUTH_REQUIRED")
            self.assertIn("AG8001", ao["reason"])

            # Active WebSocket transport must NOT be falsely marked disconnected or stopped
            self.assertEqual(health["signals"]["transport_status"], TransportState.SOCKET_CONNECTED)
            self.assertTrue(ws.is_running)
            self.assertEqual(ws.stop_calls, 0)

            # No secret leaked
            dumped = json.dumps(health) + json.dumps(brokers)
            self.assertNotIn("secret-jwt-token-xyz", dumped)
            self.assertNotIn("secret-feed-token-xyz", dumped)

    def test_02_ab1004_rate_limit_does_not_invalidate_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, prov, _ws = self._make_runtime(tmp, ws_running=True)

            with patch("urllib.request.urlopen", return_value=_FakeResp({"status": False, "errorcode": "AB1004", "message": "Rate limit"})):
                candles = prov.fetch_historical_candles(token="2885", _allow_reconnect=False)

            self.assertEqual(candles, [])
            self.assertTrue(prov.is_authenticated)
            self.assertEqual(prov.jwt_token, "secret-jwt-token-xyz")
            self.assertIsNone(prov.last_auth_error)
            self.assertIsNotNone(prov.last_rest_error)
            self.assertEqual(prov.last_rest_error["category"], "RATE_LIMITED")
            self.assertEqual(prov.last_rest_error["error_code"], "AB1004")

            health = rt.get_health_payload()
            self.assertEqual(health["signals"]["broker_auth_status"], BrokerAuthState.AUTHENTICATED)
            self.assertFalse(health["order_execution_enabled"])

    def test_03_ws_disconnect_represented_independently_and_recovery_clears_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, prov, ws = self._make_runtime(tmp, ws_running=False)
            rt.health.mark_ws_transport(TransportState.SOCKET_DISCONNECTED, detail="WS dropped")
            health_ws_down = rt.get_health_payload()
            self.assertEqual(health_ws_down["signals"]["transport_status"], TransportState.SOCKET_DISCONNECTED)
            self.assertEqual(health_ws_down["signals"]["broker_auth_status"], BrokerAuthState.AUTHENTICATED)

            # Simulate explicit AG8002 expiration then explicit re-authentication recovery
            with patch("urllib.request.urlopen", return_value=_FakeResp({"status": False, "errorcode": "AG8002", "message": "Token expired"})):
                prov.fetch_historical_candles(token="2885", _allow_reconnect=False)
            self.assertFalse(prov.is_authenticated)
            self.assertEqual(rt.get_health_payload()["signals"]["broker_auth_status"], BrokerAuthState.EXPIRED)

            with patch(
                "urllib.request.urlopen",
                return_value=_FakeResp({"status": True, "data": {"jwtToken": "new-jwt", "feedToken": "new-feed"}}),
            ):
                prov._skip_prefetch_once = True
                ok = prov.connect()
                rt.health.mark_broker_auth_result(ok, reason="Re-authenticated")
            self.assertTrue(ok)
            self.assertTrue(prov.is_authenticated)
            self.assertIsNone(prov.last_auth_error)
            self.assertEqual(rt.get_health_payload()["signals"]["broker_auth_status"], BrokerAuthState.AUTHENTICATED)
            self.assertFalse(rt.get_health_payload()["order_execution_enabled"])

    def test_04_http_401_vs_403_and_network_error_classification(self):
        import io
        import urllib.error

        with tempfile.TemporaryDirectory() as tmp:
            rt, prov, _ws = self._make_runtime(tmp, ws_running=True)

            # 1. HTTP 403 -> REST_FORBIDDEN, retains JWT and AUTHENTICATED state, marks historical_candles UNAVAILABLE
            err_403 = urllib.error.HTTPError(
                "https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData",
                403,
                "Forbidden",
                {},
                io.BytesIO(b'{"message":"Access denied because of exceeding access rate"}'),
            )
            with patch("urllib.request.urlopen", side_effect=err_403) as m_url:
                candles = prov.fetch_historical_candles(token="2885", _allow_reconnect=False)
            self.assertEqual(candles, [])
            self.assertEqual(m_url.call_count, 1)  # No silent retry
            self.assertTrue(prov.is_authenticated)
            self.assertEqual(prov.jwt_token, "secret-jwt-token-xyz")
            self.assertIsNone(prov.last_auth_error)
            self.assertEqual(prov.last_rest_error["category"], "REST_FORBIDDEN")
            self.assertEqual(prov.last_rest_error["http_status"], 403)
            self.assertIn("exceeding access rate", prov.last_rest_error["message"])

            brokers = rt.get_brokers_status_payload()
            ao = next(p for p in brokers["providers"] if p["provider_id"] == "angel_one")
            self.assertTrue(ao["authenticated"])
            self.assertEqual(ao["capabilities"]["historical_candles"], "UNAVAILABLE")
            self.assertEqual(ao["capabilities"]["websocket_ticks"], "SUPPORTED")

            # 2. Network failure -> NETWORK_ERROR, retains JWT
            with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
                candles_net = prov.fetch_historical_candles(token="2885", _allow_reconnect=False)
            self.assertEqual(candles_net, [])
            self.assertTrue(prov.is_authenticated)
            self.assertEqual(prov.last_rest_error["category"], "NETWORK_ERROR")

            # 3. HTTP 401 -> REST_AUTH_EXPIRED, retires JWT and sets EXPIRED
            err_401 = urllib.error.HTTPError(
                "https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData",
                401,
                "Unauthorized",
                {},
                io.BytesIO(b'{"message":"Unauthorized"}'),
            )
            with patch("urllib.request.urlopen", side_effect=err_401):
                candles_401 = prov.fetch_historical_candles(token="2885", _allow_reconnect=False)
            self.assertEqual(candles_401, [])
            self.assertFalse(prov.is_authenticated)
            self.assertEqual(prov.last_auth_error["category"], "REST_AUTH_EXPIRED")
            self.assertEqual(prov.last_auth_error["http_status"], 401)
            self.assertEqual(rt.get_health_payload()["signals"]["broker_auth_status"], BrokerAuthState.EXPIRED)
            self.assertFalse(rt.get_health_payload()["order_execution_enabled"])

    def test_05_stale_ticks_and_fresh_tick_recovery_with_candles(self):
        # Deterministic Monday NSE regular session timestamp: 11:00:00 IST (05:30:00 UTC)
        in_session_now = datetime(2026, 12, 28, 5, 30, 0, tzinfo=timezone.utc)
        # Deterministic out-of-session timestamp: 17:00:00 IST (11:30:00 UTC)
        out_session_now = datetime(2026, 12, 28, 11, 30, 0, tzinfo=timezone.utc)

        with tempfile.TemporaryDirectory() as tmp:
            rt, prov, _ws = self._make_runtime(tmp, ws_running=True, now_utc=in_session_now)
            stale_now = in_session_now + timedelta(seconds=30)
            snap_stale = rt.health.evaluate(now_utc=stale_now)
            self.assertEqual(snap_stale["signals"]["market_data_freshness"], "STALE")
            self.assertEqual(snap_stale["signals"]["transport_status"], TransportState.SOCKET_CONNECTED)

            # Fresh tick during NSE regular hours recovers LIVE data_status
            ok = rt.health.record_market_data_tick(
                tick_timestamp=stale_now,
                now_utc=stale_now,
                exchange_timestamp=stale_now,
                source="WEBSOCKET_V2",
                conn_gen=1,
            )
            self.assertTrue(ok)
            snap_fresh = rt.health.evaluate(now_utc=stale_now)
            self.assertEqual(snap_fresh["signals"]["market_data_freshness"], "FRESH")
            self.assertEqual(snap_fresh["data_status"], "LIVE")

            # Outside NSE regular hours, even a fresh tick must not report LIVE
            rt.health.record_market_data_tick(
                tick_timestamp=out_session_now,
                now_utc=out_session_now,
                exchange_timestamp=out_session_now,
                source="WEBSOCKET_V2",
                conn_gen=1,
            )
            snap_closed = rt.health.evaluate(now_utc=out_session_now)
            self.assertEqual(snap_closed["signals"]["market_data_freshness"], "FRESH")
            self.assertEqual(snap_closed["data_status"], "UNAVAILABLE")

            # Empty vs valid candle response
            with patch("urllib.request.urlopen", return_value=_FakeResp({"status": True, "data": []})):
                self.assertEqual(prov.fetch_historical_candles(token="2885", _allow_reconnect=False), [])
            with patch(
                "urllib.request.urlopen",
                return_value=_FakeResp({"status": True, "data": [["2026-12-23T09:15:00+05:30", 1200, 1250, 1195, 1240, 100000]]}),
            ):
                valid = prov.fetch_historical_candles(token="2885", _allow_reconnect=False)
                self.assertEqual(len(valid), 1)
                self.assertEqual(valid[0]["close"], 1240.0)


if __name__ == "__main__":
    unittest.main()
