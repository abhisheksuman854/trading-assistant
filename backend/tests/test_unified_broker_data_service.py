"""Focused tests for UnifiedBrokerDataService and /api/brokers/{provider}/{operation} routes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

from backend.app.brokers import (
    ProviderId,
    UnifiedBrokerDataService,
    UnknownProviderError,
    build_default_broker_registry,
)
from backend.app.brokers.adapters.angel_one_adapter import AngelOneBrokerAdapter
from backend.app.brokers.adapters.groww_adapter import GrowwBrokerAdapter
from backend.app.brokers.adapters.zerodha_adapter import ZerodhaBrokerAdapter
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _StubWsFeed, _dispatch_api


class _FakeAngelProvider:
    def __init__(self, *, authenticated: bool = True) -> None:
        self.api_key = "k"
        self.client_code = "c"
        self.is_authenticated = authenticated
        self.jwt_token = "jwt-test-only" if authenticated else None
        self.quote_calls = []
        self.position_calls = []

    def connect(self) -> bool:
        raise AssertionError("Auto-auth forbidden")

    def get_quote(self, symbol: str, _allow_reconnect: bool = True) -> Dict[str, Any]:
        self.quote_calls.append((symbol, _allow_reconnect))
        return {
            "symbol": symbol,
            "ltp": 1244.0,
            "open": 1241.1,
            "data_status": "LIVE",
            "last_updated_at": "2026-12-24T06:00:00+00:00",
        }

    def get_live_positions(self, _allow_reconnect: bool = True) -> Dict[str, Any]:
        self.position_calls.append(_allow_reconnect)
        return {
            "positions": [
                {
                    "symbol": "RELIANCE",
                    "tradingsymbol": "RELIANCE-EQ",
                    "instrument": "EQ",
                    "product": "INTRADAY",
                    "exchange": "NSE",
                    "net_qty": 10,
                    "buy_price": 1240.0,
                    "ltp": 1244.0,
                    "pnl": 40.0,
                }
            ]
        }


class TestUnifiedBrokerDataService(unittest.TestCase):
    def _build_service(self, *, angel_provider: Any = None, ws_diag: Dict[str, Any] | None = None, health_snap: Dict[str, Any] | None = None):
        reg = build_default_broker_registry()
        ws = _StubWsFeed(ws_diag or {"running": False, "valid_tick_count": 0, "auth_expired": False})
        adapters = {
            ProviderId.ANGEL_ONE: AngelOneBrokerAdapter(provider=angel_provider, ws_feed=ws),
            ProviderId.GROWW: GrowwBrokerAdapter(environ={}),
            ProviderId.ZERODHA: ZerodhaBrokerAdapter(environ={}),
        }
        return UnifiedBrokerDataService(
            registry=reg,
            adapters=adapters,
            health_snapshot_provider=(lambda: health_snap) if health_snap is not None else None,
        )

    def test_01_unknown_provider_and_ambiguous_symbol_rejected(self) -> None:
        svc = self._build_service()
        with self.assertRaises(UnknownProviderError):
            svc.get_positions("unknown_broker")
        with self.assertRaises(ValueError):
            svc.get_quote("angel_one", symbol="NSE:RELIANCE", exchange="NSE", segment="CM")
        with self.assertRaises(ValueError):
            svc.get_quote("angel_one", symbol="RELIANCE", exchange="", segment="CM")

    def test_02_unconfigured_and_unsupported_capabilities_return_explicit_statuses(self) -> None:
        with patch("urllib.request.urlopen", side_effect=AssertionError("Network forbidden")), patch(
            "socket.create_connection", side_effect=AssertionError("Socket forbidden")
        ):
            svc = self._build_service(angel_provider=_FakeAngelProvider(authenticated=False))

            # Angel One unauthenticated -> AUTH_REQUIRED, zero provider calls
            q_ao = svc.get_quote("angel_one", symbol="RELIANCE", exchange="NSE", segment="CM")
            self.assertEqual(q_ao["status"], "AUTH_REQUIRED")
            self.assertIsNone(q_ao["data"])
            self.assertFalse(q_ao["order_execution_enabled"])

            # Angel One holdings -> UNSUPPORTED
            h_ao = svc.get_holdings("angel_one")
            self.assertEqual(h_ao["status"], "UNSUPPORTED")
            self.assertEqual(h_ao["capability_status"], "UNSUPPORTED")
            self.assertEqual(h_ao["data"], {"holdings": []})

            # Groww -> NOT_CONFIGURED / NOT_VERIFIED; Zerodha -> NOT_CONFIGURED until user logs in
            q_g = svc.get_quote("groww", symbol="TCS", exchange="NSE", segment="CM")
            self.assertEqual(q_g["status"], "NOT_CONFIGURED")
            self.assertEqual(svc.get_positions("groww")["status"], "NOT_VERIFIED")
            self.assertEqual(svc.get_holdings("groww")["status"], "NOT_VERIFIED")

            q_z = svc.get_quote("zerodha", symbol="TCS", exchange="NSE", segment="CM")
            self.assertEqual(q_z["status"], "NOT_CONFIGURED")
            self.assertFalse(q_z["authenticated"])
            self.assertFalse(q_z["data_connected"])
            self.assertEqual(svc.get_positions("zerodha")["status"], "NOT_CONFIGURED")
            self.assertEqual(svc.get_holdings("zerodha")["status"], "NOT_CONFIGURED")

    def test_03_angel_one_quote_and_positions_preserve_missing_values_and_stale_freshness(self) -> None:
        fake = _FakeAngelProvider(authenticated=True)
        # Authenticated REST with STALE WS -> stale quote status preserved, never labelled fresh
        svc = self._build_service(
            angel_provider=fake,
            ws_diag={"running": True, "valid_tick_count": 0, "auth_expired": False},
            health_snap={"data_status": "UNAVAILABLE", "signals": {"market_data_freshness": "STALE", "stale_exchange_tick_count": 2}},
        )
        q_res = svc.get_quote("angel_one", symbol="RELIANCE", exchange="NSE", segment="CM")
        self.assertEqual(fake.quote_calls, [("RELIANCE", False)])
        self.assertEqual(q_res["status"], "STALE")
        self.assertTrue(q_res["authenticated"])
        self.assertFalse(q_res["data_connected"])
        self.assertEqual(q_res["data"]["last_price"], 1244.0)
        self.assertIsNone(q_res["data"]["prev_close"])
        self.assertIsNone(q_res["data"]["volume"])
        self.assertEqual(q_res["provenance"]["received_timestamp"], "2026-12-24T06:00:00+00:00")
        self.assertIn("evaluated_at_utc", q_res)

        p_res = svc.get_positions("angel_one")
        self.assertEqual(fake.position_calls, [False])
        self.assertEqual(p_res["status"], "SUCCESS")
        self.assertEqual(len(p_res["data"]["positions"]), 1)
        pos = p_res["data"]["positions"][0]
        self.assertEqual(pos["instrument"]["trading_symbol"], "RELIANCE-EQ")
        self.assertIsNone(pos["sell_average_price"])

    def test_04_api_routes_enforce_auth_method_validation_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = TradeLensAppRuntime(
                state_dir=Path(tmp) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                    "TRADELENS_PUBLIC_EOD_DISABLE": "1",
                    "ANGEL_API_KEY": "angel-secret-key-999",
                    "GROWW_API_KEY": "groww-secret-key-888",
                    "KITE_API_KEY": "kite-secret-key-777",
                }
            )
            handler_cls = make_api_handler(runtime)

            with patch("urllib.request.urlopen", side_effect=AssertionError("No broker network calls")):
                st_q, body_q = _dispatch_api(
                    handler_cls, "GET", "/api/brokers/groww/quote?symbol=TCS&exchange=NSE&segment=CM"
                )
                self.assertEqual(st_q, 200)
                self.assertEqual(body_q["status"], "NOT_CONFIGURED")
                self.assertFalse(body_q["order_execution_enabled"])

                st_h, body_h = _dispatch_api(handler_cls, "GET", "/api/brokers/angel_one/holdings")
                self.assertEqual(st_h, 200)
                self.assertEqual(body_h["status"], "UNSUPPORTED")

                st_p, body_p = _dispatch_api(handler_cls, "GET", "/api/brokers/zerodha/positions")
                self.assertEqual(st_p, 200)
                self.assertEqual(body_p["status"], "AUTH_REQUIRED")

                # Ambiguous/missing quote params -> 400; unknown provider -> 404; POST -> 404; bad IP -> 403
                st_bad_q, _ = _dispatch_api(handler_cls, "GET", "/api/brokers/angel_one/quote?symbol=NSE:RELIANCE")
                self.assertEqual(st_bad_q, 400)

                st_unk, _ = _dispatch_api(handler_cls, "GET", "/api/brokers/unknown/positions")
                self.assertEqual(st_unk, 404)

                st_post, _ = _dispatch_api(handler_cls, "POST", "/api/brokers/angel_one/positions")
                self.assertEqual(st_post, 404)

                st_ip, _ = _dispatch_api(
                    handler_cls, "GET", "/api/brokers/angel_one/positions", client_ip="203.0.113.55"
                )
                self.assertEqual(st_ip, 403)

                serialized = json.dumps([body_q, body_h, body_p])
                for secret in ("angel-secret-key-999", "groww-secret-key-888", "kite-secret-key-777"):
                    self.assertNotIn(secret, serialized)

    def test_05_groww_portfolio_dispatch_segment_routing_and_error_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = TradeLensAppRuntime(
                state_dir=Path(tmp) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                    "TRADELENS_PUBLIC_EOD_DISABLE": "1",
                    "GROWW_API_KEY": "groww-key-synthetic-1",
                    "GROWW_API_SECRET": "groww-sec-synthetic-2",
                }
            )
            calls: list[tuple[str, str]] = []

            def fake_http(method: str, url: str, headers: Dict[str, str], body: Any) -> tuple[int, bytes]:
                calls.append((method, url))
                if url.endswith("/holdings/user"):
                    return 200, json.dumps(
                        {
                            "holdings": [
                                {
                                    "isin": "INE002A01018",
                                    "trading_symbol": "RELIANCE",
                                    "quantity": 10,
                                    "average_price": 2450.0,
                                }
                            ]
                        }
                    ).encode("utf-8")
                if url.endswith("/positions/user?segment=CASH"):
                    return 200, json.dumps(
                        {
                            "positions": [
                                {
                                    "trading_symbol": "TCS",
                                    "segment": "CASH",
                                    "exchange": "NSE",
                                    "net_quantity": 2,
                                    "realised_pnl": 55.0,
                                }
                            ]
                        }
                    ).encode("utf-8")
                if url.endswith("/positions/user?segment=FNO"):
                    return 200, json.dumps(
                        {
                            "positions": [
                                {
                                    "trading_symbol": "NIFTY26DEC25000CE",
                                    "segment": "FNO",
                                    "exchange": "NFO",
                                    "strike_price": 25000,
                                    "derivative_type": "CE",
                                    "net_quantity": -75,
                                }
                            ]
                        }
                    ).encode("utf-8")
                if url.endswith("/positions/user"):
                    return 200, json.dumps({"positions": []}).encode("utf-8")
                raise AssertionError(f"Unexpected URL: {url}")

            runtime.groww_adapter._http_requester = fake_http
            runtime.groww_adapter.set_access_token("groww-tok-synthetic-999")
            h = make_api_handler(runtime)

            # 1. Holdings dispatch (capability_status remains NOT_VERIFIED until live-verified)
            st_h, body_h = _dispatch_api(h, "GET", "/api/brokers/groww/holdings")
            self.assertEqual(st_h, 200)
            self.assertEqual(body_h["status"], "SUCCESS")
            self.assertEqual(body_h["capability_status"], "NOT_VERIFIED")
            self.assertTrue(body_h["authenticated"])
            self.assertFalse(body_h["order_execution_enabled"])
            self.assertEqual(len(body_h["data"]["holdings"]), 1)
            self.assertEqual(body_h["data"]["holdings"][0]["instrument"]["isin"], "INE002A01018")
            self.assertIsNone(body_h["data"]["holdings"][0]["pnl"])

            # 2. CASH positions dispatch
            st_cash, body_cash = _dispatch_api(h, "GET", "/api/brokers/groww/positions?segment=cash")
            self.assertEqual(st_cash, 200)
            self.assertEqual(body_cash["status"], "SUCCESS")
            self.assertEqual(body_cash["provenance"]["segment"], "CASH")
            self.assertEqual(body_cash["data"]["positions"][0]["instrument"]["segment"], "CM")
            self.assertIsNone(body_cash["data"]["positions"][0]["unrealised_pnl"])

            # 3. FNO positions dispatch
            st_fno, body_fno = _dispatch_api(h, "GET", "/api/brokers/groww/positions?segment=FNO")
            self.assertEqual(st_fno, 200)
            self.assertEqual(body_fno["status"], "SUCCESS")
            self.assertEqual(body_fno["provenance"]["segment"], "FNO")
            self.assertEqual(body_fno["data"]["positions"][0]["instrument"]["segment"], "FO")
            self.assertEqual(body_fno["data"]["positions"][0]["instrument"]["derivative_type"], "CE")

            # 4. Backward compatibility when segment is omitted
            st_omit, body_omit = _dispatch_api(h, "GET", "/api/brokers/groww/positions")
            self.assertEqual(st_omit, 200)
            self.assertEqual(body_omit["status"], "SUCCESS")
            self.assertIsNone(body_omit["provenance"]["segment"])

            # 5. Invalid or duplicate segment rejected with 400
            st_bad, body_bad = _dispatch_api(h, "GET", "/api/brokers/groww/positions?segment=CRYPTO")
            self.assertEqual(st_bad, 400)
            self.assertIn("Invalid positions segment", body_bad["error"])

            st_dup, _ = _dispatch_api(h, "GET", "/api/brokers/groww/positions?segment=CASH&segment=FNO")
            self.assertEqual(st_dup, 400)

            # 6. Malformed provider JSON fails closed without crashing
            runtime.groww_adapter._http_requester = lambda m, u, hdrs, b: (200, b"{bad-json")
            st_mal, body_mal = _dispatch_api(h, "GET", "/api/brokers/groww/holdings")
            self.assertEqual(st_mal, 200)
            self.assertEqual(body_mal["status"], "ERROR")
            self.assertEqual(body_mal["data"], {"holdings": []})

            # 7. Secret/token redaction check across all payloads
            serialized = json.dumps([body_h, body_cash, body_fno, body_omit, body_bad, body_mal])
            for sec in ("groww-key-synthetic-1", "groww-sec-synthetic-2", "groww-tok-synthetic-999"):
                self.assertNotIn(sec, serialized)


if __name__ == "__main__":
    unittest.main()
