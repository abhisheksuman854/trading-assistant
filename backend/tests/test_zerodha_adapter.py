"""Comprehensive tests for Zerodha Personal API (free tier) portfolio adapter (zero live network I/O)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Dict, Optional, Tuple
from unittest.mock import patch

from backend.app.brokers import (
    BrokerCapability,
    BrokerProviderRegistry,
    CapabilityState,
    ConnectionState,
    DuplicateProviderError,
    OpenPosition,
    PortfolioHolding,
    ProviderId,
    UnifiedBrokerDataService,
    ZERODHA_DESCRIPTOR,
    build_default_broker_registry,
)
from backend.app.brokers.adapters.angel_one_adapter import AngelOneBrokerAdapter
from backend.app.brokers.adapters.groww_adapter import GrowwBrokerAdapter
from backend.app.brokers.adapters.zerodha_adapter import ZerodhaBrokerAdapter
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api


class TestZerodhaAdapter(unittest.TestCase):
    def test_01_construction_and_status_make_zero_network_or_auth_calls(self) -> None:
        with patch("urllib.request.urlopen", side_effect=AssertionError("Network forbidden")), patch(
            "socket.create_connection", side_effect=AssertionError("Socket forbidden")
        ):
            adapter = ZerodhaBrokerAdapter(environ={})
            status = adapter.inspect_status()

        self.assertEqual(status["provider_id"], "zerodha")
        self.assertEqual(status["connection_state"], ConnectionState.NOT_CONFIGURED.value)
        self.assertFalse(status["authenticated"])
        self.assertFalse(status["data_connected"])
        self.assertTrue(status["read_only"])
        self.assertEqual(status["capabilities"][BrokerCapability.ORDER_EXECUTION.value], CapabilityState.UNSUPPORTED.value)
        self.assertEqual(status["capabilities"][BrokerCapability.LIVE_QUOTES.value], CapabilityState.NOT_CONFIGURED.value)

    def test_02_registry_and_capability_distinctions(self) -> None:
        reg = build_default_broker_registry()
        self.assertEqual(
            [p.provider_id for p in reg.list_providers()],
            [ProviderId.ANGEL_ONE, ProviderId.GROWW, ProviderId.ZERODHA],
        )
        self.assertEqual(reg.get("zerodha"), ZERODHA_DESCRIPTOR)
        with self.assertRaises(DuplicateProviderError):
            reg.register(ZERODHA_DESCRIPTOR)

        custom = BrokerProviderRegistry()
        custom.register(ZERODHA_DESCRIPTOR)
        self.assertEqual(custom.get_capability_state("zerodha", BrokerCapability.AUTHENTICATION), CapabilityState.NOT_CONFIGURED)
        self.assertEqual(custom.get_capability_state("zerodha", BrokerCapability.PORTFOLIO_HOLDINGS), CapabilityState.SUPPORTED)
        self.assertEqual(custom.get_capability_state("zerodha", BrokerCapability.OPEN_POSITIONS), CapabilityState.SUPPORTED)
        self.assertEqual(custom.get_capability_state("zerodha", BrokerCapability.LIVE_QUOTES), CapabilityState.NOT_CONFIGURED)
        self.assertEqual(custom.get_capability_state("zerodha", BrokerCapability.ORDER_EXECUTION), CapabilityState.UNSUPPORTED)

    def test_03_login_url_and_explicit_request_token_exchange_without_auto_login(self) -> None:
        captured = []

        def fake_http(method: str, url: str, headers: Dict[str, str], body: Optional[bytes]) -> Tuple[int, bytes]:
            captured.append((method, url, headers, body))
            return 200, json.dumps(
                {"status": "success", "data": {"access_token": "daily-tok-123", "login_time": "2026-12-24 09:15:00"}}
            ).encode("utf-8")

        adapter = ZerodhaBrokerAdapter(
            environ={"KITE_API_KEY": "my-kite-key", "KITE_API_SECRET": "my-kite-sec"},
            http_requester=fake_http,
        )
        # No automatic login during construction or status inspection
        self.assertEqual(len(captured), 0)
        self.assertEqual(adapter.inspect_status()["connection_state"], ConnectionState.AUTH_REQUIRED.value)

        login_url = adapter.build_login_url()
        self.assertEqual(login_url, "https://kite.zerodha.com/connect/login?v=3&api_key=my-kite-key")

        res = adapter.exchange_request_token("req-tok-abc")
        self.assertEqual(res["status"], "SUCCESS")
        self.assertTrue(res["authenticated"])
        self.assertEqual(captured[0][0], "POST")
        self.assertTrue(captured[0][1].endswith("/session/token"))
        self.assertEqual(captured[0][2]["X-Kite-Version"], "3")
        self.assertNotIn("my-kite-sec", captured[0][3].decode("utf-8"))

        st = adapter.inspect_status()
        self.assertEqual(st["connection_state"], ConnectionState.AUTHENTICATED.value)
        self.assertTrue(st["authenticated"])
        # Free Personal plan has no live market feed -> data_connected stays False
        self.assertFalse(st["data_connected"])

    def test_04_holdings_and_positions_normalization_empty_and_missing_values(self) -> None:
        def fake_http(method: str, url: str, headers: Dict[str, str], body: Optional[bytes]) -> Tuple[int, bytes]:
            self.assertEqual(headers["X-Kite-Version"], "3")
            self.assertEqual(headers["Authorization"], "token k1:t1")
            if url.endswith("/portfolio/holdings"):
                return 200, json.dumps(
                    {
                        "status": "success",
                        "data": [
                            {
                                "tradingsymbol": "INFY",
                                "exchange": "NSE",
                                "instrument_token": 408065,
                                "isin": "INE009A01021",
                                "quantity": 15,
                                "average_price": 1500.0,
                                "last_price": None,
                                "pnl": None,
                            }
                        ],
                    }
                ).encode("utf-8")
            if url.endswith("/portfolio/positions"):
                return 200, json.dumps(
                    {
                        "status": "success",
                        "data": {
                            "net": [
                                {
                                    "tradingsymbol": "BANKNIFTY26DEC52000CE",
                                    "exchange": "NFO",
                                    "instrument_token": 999123,
                                    "product": "NRML",
                                    "quantity": 30,
                                    "buy_quantity": 30,
                                    "sell_quantity": 0,
                                    "buy_price": 210.5,
                                    "sell_price": None,
                                    "last_price": 225.0,
                                    "realised": 0.0,
                                    "unrealised": 435.0,
                                    "pnl": 435.0,
                                }
                            ],
                            "day": [],
                        },
                    }
                ).encode("utf-8")
            raise AssertionError(f"Unexpected endpoint {url}")

        adapter = ZerodhaBrokerAdapter(
            environ={"KITE_API_KEY": "k1", "KITE_ACCESS_TOKEN": "t1"},
            http_requester=fake_http,
        )
        h_res = adapter.get_holdings()
        self.assertEqual(h_res["status"], "SUCCESS")
        self.assertEqual(len(h_res["holdings"]), 1)
        h = h_res["holdings"][0]
        self.assertIsInstance(h, PortfolioHolding)
        self.assertEqual(h.instrument.trading_symbol, "INFY")
        self.assertEqual(h.instrument.isin, "INE009A01021")
        self.assertEqual(h.quantity, 15)
        self.assertIsNone(h.last_price)
        self.assertIsNone(h.pnl)

        p_res = adapter.get_positions()
        self.assertEqual(p_res["status"], "SUCCESS")
        self.assertEqual(len(p_res["positions"]), 1)
        p = p_res["positions"][0]
        self.assertIsInstance(p, OpenPosition)
        self.assertIsNot(type(h), type(p))
        self.assertEqual(p.instrument.exchange, "NFO")
        self.assertEqual(p.instrument.segment, "FO")
        self.assertEqual(p.net_quantity, 30)
        self.assertIsNone(p.sell_average_price)
        self.assertEqual(p.total_pnl, 435.0)

        # Empty portfolio responses
        empty_adapter = ZerodhaBrokerAdapter(
            environ={"KITE_API_KEY": "k1", "KITE_ACCESS_TOKEN": "t1"},
            http_requester=lambda m, u, hdr, b: (
                200,
                json.dumps({"status": "success", "data": [] if u.endswith("holdings") else {"net": [], "day": []}}).encode("utf-8"),
            ),
        )
        self.assertEqual(empty_adapter.get_holdings()["status"], "SUCCESS")
        self.assertEqual(empty_adapter.get_holdings()["holdings"], [])
        self.assertEqual(empty_adapter.get_positions()["status"], "SUCCESS")
        self.assertEqual(empty_adapter.get_positions()["positions"], [])

    def test_05_http_errors_rate_limits_malformed_json_and_token_expiry(self) -> None:
        # 401 / 403 clears in-memory token and marks AUTH_REQUIRED (never auto-refreshes)
        for code in (401, 403):
            adapter = ZerodhaBrokerAdapter(
                environ={"KITE_API_KEY": "k1", "KITE_ACCESS_TOKEN": "expired-tok"},
                http_requester=lambda m, u, h, b, c=code: (c, b'{"status":"error"}'),
            )
            res = adapter.get_holdings()
            self.assertEqual(res["status"], ConnectionState.AUTH_REQUIRED.value)
            self.assertEqual(adapter.inspect_status()["connection_state"], ConnectionState.AUTH_REQUIRED.value)
            self.assertFalse(adapter.inspect_status()["authenticated"])

        # 429 rate limit
        r429 = ZerodhaBrokerAdapter(
            environ={"KITE_API_KEY": "k1", "KITE_ACCESS_TOKEN": "t1"},
            http_requester=lambda m, u, h, b: (429, b"rate limited"),
        ).get_positions()
        self.assertEqual(r429["status"], CapabilityState.UNAVAILABLE.value)

        # 5xx, network failure, malformed JSON, unexpected schema
        for bad_http in (
            lambda m, u, h, b: (503, b"service unavailable"),
            lambda m, u, h, b: (_ for _ in ()).throw(OSError("network down")),
            lambda m, u, h, b: (200, b"{bad json"),
            lambda m, u, h, b: (200, b'{"status":"success","data":"wrong_type"}'),
        ):
            r_err = ZerodhaBrokerAdapter(
                environ={"KITE_API_KEY": "k1", "KITE_ACCESS_TOKEN": "t1"},
                http_requester=bad_http,
            ).get_holdings()
            self.assertEqual(r_err["status"], "ERROR")
            self.assertEqual(r_err["holdings"], [])

    def test_06_unified_service_and_status_endpoint_redaction(self) -> None:
        reg = build_default_broker_registry()
        z_adapter = ZerodhaBrokerAdapter(
            environ={"KITE_API_KEY": "k1", "KITE_ACCESS_TOKEN": "t1"},
            http_requester=lambda m, u, h, b: (
                200,
                json.dumps({"status": "success", "data": [] if u.endswith("holdings") else {"net": [], "day": []}}).encode("utf-8"),
            ),
        )
        svc = UnifiedBrokerDataService(
            registry=reg,
            adapters={
                ProviderId.ANGEL_ONE: AngelOneBrokerAdapter(),
                ProviderId.GROWW: GrowwBrokerAdapter(environ={}),
                ProviderId.ZERODHA: z_adapter,
            },
        )
        h_env = svc.get_holdings("zerodha")
        self.assertEqual(h_env["status"], "SUCCESS")
        self.assertEqual(h_env["provenance"]["source"], "ZERODHA_HOLDINGS")
        self.assertFalse(h_env["order_execution_enabled"])

        q_env = svc.get_quote("zerodha", symbol="INFY", exchange="NSE", segment="CM")
        self.assertEqual(q_env["status"], "NOT_CONFIGURED")

        with tempfile.TemporaryDirectory() as tmp:
            runtime = TradeLensAppRuntime(
                state_dir=Path(tmp) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                    "TRADELENS_PUBLIC_EOD_DISABLE": "1",
                    "KITE_API_KEY": "kite-secret-key-12345",
                    "KITE_API_SECRET": "kite-api-secret-99999",
                    "KITE_ACCESS_TOKEN": "kite-secret-token-67890",
                }
            )
            handler_cls = make_api_handler(runtime)
            with patch("urllib.request.urlopen", side_effect=AssertionError("Network forbidden")):
                st, payload = _dispatch_api(handler_cls, "GET", "/api/brokers/status")
            self.assertEqual(st, 200)
            serialized = json.dumps(payload)
            for sec in ("kite-secret-key-12345", "kite-api-secret-99999", "kite-secret-token-67890"):
                self.assertNotIn(sec, serialized)


if __name__ == "__main__":
    unittest.main()
