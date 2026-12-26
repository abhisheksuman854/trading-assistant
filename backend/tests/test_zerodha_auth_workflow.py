"""Focused security and workflow tests for Zerodha Personal API authentication (Lesson 11.6.7)."""

from __future__ import annotations

import io
import json
import logging
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse
import urllib.error
import urllib.request
from unittest.mock import patch

from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.app.runtime.security import RedactingLogFilter
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api


def _dispatch_raw(
    handler_cls,
    method: str,
    path: str,
    *,
    client_ip: str = "127.0.0.1",
    host: str = "127.0.0.1:8000",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[Dict[str, object]] = None,
) -> Tuple[int, Dict[str, object]]:
    body_bytes = json.dumps(body).encode("utf-8") if body is not None else b""
    hdr_lines = [f"Host: {host}"]
    for k, v in (headers or {}).items():
        hdr_lines.append(f"{k}: {v}")
    if body is not None:
        hdr_lines.append("Content-Type: application/json")
        hdr_lines.append(f"Content-Length: {len(body_bytes)}")
    raw_req = (f"{method} {path} HTTP/1.1\r\n" + "\r\n".join(hdr_lines) + "\r\n\r\n").encode("utf-8") + body_bytes
    rfile = io.BytesIO(raw_req)
    wfile = io.BytesIO()

    class _MockSock:
        def makefile(self, mode: str, *args, **kwargs):
            return rfile if "r" in mode else wfile

        def sendall(self, data: bytes) -> None:
            wfile.write(data)

        def setsockopt(self, *args, **kwargs) -> None:
            pass

        def close(self) -> None:
            pass

    handler_cls(_MockSock(), (client_ip, 54321), None)
    raw = wfile.getvalue()
    head, _, resp_body = raw.partition(b"\r\n\r\n")
    status_code = int(head.decode("utf-8", errors="replace").split("\r\n")[0].split(" ", 2)[1])
    payload = json.loads(resp_body.decode("utf-8")) if resp_body else {}
    return status_code, payload


