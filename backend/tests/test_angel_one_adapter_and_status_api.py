"""Focused tests for AngelOneBrokerAdapter and GET /api/brokers/status."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from unittest.mock import patch

from backend.app.brokers.adapters.angel_one_adapter import AngelOneBrokerAdapter
from backend.app.brokers.contracts import ConnectionState, ProviderId
from backend.app.data.angel_one import AngelOneSmartAPIProvider
from backend.app.main import TradeLensAppRuntime, make_api_handler


class _StubWsFeed:
    def __init__(self, diag: Dict[str, Any]) -> None:
        self._diag = dict(diag)
        self.start_calls = 0

    def start(self, *args: Any, **kwargs: Any) -> None:
        self.start_calls += 1
        raise AssertionError("Adapter must never start WebSocket feed")

    def get_diagnostics(self) -> Dict[str, Any]:
        return dict(self._diag)


def _dispatch_api(
    handler_cls: Any,
    method: str,
    path: str,
    *,
    client_ip: str = "127.0.0.1",
    host: str = "127.0.0.1:8000",
) -> Tuple[int, Dict[str, Any]]:
    raw_req = f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n\r\n"
    rfile = io.BytesIO(raw_req.encode("utf-8"))
    wfile = io.BytesIO()

    class _MockSock:
        def makefile(self, mode: str, *args: Any, **kwargs: Any):
            return rfile if "r" in mode else wfile

        def sendall(self, data: bytes) -> None:
            wfile.write(data)

        def setsockopt(self, *args: Any, **kwargs: Any) -> None:
            pass

        def close(self) -> None:
            pass

    handler_cls(_MockSock(), (client_ip, 54321), None)
    raw = wfile.getvalue()
    head, _, body = raw.partition(b"\r\n\r\n")
    status_code = int(head.decode("utf-8", errors="replace").split("\r\n")[0].split(" ", 2)[1])
    payload = json.loads(body.decode("utf-8")) if body else {}
    return status_code, payload


class TestAngelOneAdapterAndStatusAPI(unittest.TestCase):
    def test_01_adapter_construction_and_status_make_zero_network_or_auth_calls(self) -> None:
        provider = AngelOneSmartAPIProvider(api_key="", client_code="", password="", totp_secret="")
        ws = _StubWsFeed({"running": False, "valid_tick_count": 0, "auth_expired": False})
        with patch("urllib.request.urlopen", side_effect=AssertionError("Network forbidden")), patch(
            "socket.create_connection", side_effect=AssertionError("Socket forbidden")
        ), patch.object(provider, "connect", side_effect=AssertionError("Auto auth forbidden")):
            adapter = AngelOneBrokerAdapter(provider=provider, ws_feed=ws)
            status = adapter.inspect_status()

        self.assertEqual(status["provider_id"], "angel_one")
        self.assertEqual(status["connection_state"], ConnectionState.NOT_CONFIGURED.value)
        self.assertFalse(status["authenticated"])
        self.assertFalse(status["data_connected"])
        self.assertEqual(ws.start_calls, 0)

    def test_02_auth_vs_connected_and_stale_vs_fresh_semantics(self) -> None:
        provider = AngelOneSmartAPIProvider(api_key="k", client_code="c", password="p", totp_secret="t")
        provider.is_authenticated = True
        provider.jwt_token = "jwt-mem-only"

        # Authenticated REST without running WS -> AUTHENTICATED, not CONNECTED
        ws_stopped = _StubWsFeed({"running": False, "valid_tick_count": 0, "auth_expired": False})
        st_rest = AngelOneBrokerAdapter(provider=provider, ws_feed=ws_stopped).inspect_status()
        self.assertEqual(st_rest["connection_state"], ConnectionState.AUTHENTICATED.value)
        self.assertTrue(st_rest["authenticated"])
        self.assertFalse(st_rest["data_connected"])

        # Running WS with stale ticks -> still AUTHENTICATED, freshness=STALE
        ws_stale = _StubWsFeed({"running": True, "valid_tick_count": 0, "auth_expired": False})
        st_stale = AngelOneBrokerAdapter(provider=provider, ws_feed=ws_stale).inspect_status(
            health_snapshot={
                "data_status": "UNAVAILABLE",
                "signals": {"market_data_freshness": "STALE", "stale_exchange_tick_count": 3},
            }
        )
        self.assertEqual(st_stale["connection_state"], ConnectionState.AUTHENTICATED.value)
        self.assertFalse(st_stale["data_connected"])
        self.assertEqual(st_stale["diagnostics"]["freshness_status"], "STALE")

        # Running WS with fresh valid ticks -> CONNECTED
        ws_live = _StubWsFeed(
            {
                "running": True,
                "valid_tick_count": 12,
                "auth_expired": False,
                "last_valid_tick_utc": "2026-12-24T05:00:00+00:00",
            }
        )
        st_live = AngelOneBrokerAdapter(provider=provider, ws_feed=ws_live).inspect_status(
            health_snapshot={
                "data_status": "LIVE",
                "signals": {"market_data_freshness": "LIVE"},
            }
        )
        self.assertEqual(st_live["connection_state"], ConnectionState.CONNECTED.value)
        self.assertTrue(st_live["authenticated"])
        self.assertTrue(st_live["data_connected"])
        self.assertEqual(st_live["last_known_data_timestamp"], "2026-12-24T05:00:00+00:00")

        # Explicit FRESH -> CONNECTED
        st_fresh = AngelOneBrokerAdapter(provider=provider, ws_feed=ws_live).inspect_status(
            health_snapshot={"data_status": "UNAVAILABLE", "signals": {"market_data_freshness": "FRESH"}}
        )
        self.assertEqual(st_fresh["connection_state"], ConnectionState.CONNECTED.value)
        self.assertEqual(st_fresh["diagnostics"]["freshness_status"], "FRESH")

        # UNAVAILABLE or UNKNOWN freshness even with running WS & ticks -> NEVER CONNECTED
        for bad_freshness in ("UNAVAILABLE", "MYSTERY_STATE"):
            st_bad = AngelOneBrokerAdapter(provider=provider, ws_feed=ws_live).inspect_status(
                health_snapshot={"data_status": "UNAVAILABLE", "signals": {"market_data_freshness": bad_freshness}}
            )
            self.assertEqual(st_bad["connection_state"], ConnectionState.AUTHENTICATED.value)
            self.assertFalse(st_bad["data_connected"])
            expected_label = "UNAVAILABLE" if bad_freshness == "UNAVAILABLE" else "UNKNOWN"
            self.assertEqual(st_bad["diagnostics"]["freshness_status"], expected_label)

    def test_03_quote_and_position_normalization_preserves_missing_values(self) -> None:
        adapter = AngelOneBrokerAdapter()

        # Fixture quote with missing fields (must remain None, never 0)
        q_unavail = adapter.normalize_quote(
            {"symbol": "RELIANCE", "data_status": "UNAVAILABLE", "last_updated_at": "2026-12-24T05:00:00+00:00"}
        )
        self.assertEqual(q_unavail.instrument.provider_id, ProviderId.ANGEL_ONE)
        self.assertEqual(q_unavail.instrument.exchange, "NSE")
        self.assertEqual(q_unavail.provenance.availability_status, "UNAVAILABLE")
        self.assertIsNone(q_unavail.last_price)
        self.assertIsNone(q_unavail.volume)

        q_live = adapter.normalize_quote(
            {
                "symbol": "RELIANCE",
                "ltp": 1244.0,
                "open": 1241.1,
                "high": 1247.2,
                "low": 1227.3,
                "volume": 6725459,
                "data_status": "LIVE",
            }
        )
        self.assertEqual(q_live.last_price, 1244.0)
        self.assertEqual(q_live.volume, 6725459)
        self.assertIsNone(q_live.prev_close)

        # Fixture F&O position
        pos_list = adapter.normalize_positions_payload(
            {
                "positions": [
                    {
                        "symbol": "NIFTY",
                        "tradingsymbol": "NIFTY26DEC25000CE",
                        "instrument": "OPTIDX",
                        "product": "NRML",
                        "exchange": "NFO",
                        "net_qty": 75,
                        "buy_price": 120.5,
                        "ltp": 135.0,
                        "pnl": 1087.5,
                        "strike": 25000.0,
                        "option_type": "CE",
                    }
                ]
            }
        )
        self.assertEqual(len(pos_list), 1)
        pos = pos_list[0]
        self.assertEqual(pos.instrument.segment, "FO")
        self.assertEqual(pos.instrument.derivative_type, "CE")
        self.assertEqual(pos.instrument.strike, 25000.0)
        self.assertEqual(pos.net_quantity, 75)
        self.assertIsNone(pos.sell_average_price)

        holdings = adapter.get_holdings()
        self.assertEqual(holdings["status"], "UNSUPPORTED")
        self.assertEqual(holdings["holdings"], [])

    def test_04_brokers_status_endpoint_is_read_only_sanitized_and_secured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = TradeLensAppRuntime(
                state_dir=Path(tmp) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                    "TRADELENS_PUBLIC_EOD_DISABLE": "1",
                    "ANGEL_API_KEY": "secret-api-key-999",
                    "ANGEL_CLIENT_CODE": "secret-client-888",
                    "ANGEL_PASSWORD": "secret-password-777",
                    "ANGEL_TOTP_SECRET": "SECRETBASE32TOTP",
                    "TRADELENS_OWNER_SECRET": "owner-secret-abcdef123456",
                }
            )
            handler_cls = make_api_handler(runtime)

            with patch("urllib.request.urlopen", side_effect=AssertionError("No broker network calls on status")):
                st, payload = _dispatch_api(handler_cls, "GET", "/api/brokers/status")
            self.assertEqual(st, 200)
            self.assertFalse(payload["order_execution_enabled"])
            self.assertTrue(payload["read_only"])

            by_id = {p["provider_id"]: p for p in payload["providers"]}
            self.assertEqual(set(by_id.keys()), {"angel_one", "groww", "zerodha"})
            self.assertEqual(by_id["groww"]["connection_state"], "NOT_CONFIGURED")
            self.assertEqual(by_id["zerodha"]["connection_state"], "NOT_CONFIGURED")
            self.assertFalse(by_id["groww"]["authenticated"])
            self.assertFalse(by_id["zerodha"]["authenticated"])

            serialized = json.dumps(payload)
            for secret in ("secret-api-key-999", "secret-password-777", "SECRETBASE32TOTP", "owner-secret-abcdef123456"):
                self.assertNotIn(secret, serialized)

            # POST is not allowed (404) and unapproved IP/Host is rejected (403)
            st_post, _ = _dispatch_api(handler_cls, "POST", "/api/brokers/status")
            self.assertEqual(st_post, 404)

            st_bad_host, _ = _dispatch_api(handler_cls, "GET", "/api/brokers/status", host="evil.attacker.com:8000")
            self.assertEqual(st_bad_host, 403)

            st_bad_ip, _ = _dispatch_api(handler_cls, "GET", "/api/brokers/status", client_ip="203.0.113.55")
            self.assertEqual(st_bad_ip, 403)


if __name__ == "__main__":
    unittest.main()
