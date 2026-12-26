"""Focused tests for GrowwBrokerAdapter (Office Mac / local-first, zero network I/O)."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from unittest.mock import patch

from backend.app.brokers import (
    BrokerCapability,
    BrokerProviderRegistry,
    CapabilityState,
    ConnectionState,
    DuplicateProviderError,
    GROWW_DESCRIPTOR,
    OpenPosition,
    PortfolioHolding,
    ProviderId,
    build_default_broker_registry,
)
from backend.app.brokers.adapters.groww_adapter import GrowwBrokerAdapter
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api


class TestGrowwAdapter(unittest.TestCase):
    def test_01_construction_and_status_make_zero_network_or_auth_calls(self) -> None:
        with patch("urllib.request.urlopen", side_effect=AssertionError("Network forbidden")), patch(
            "socket.create_connection", side_effect=AssertionError("Socket forbidden")
        ):
            adapter = GrowwBrokerAdapter(environ={})
            status = adapter.inspect_status()

        self.assertEqual(status["provider_id"], "groww")
        self.assertEqual(status["connection_state"], ConnectionState.NOT_CONFIGURED.value)
        self.assertFalse(status["authenticated"])
        self.assertFalse(status["data_connected"])
        self.assertTrue(status["read_only"])
        self.assertEqual(status["capabilities"][BrokerCapability.ORDER_EXECUTION.value], CapabilityState.UNSUPPORTED.value)

    def test_02_registry_and_duplicate_rejection(self) -> None:
        reg = build_default_broker_registry()
        self.assertEqual(reg.get("groww"), GROWW_DESCRIPTOR)
        with self.assertRaises(DuplicateProviderError):
            reg.register(GROWW_DESCRIPTOR)

        custom = BrokerProviderRegistry()
        custom.register(GROWW_DESCRIPTOR)
        self.assertEqual(custom.get_capability_state("groww", BrokerCapability.AUTHENTICATION), CapabilityState.SUPPORTED)
        self.assertEqual(custom.get_capability_state("groww", BrokerCapability.PORTFOLIO_HOLDINGS), CapabilityState.NOT_VERIFIED)
        self.assertEqual(custom.get_capability_state("groww", BrokerCapability.ORDER_EXECUTION), CapabilityState.UNSUPPORTED)

    def test_03_quote_candle_and_missing_value_preservation(self) -> None:
        adapter = GrowwBrokerAdapter(environ={})
        q = adapter.normalize_quote(
            {
                "symbol": "TCS",
                "exchange": "NSE",
                "segment": "CM",
                "instrument_token": "11536",
                "last_price": 3950.5,
                "availability_status": "UNAVAILABLE",
                "freshness_status": "UNAVAILABLE",
            }
        )
        self.assertEqual(q.instrument.provider_id, ProviderId.GROWW)
        self.assertEqual(q.instrument.trading_symbol, "TCS")
        self.assertEqual(q.last_price, 3950.5)
        self.assertIsNone(q.open_price)
        self.assertIsNone(q.volume)
        self.assertIsNone(q.open_interest)

        c = adapter.normalize_candle({"open": 100.0, "close": 102.0}, instrument=q.instrument, interval="1D")
        self.assertEqual(c.open, 100.0)
        self.assertEqual(c.close, 102.0)
        self.assertIsNone(c.high)
        self.assertIsNone(c.low)
        self.assertIsNone(c.volume)

        # Explicit unverified/unconfigured boundary returns without network
        self.assertEqual(adapter.get_quote("TCS")["status"], CapabilityState.NOT_CONFIGURED.value)
        self.assertEqual(adapter.get_holdings()["status"], CapabilityState.NOT_VERIFIED.value)
        self.assertEqual(adapter.get_positions()["status"], CapabilityState.NOT_VERIFIED.value)

    def test_04_holdings_vs_positions_separation(self) -> None:
        adapter = GrowwBrokerAdapter(environ={})
        holding = adapter.normalize_holding({"symbol": "INFY", "quantity": 25, "average_price": 1500.0})
        pos = adapter.normalize_position(
            {"symbol": "NIFTY26DEC25000PE", "net_quantity": -75, "strike": 25000, "option_type": "PE"}
        )
        self.assertIsInstance(holding, PortfolioHolding)
        self.assertIsInstance(pos, OpenPosition)
        self.assertIsNot(type(holding), type(pos))
        self.assertEqual(holding.quantity, 25)
        self.assertIsNone(holding.pnl)
        self.assertEqual(pos.instrument.segment, "FO")
        self.assertEqual(pos.instrument.derivative_type, "PE")
        self.assertEqual(pos.net_quantity, -75)
        self.assertIsNone(pos.total_pnl)

    def test_05_status_endpoint_reports_groww_and_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = TradeLensAppRuntime(
                state_dir=Path(tmp) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                    "TRADELENS_PUBLIC_EOD_DISABLE": "1",
                    "GROWW_API_KEY": "groww-secret-key-12345",
                    "GROWW_ACCESS_TOKEN": "groww-secret-token-67890",
                }
            )
            handler_cls = make_api_handler(runtime)
            with patch("urllib.request.urlopen", side_effect=AssertionError("Network forbidden")):
                st, payload = _dispatch_api(handler_cls, "GET", "/api/brokers/status")

            self.assertEqual(st, 200)
            self.assertFalse(payload["order_execution_enabled"])
            by_id = {p["provider_id"]: p for p in payload["providers"]}
            self.assertEqual(by_id["groww"]["connection_state"], "AUTH_REQUIRED")
            self.assertFalse(by_id["groww"]["authenticated"])
            self.assertFalse(by_id["groww"]["data_connected"])
            self.assertEqual(by_id["zerodha"]["connection_state"], "NOT_CONFIGURED")

            serialized = json.dumps(payload)
            self.assertNotIn("groww-secret-key-12345", serialized)
            self.assertNotIn("groww-secret-token-67890", serialized)

    def test_06_explicit_token_lifecycle_expiry_logout_and_no_order_methods(self) -> None:
        adapter = GrowwBrokerAdapter(environ={"GROWW_API_KEY": "groww-key-1"})
        self.assertEqual(adapter.inspect_status()["connection_state"], ConnectionState.AUTH_REQUIRED.value)

        # Invalid empty/whitespace token rejected
        bad = adapter.set_access_token("  ")
        self.assertEqual(bad["status"], "INVALID_REQUEST")
        self.assertFalse(adapter.inspect_status()["authenticated"])

        # Explicit user token activation (in-memory only, data_connected=False)
        ok = adapter.set_access_token("groww-daily-tok-abc")
        self.assertEqual(ok["status"], "AUTHENTICATED")
        self.assertTrue(adapter.inspect_status()["authenticated"])
        self.assertFalse(adapter.inspect_status()["data_connected"])
        self.assertIn("groww-daily-tok-abc", adapter.active_secrets())

        # Explicit logout clears local in-memory token
        out = adapter.logout()
        self.assertEqual(out["status"], "LOGGED_OUT")
        self.assertEqual(out["session_scope"], "LOCAL_ONLY")
        self.assertFalse(adapter.inspect_status()["authenticated"])
        self.assertEqual(adapter.inspect_status()["connection_state"], ConnectionState.AUTH_REQUIRED.value)

        # Ensure no order execution methods exist
        for forbidden in ("place_order", "modify_order", "cancel_order", "smart_order"):
            self.assertFalse(hasattr(adapter, forbidden))

    def test_07_mocked_holdings_and_positions_cash_and_fno_with_missing_values(self) -> None:
        calls: List[Tuple[str, str, Dict[str, str]]] = []

        def fake_http(method: str, url: str, headers: Dict[str, str], body: Optional[bytes]) -> Tuple[int, bytes]:
            calls.append((method, url, headers))
            if url.endswith("/holdings/user"):
                return 200, json.dumps(
                    {
                        "holdings": [
                            {
                                "isin": "INE002A01018",
                                "trading_symbol": "RELIANCE",
                                "quantity": 10,
                                "average_price": 2450.5,
                            },
                            {
                                "trading_symbol": "TCS",
                                "quantity": 5,
                            },
                        ]
                    }
                ).encode("utf-8")
            if url.endswith("/positions/user?segment=CASH"):
                return 200, json.dumps(
                    {
                        "positions": [
                            {
                                "trading_symbol": "INFY",
                                "isin": "INE009A01021",
                                "segment": "CASH",
                                "exchange": "NSE",
                                "product": "CNC",
                                "net_quantity": 4,
                                "net_price": 1520.0,
                                "realised_pnl": 120.5,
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
                                "expiry_date": "2026-12-31",
                                "net_quantity": -75,
                                "realised_pnl": -450.0,
                                "unrealised_pnl": 900.0,
                            }
                        ]
                    }
                ).encode("utf-8")
            raise AssertionError(f"Unexpected URL {url}")

        adapter = GrowwBrokerAdapter(environ={}, http_requester=fake_http, access_token="groww-tok-xyz")
        h_res = adapter.get_holdings()
        self.assertEqual(h_res["status"], "SUCCESS")
        self.assertEqual(len(h_res["holdings"]), 2)
        self.assertIsInstance(h_res["holdings"][0], PortfolioHolding)
        self.assertEqual(h_res["holdings"][0].instrument.isin, "INE002A01018")
        self.assertEqual(h_res["holdings"][0].average_price, 2450.5)
        self.assertIsNone(h_res["holdings"][1].average_price)
        self.assertIsNone(h_res["holdings"][1].pnl)

        p_cash = adapter.get_positions(segment="CASH")
        self.assertEqual(p_cash["status"], "SUCCESS")
        self.assertIsInstance(p_cash["positions"][0], OpenPosition)
        self.assertEqual(p_cash["positions"][0].instrument.segment, "CM")
        self.assertEqual(p_cash["positions"][0].realised_pnl, 120.5)
        self.assertIsNone(p_cash["positions"][0].unrealised_pnl)

        p_fno = adapter.get_positions(segment="FNO")
        self.assertEqual(p_fno["status"], "SUCCESS")
        self.assertEqual(p_fno["positions"][0].instrument.segment, "FO")
        self.assertEqual(p_fno["positions"][0].instrument.strike, 25000.0)
        self.assertEqual(p_fno["positions"][0].instrument.derivative_type, "CE")
        self.assertEqual(p_fno["positions"][0].net_quantity, -75)
        self.assertIsNone(p_fno["positions"][0].total_pnl)

        for method, _, hdrs in calls:
            self.assertEqual(method, "GET")
            self.assertEqual(hdrs.get("Authorization"), "Bearer groww-tok-xyz")
            self.assertEqual(hdrs.get("X-API-VERSION"), "1.0")

    def test_08_http_errors_expiry_rate_limit_5xx_network_and_malformed_json(self) -> None:
        # 401/403 triggers AUTH_REQUIRED and clears token
        adapter_401 = GrowwBrokerAdapter(
            environ={},
            http_requester=lambda m, u, h, b: (401, b'{"status":"FAILURE"}'),
            access_token="expired-tok",
        )
        res_401 = adapter_401.get_holdings()
        self.assertEqual(res_401["status"], ConnectionState.AUTH_REQUIRED.value)
        self.assertFalse(adapter_401.inspect_status()["authenticated"])
        self.assertTrue(adapter_401.inspect_status()["diagnostics"]["auth_expired"])

        adapter_403 = GrowwBrokerAdapter(
            environ={},
            http_requester=lambda m, u, h, b: (403, b""),
            access_token="forbidden-tok",
        )
        self.assertEqual(adapter_403.get_positions()["status"], ConnectionState.AUTH_REQUIRED.value)

        # 429 rate limit
        adapter_429 = GrowwBrokerAdapter(
            environ={},
            http_requester=lambda m, u, h, b: (429, b""),
            access_token="tok",
        )
        self.assertEqual(adapter_429.get_holdings()["status"], "RATE_LIMITED")

        # 5xx upstream error
        adapter_503 = GrowwBrokerAdapter(
            environ={},
            http_requester=lambda m, u, h, b: (503, b""),
            access_token="tok",
        )
        self.assertEqual(adapter_503.get_positions()["status"], "UNAVAILABLE")

        # Network error
        def _net_err(*args):
            raise ConnectionError("network down")

        adapter_net = GrowwBrokerAdapter(environ={}, http_requester=_net_err, access_token="tok")
        self.assertEqual(adapter_net.get_holdings()["status"], "UNAVAILABLE")

        # Malformed JSON
        adapter_bad_json = GrowwBrokerAdapter(
            environ={},
            http_requester=lambda m, u, h, b: (200, b"{not-json"),
            access_token="tok",
        )
        self.assertEqual(adapter_bad_json.get_holdings()["status"], "ERROR")

    def test_09_api_key_approval_auth_checksum_expiry_and_protected_endpoints(self) -> None:
        fixed_now = 1719830400
        captured_reqs: List[Tuple[str, str, Dict[str, str], Optional[bytes]]] = []

        def fake_http(method: str, url: str, headers: Dict[str, str], body: Optional[bytes]) -> Tuple[int, bytes]:
            captured_reqs.append((method, url, headers, body))
            if url.endswith("/token/api/access"):
                return 200, json.dumps(
                    {
                        "token": "groww-issued-jwt-secret-999",
                        "tokenRefId": "ref-abc-1",
                        "sessionName": "personal-ro",
                        "expiry": "2026-12-25T06:00:00+05:30",
                        "isActive": True,
                    }
                ).encode("utf-8")
            if url.endswith("/holdings/user"):
                return 200, json.dumps({"holdings": [{"trading_symbol": "RELIANCE", "quantity": 2}]}).encode("utf-8")
            raise AssertionError(f"Unexpected URL {url}")

        # 1. Missing key/secret fail closed without network
        missing_secret = GrowwBrokerAdapter(environ={"GROWW_API_KEY": "k-only"}, http_requester=fake_http)
        self.assertEqual(missing_secret.authenticate()["status"], ConnectionState.NOT_CONFIGURED.value)
        self.assertEqual(len(captured_reqs), 0)

        # 2. Checksum = SHA-256(API_SECRET + timestamp), timestamp validity window enforced
        expected_checksum = hashlib.sha256(b"groww-sec-synthetic-4561719830400").hexdigest()
        self.assertEqual(
            GrowwBrokerAdapter.build_approval_checksum("groww-sec-synthetic-456", "1719830400"),
            expected_checksum,
        )
        adapter_stale = GrowwBrokerAdapter(
            environ={"GROWW_API_KEY": "groww-key-123", "GROWW_API_SECRET": "groww-sec-synthetic-456"},
            http_requester=fake_http,
            time_provider=lambda: float(fixed_now),
        )
        stale_res = adapter_stale.authenticate(timestamp=str(fixed_now - 700))
        self.assertEqual(stale_res["status"], "INVALID_REQUEST")
        self.assertEqual(len(captured_reqs), 0)

        # 3. Protected HTTP endpoint POST /api/brokers/groww/authenticate reuses persistent adapter & redacts secrets
        with tempfile.TemporaryDirectory() as tmp:
            rt = TradeLensAppRuntime(
                state_dir=Path(tmp) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                    "TRADELENS_PUBLIC_EOD_DISABLE": "1",
                    "GROWW_API_KEY": "groww-key-synthetic-123",
                    "GROWW_API_SECRET": "groww-sec-synthetic-456",
                }
            )
            rt.groww_adapter._http_requester = fake_http
            rt.groww_adapter._time_provider = lambda: float(fixed_now)
            h = make_api_handler(rt)

            # Status before auth shows ready_for_authentication=True and triggers zero network calls
            st_pre, body_pre = _dispatch_api(h, "GET", "/api/brokers/status")
            self.assertEqual(st_pre, 200)
            g_pre = {p["provider_id"]: p for p in body_pre["providers"]}["groww"]
            self.assertTrue(g_pre["diagnostics"]["ready_for_authentication"])
            self.assertEqual(len(captured_reqs), 0)

            # GET on authenticate route is not allowed / rejected
            st_get, _ = _dispatch_api(h, "GET", "/api/brokers/groww/authenticate")
            self.assertNotEqual(st_get, 200)

            # Explicit POST /api/brokers/groww/authenticate succeeds without leaking token/secret/checksum
            st_auth, body_auth = _dispatch_api(h, "POST", "/api/brokers/groww/authenticate")
            self.assertEqual(st_auth, 200)
            self.assertTrue(body_auth["authenticated"])
            self.assertFalse(body_auth["data_connected"])
            self.assertEqual(body_auth["expiry"], "2026-12-25T06:00:00+05:30")
            serialized_auth = json.dumps(body_auth)
            for secret in ("groww-issued-jwt-secret-999", "groww-sec-synthetic-456", "groww-key-synthetic-123"):
                self.assertNotIn(secret, serialized_auth)

            # Verify exact request sent to Groww /v1/token/api/access
            req_method, req_url, req_hdrs, req_body = captured_reqs[0]
            self.assertEqual(req_method, "POST")
            self.assertEqual(req_url, "https://api.groww.in/v1/token/api/access")
            self.assertEqual(req_hdrs.get("Authorization"), "Bearer groww-key-synthetic-123")
            parsed_req = json.loads(req_body.decode("utf-8"))
            self.assertEqual(parsed_req["key_type"], "approval")
            self.assertEqual(parsed_req["timestamp"], str(fixed_now))
            self.assertEqual(parsed_req["checksum"], expected_checksum)
            # Only /token/api/access was called (no auto-portfolio fetch)
            self.assertEqual(len(captured_reqs), 1)

            # Persistent adapter retains token for subsequent holdings call
            h_res = rt.groww_adapter.get_holdings()
            self.assertEqual(h_res["status"], "SUCCESS")
            self.assertEqual(len(h_res["holdings"]), 1)

            # Token expiry transitions adapter to AUTH_REQUIRED / SESSION_EXPIRED
            rt.groww_adapter._time_provider = lambda: datetime.fromisoformat("2026-12-25T06:00:01+05:30").timestamp()
            st_exp = rt.groww_adapter.inspect_status()
            self.assertEqual(st_exp["connection_state"], ConnectionState.AUTH_REQUIRED.value)
            self.assertFalse(st_exp["authenticated"])
            self.assertTrue(st_exp["diagnostics"]["auth_expired"])

            # Explicit POST /api/brokers/groww/logout clears local session
            st_out, body_out = _dispatch_api(h, "POST", "/api/brokers/groww/logout")
            self.assertEqual(st_out, 200)
            self.assertEqual(body_out["session_scope"], "LOCAL_ONLY")
            self.assertFalse(body_out["authenticated"])

    def test_10_api_key_auth_error_modes_and_inactive_approval(self) -> None:
        base_env = {"GROWW_API_KEY": "k1", "GROWW_API_SECRET": "s1"}

        # Daily approval not enabled (401/403) or isActive=False
        for code in (400, 401, 403, 429, 502):
            ad = GrowwBrokerAdapter(
                environ=base_env,
                http_requester=lambda m, u, h, b, c=code: (c, b"{}"),
            )
            res = ad.authenticate()
            self.assertFalse(res["authenticated"])
            if code == 429:
                self.assertEqual(res["status"], "RATE_LIMITED")
            elif code in (401, 403):
                self.assertEqual(res["status"], ConnectionState.AUTH_REQUIRED.value)
            elif code == 502:
                self.assertEqual(res["status"], "UNAVAILABLE")
            else:
                self.assertEqual(res["status"], "INVALID_REQUEST")

        ad_inactive = GrowwBrokerAdapter(
            environ=base_env,
            http_requester=lambda m, u, h, b: (200, json.dumps({"token": "t1", "isActive": False}).encode("utf-8")),
        )
        self.assertEqual(ad_inactive.authenticate()["status"], ConnectionState.AUTH_REQUIRED.value)

        ad_no_tok = GrowwBrokerAdapter(
            environ=base_env,
            http_requester=lambda m, u, h, b: (200, json.dumps({"isActive": True}).encode("utf-8")),
        )
        self.assertEqual(ad_no_tok.authenticate()["status"], "ERROR")

    def test_11_capability_classification_independent_of_connection_state(self) -> None:
        from backend.app.brokers.capabilities import ANGEL_ONE_DESCRIPTOR, ZERODHA_DESCRIPTOR

        # 1. Credentials absent -> NOT_CONFIGURED, authentication capability still SUPPORTED
        absent = GrowwBrokerAdapter(environ={})
        st_absent = absent.inspect_status()
        self.assertEqual(st_absent["connection_state"], ConnectionState.NOT_CONFIGURED.value)
        self.assertFalse(st_absent["authenticated"])
        self.assertFalse(st_absent["data_connected"])
        self.assertFalse(st_absent["diagnostics"]["credentials_present"])
        self.assertFalse(st_absent["diagnostics"]["ready_for_authentication"])
        self.assertEqual(st_absent["capabilities"][BrokerCapability.AUTHENTICATION.value], CapabilityState.SUPPORTED.value)
        self.assertEqual(st_absent["capabilities"][BrokerCapability.ORDER_EXECUTION.value], CapabilityState.UNSUPPORTED.value)

        # 2. Partial/missing secret -> AUTH_REQUIRED, ready_for_authentication=False
        partial = GrowwBrokerAdapter(environ={"GROWW_API_KEY": "only-key"})
        st_partial = partial.inspect_status()
        self.assertEqual(st_partial["connection_state"], ConnectionState.AUTH_REQUIRED.value)
        self.assertFalse(st_partial["authenticated"])
        self.assertTrue(st_partial["diagnostics"]["credentials_present"])
        self.assertFalse(st_partial["diagnostics"]["ready_for_authentication"])
        self.assertEqual(st_partial["capabilities"][BrokerCapability.AUTHENTICATION.value], CapabilityState.SUPPORTED.value)

        # 3. Full credentials present, unauthenticated -> AUTH_REQUIRED, ready_for_authentication=True
        present = GrowwBrokerAdapter(environ={"GROWW_API_KEY": "k1", "GROWW_API_SECRET": "s1"})
        st_present = present.inspect_status()
        self.assertEqual(st_present["connection_state"], ConnectionState.AUTH_REQUIRED.value)
        self.assertFalse(st_present["authenticated"])
        self.assertFalse(st_present["data_connected"])
        self.assertTrue(st_present["diagnostics"]["ready_for_authentication"])
        self.assertEqual(st_present["capabilities"][BrokerCapability.AUTHENTICATION.value], CapabilityState.SUPPORTED.value)
        self.assertEqual(st_present["capabilities"][BrokerCapability.LIVE_QUOTES.value], CapabilityState.NOT_CONFIGURED.value)
        self.assertEqual(st_present["capabilities"][BrokerCapability.PORTFOLIO_HOLDINGS.value], CapabilityState.NOT_VERIFIED.value)

        # 4. Authenticated session -> AUTHENTICATED, data_connected=False
        present.set_access_token("tok-1")
        st_auth = present.inspect_status()
        self.assertEqual(st_auth["connection_state"], ConnectionState.AUTHENTICATED.value)
        self.assertTrue(st_auth["authenticated"])
        self.assertFalse(st_auth["data_connected"])
        self.assertFalse(st_auth["diagnostics"]["ready_for_authentication"])

        # 5. Expired/rejected session -> AUTH_REQUIRED + auth_expired=True
        present._auth_expired = True
        present._access_token = None
        st_exp = present.inspect_status()
        self.assertEqual(st_exp["connection_state"], ConnectionState.AUTH_REQUIRED.value)
        self.assertFalse(st_exp["authenticated"])
        self.assertTrue(st_exp["diagnostics"]["auth_expired"])

        # 6. Angel One and Zerodha classifications unchanged & order_execution UNSUPPORTED
        self.assertEqual(ANGEL_ONE_DESCRIPTOR.capabilities[BrokerCapability.AUTHENTICATION], CapabilityState.SUPPORTED)
        self.assertEqual(ANGEL_ONE_DESCRIPTOR.capabilities[BrokerCapability.ORDER_EXECUTION], CapabilityState.UNSUPPORTED)
        self.assertEqual(ZERODHA_DESCRIPTOR.capabilities[BrokerCapability.AUTHENTICATION], CapabilityState.NOT_CONFIGURED)
        self.assertEqual(ZERODHA_DESCRIPTOR.capabilities[BrokerCapability.ORDER_EXECUTION], CapabilityState.UNSUPPORTED)


if __name__ == "__main__":
    unittest.main()