class TestZerodhaAuthWorkflow(unittest.TestCase):
    def _new_runtime(self, tmp: str, *, with_creds: bool = True) -> TradeLensAppRuntime:
        env = {
            "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
            "TRADELENS_PUBLIC_EOD_DISABLE": "1",
        }
        if with_creds:
            env["KITE_API_KEY"] = "kite-key-synthetic-123"
            env["KITE_API_SECRET"] = "kite-sec-synthetic-456"
        return TradeLensAppRuntime(environ=env)

    def test_01_missing_config_rejected_and_unsolicited_callback_forbidden(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._new_runtime(tmp, with_creds=False)
            h = make_api_handler(rt)

            st_login, body_login = _dispatch_api(h, "POST", "/api/brokers/zerodha/login-url")
            self.assertEqual(st_login, 400)
            self.assertEqual(body_login["status"], "NOT_CONFIGURED")

            # Unsolicited callback without prior login-url must be rejected (403)
            st_cb, body_cb = _dispatch_api(
                h, "GET", "/api/brokers/zerodha/callback?request_token=unsolicited&action=login&state=fake&status=success"
            )
            self.assertEqual(st_cb, 403)
            self.assertFalse(body_cb["authenticated"])

    def test_02_explicit_login_callback_exchange_redaction_and_logout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._new_runtime(tmp, with_creds=True)

            def fake_http(method: str, url: str, headers: Dict[str, str], body: Optional[bytes]) -> Tuple[int, bytes]:
                if url.endswith("/session/token"):
                    return 200, json.dumps(
                        {
                            "status": "success",
                            "data": {"access_token": "kite-access-secret-789", "login_time": "2026-12-24 09:15:00"},
                        }
                    ).encode("utf-8")
                if url.endswith("/portfolio/holdings"):
                    return 200, json.dumps({"status": "success", "data": []}).encode("utf-8")
                raise AssertionError(f"Unexpected URL {url}")

            rt.zerodha_adapter._http_requester = fake_http
            h = make_api_handler(rt)

            # 1. Generate CSRF-bound login URL and verify redirect_params round-trip
            st_url, body_url = _dispatch_api(h, "POST", "/api/brokers/zerodha/login-url")
            self.assertEqual(st_url, 200)
            self.assertEqual(body_url["status"], "READY")
            self.assertTrue(body_url["state_issued"])
            self.assertEqual(body_url["redirect_url"], "http://127.0.0.1:8000/api/brokers/zerodha/callback")
            self.assertNotIn("kite-sec-synthetic-456", json.dumps(body_url))

            parsed_url = urlparse(body_url["login_url"])
            self.assertEqual(parsed_url.netloc, "kite.zerodha.com")
            login_qs = parse_qs(parsed_url.query)
            self.assertEqual(login_qs.get("api_key"), ["kite-key-synthetic-123"])
            self.assertIn("redirect_params", login_qs)
            issued_state = parse_qs(unquote(login_qs["redirect_params"][0])).get("state", [None])[0]
            self.assertIsNotNone(issued_state)
            self.assertEqual(issued_state, rt.zerodha_adapter._pending_login_state)

            # 2. Wrong state rejected (403) and consumes pending state
            st_bad_state, _ = _dispatch_api(
                h, "GET", "/api/brokers/zerodha/callback?request_token=req123&action=login&state=wrong-state&status=success"
            )
            self.assertEqual(st_bad_state, 403)
            self.assertIsNone(rt.zerodha_adapter._pending_login_state)

            # 3. Re-issue valid state via login-url and complete callback using redirect_params state
            st_url2, body_url2 = _dispatch_api(h, "POST", "/api/brokers/zerodha/login-url")
            self.assertEqual(st_url2, 200)
            valid_state = parse_qs(unquote(parse_qs(urlparse(body_url2["login_url"]).query)["redirect_params"][0]))["state"][0]
            st_ok, body_ok = _dispatch_api(
                h,
                "GET",
                f"/api/brokers/zerodha/callback?request_token=req-tok-xyz&action=login&state={valid_state}&status=success",
            )
            self.assertEqual(st_ok, 200)
            self.assertTrue(body_ok["authenticated"])
            serialized_ok = json.dumps(body_ok)
            for secret in ("kite-access-secret-789", "kite-sec-synthetic-456", "req-tok-xyz", valid_state):
                self.assertNotIn(secret, serialized_ok)

            # Replay of same callback state must be rejected (403)
            st_replay, _ = _dispatch_api(
                h,
                "GET",
                f"/api/brokers/zerodha/callback?request_token=req-tok-xyz&action=login&state={valid_state}&status=success",
            )
            self.assertEqual(st_replay, 403)

            # 4. Status shows AUTHENTICATED (data_connected=False) without leaking tokens
            st_status, body_status = _dispatch_api(h, "GET", "/api/brokers/status")
            self.assertEqual(st_status, 200)
            self.assertFalse(body_status["order_execution_enabled"])
            z_status = {p["provider_id"]: p for p in body_status["providers"]}["zerodha"]
            self.assertEqual(z_status["connection_state"], "AUTHENTICATED")
            self.assertTrue(z_status["authenticated"])
            self.assertFalse(z_status["data_connected"])
            self.assertNotIn("kite-access-secret-789", json.dumps(body_status))

            # 5. Explicit local logout clears in-memory session without claiming broker revocation
            st_out, body_out = _dispatch_api(h, "POST", "/api/brokers/zerodha/logout")
            self.assertEqual(st_out, 200)
            self.assertEqual(body_out["session_scope"], "LOCAL_ONLY")
            self.assertFalse(body_out["broker_session_revoked"])
            self.assertFalse(body_out["authenticated"])
            self.assertIsNone(rt.zerodha_adapter._access_token)

    def test_03_invalid_callback_status_and_remote_authorization_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._new_runtime(tmp, with_creds=True)
            h = make_api_handler(rt)

            st_cancel, body_cancel = _dispatch_api(
                h, "GET", "/api/brokers/zerodha/callback?status=cancelled&state=abc"
            )
            self.assertEqual(st_cancel, 400)
            self.assertEqual(body_cancel["status"], "AUTH_REQUIRED")

            # Remote IP / bad Host blocked on auth endpoints and callback
            st_ip, _ = _dispatch_api(h, "POST", "/api/brokers/zerodha/login-url", client_ip="203.0.113.55")
            self.assertEqual(st_ip, 403)
            st_cb_ip, _ = _dispatch_api(
                h, "GET", "/api/brokers/zerodha/callback?status=success&action=login&state=abc&request_token=xyz",
                client_ip="203.0.113.55",
            )
            self.assertEqual(st_cb_ip, 403)
            st_host, _ = _dispatch_api(h, "POST", "/api/brokers/zerodha/logout", host="evil.attacker.com:8000")
            self.assertEqual(st_host, 403)
            st_cb_host, _ = _dispatch_api(
                h, "GET", "/api/brokers/zerodha/callback?status=success&action=login&state=abc&request_token=xyz",
                host="evil.attacker.com:8000",
            )
            self.assertEqual(st_cb_host, 403)
            st_cb_origin, _ = _dispatch_raw(
                h,
                "GET",
                "/api/brokers/zerodha/callback?status=success&action=login&state=abc&request_token=xyz",
                headers={"Origin": "https://evil.attacker.com"},
            )
            self.assertEqual(st_cb_origin, 403)

    def test_04_callback_without_bearer_when_loopback_auth_required_and_param_hardening(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._new_runtime(tmp, with_creds=True)
            rt.remote_access.require_auth_on_loopback = True
            rt.zerodha_adapter._http_requester = lambda m, u, hdrs, b: (
                200,
                json.dumps({"status": "success", "data": {"access_token": "tok-loop-999"}}).encode("utf-8"),
            )
            h = make_api_handler(rt)

            # Other broker routes still require Bearer token when require_auth_on_loopback=True
            st_status_no_auth, _ = _dispatch_api(h, "GET", "/api/brokers/status")
            self.assertIn(st_status_no_auth, (401, 403))
            st_holdings_no_auth, _ = _dispatch_api(h, "GET", "/api/brokers/zerodha/holdings")
            self.assertIn(st_holdings_no_auth, (401, 403))

            # Issue state via adapter and test browser callback WITHOUT Bearer token
            login_res = rt.zerodha_adapter.initiate_login()
            valid_state = parse_qs(unquote(parse_qs(urlparse(login_res["login_url"]).query)["redirect_params"][0]))["state"][0]

            # Duplicated parameters rejected (400)
            st_dup, body_dup = _dispatch_api(
                h, "GET", f"/api/brokers/zerodha/callback?request_token=a&request_token=b&action=login&state={valid_state}&status=success"
            )
            self.assertEqual(st_dup, 400)
            self.assertEqual(body_dup["status"], "INVALID_REQUEST")

            # Invalid / missing action rejected (400)
            st_bad_act, body_bad_act = _dispatch_api(
                h, "GET", f"/api/brokers/zerodha/callback?request_token=req1&action=logout&state={valid_state}&status=success"
            )
            self.assertEqual(st_bad_act, 400)
            self.assertEqual(body_bad_act["status"], "INVALID_REQUEST")

            # Re-issue state and test expired state (403)
            login_res2 = rt.zerodha_adapter.initiate_login()
            exp_state = parse_qs(unquote(parse_qs(urlparse(login_res2["login_url"]).query)["redirect_params"][0]))["state"][0]
            rt.zerodha_adapter._pending_login_expires_at = 0.0
            st_exp, _ = _dispatch_api(
                h, "GET", f"/api/brokers/zerodha/callback?request_token=req1&action=login&state={exp_state}&status=success"
            )
            self.assertEqual(st_exp, 403)

            # Re-issue state and test missing request_token (400)
            login_res3 = rt.zerodha_adapter.initiate_login()
            state3 = parse_qs(unquote(parse_qs(urlparse(login_res3["login_url"]).query)["redirect_params"][0]))["state"][0]
            st_missing_req, _ = _dispatch_api(
                h, "GET", f"/api/brokers/zerodha/callback?action=login&state={state3}&status=success"
            )
            self.assertEqual(st_missing_req, 400)

            # Re-issue state and test legitimate top-level loopback callback WITHOUT Bearer token (200)
            login_res4 = rt.zerodha_adapter.initiate_login()
            state4 = parse_qs(unquote(parse_qs(urlparse(login_res4["login_url"]).query)["redirect_params"][0]))["state"][0]
            st_ok, body_ok = _dispatch_api(
                h, "GET", f"/api/brokers/zerodha/callback?request_token=req-valid-4&action=login&state={state4}&status=success"
            )
            self.assertEqual(st_ok, 200)
            self.assertTrue(body_ok["authenticated"])

    def test_05_access_log_redaction_on_real_http_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._new_runtime(tmp, with_creds=True)
            rt.zerodha_adapter._http_requester = lambda m, u, hdrs, b: (
                200,
                json.dumps({"status": "success", "data": {"access_token": "tok-log-secret-888"}}).encode("utf-8"),
            )
            captured_logs: List[str] = []

            class _ListHandler(logging.Handler):
                def emit(self, record: logging.LogRecord) -> None:
                    captured_logs.append(self.format(record))

            list_handler = _ListHandler()
            list_handler.addFilter(RedactingLogFilter(extra_secrets_provider=rt._collect_all_secrets))
            rt.logger.addHandler(list_handler)

            server = ThreadingHTTPServer(("127.0.0.1", 0), make_api_handler(rt))
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                login_res = rt.zerodha_adapter.initiate_login()
                state = parse_qs(unquote(parse_qs(urlparse(login_res["login_url"]).query)["redirect_params"][0]))["state"][0]
                req_tok = "req-secret-token-for-logs-777"
                url = f"http://127.0.0.1:{port}/api/brokers/zerodha/callback?request_token={req_tok}&action=login&status=success&state={state}"
                with urllib.request.urlopen(url, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
            finally:
                server.shutdown()
                server.server_close()

            joined_logs = "\n".join(captured_logs)
            self.assertIn("/api/brokers/zerodha/callback", joined_logs)
            self.assertIn("200", joined_logs)
            for secret in (req_tok, state, "tok-log-secret-888", "kite-sec-synthetic-456"):
                self.assertNotIn(secret, joined_logs)
            self.assertIn("request_token=[REDACTED]", joined_logs)
            self.assertIn("state=[REDACTED]", joined_logs)

    def test_06_redirect_url_config_validation_and_broker_revocation_logout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Invalid non-loopback http redirect URL rejected fail-closed
            env_bad = {
                "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                "TRADELENS_PUBLIC_EOD_DISABLE": "1",
                "KITE_API_KEY": "kite-key-1",
                "KITE_API_SECRET": "kite-sec-1",
                "KITE_REDIRECT_URL": "http://evil.example.com/api/brokers/zerodha/callback",
            }
            rt_bad = TradeLensAppRuntime(environ=env_bad)
            res_bad = rt_bad.zerodha_adapter.initiate_login()
            self.assertEqual(res_bad["status"], "INVALID_CONFIG")
            self.assertIsNone(res_bad["login_url"])

            # Wrong path rejected fail-closed
            env_bad2 = dict(env_bad, KITE_REDIRECT_URL="http://127.0.0.1:8000/wrong/path")
            rt_bad2 = TradeLensAppRuntime(environ=env_bad2)
            self.assertEqual(rt_bad2.zerodha_adapter.initiate_login()["status"], "INVALID_CONFIG")

            # Explicit broker-side revocation via DELETE /session/token
            calls: List[Tuple[str, str]] = []

            def fake_http(method: str, url: str, headers: Dict[str, str], body: Optional[bytes]) -> Tuple[int, bytes]:
                calls.append((method, url))
                return 200, json.dumps({"status": "success", "data": True}).encode("utf-8")

            rt = self._new_runtime(tmp, with_creds=True)
            rt.zerodha_adapter._http_requester = fake_http
            rt.zerodha_adapter._access_token = "live-tok-revoke-123"
            h = make_api_handler(rt)

            st_rev, body_rev = _dispatch_raw(
                h, "POST", "/api/brokers/zerodha/logout", body={"revoke_broker_session": True}
            )
            self.assertEqual(st_rev, 200)
            self.assertEqual(body_rev["session_scope"], "BROKER_AND_LOCAL")
            self.assertTrue(body_rev["broker_session_revoked"])
            self.assertIsNone(rt.zerodha_adapter._access_token)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "DELETE")
            self.assertIn("/session/token?", calls[0][1])
            self.assertNotIn("live-tok-revoke-123", json.dumps(body_rev))


if __name__ == "__main__":
    unittest.main()
