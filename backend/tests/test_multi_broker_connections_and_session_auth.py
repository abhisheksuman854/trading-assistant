"""Comprehensive tests for Lesson 11.6.26 (Multi-Broker Connections & Preferences) and Lesson 11.6.27 (Session Auth Rationalization)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.app.runtime.security import (
    HOME_OWNER_ONLY_ENDPOINTS,
    DeviceKeyCrypto,
)
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api
from backend.tests.test_zerodha_auth_workflow import _dispatch_raw

REPO_ROOT = Path(__file__).resolve().parents[2]
INDEX_HTML = REPO_ROOT / "frontend" / "index.html"
BROKER_STATUS_JS = REPO_ROOT / "frontend" / "assets" / "features" / "broker_status.js"


class _DummyProvider:
    def __init__(self, *, configured: bool = True, auth_ok: bool = True) -> None:
        self.api_key = "angel-test-key" if configured else ""
        self.client_code = "ANGEL123" if configured else ""
        self.password = "angel-test-pwd" if configured else ""
        self.totp_secret = "JBSWY3DPEHPK3PXP" if configured else ""
        self.is_authenticated = False
        self.jwt_token = None
        self.feed_token = None
        self.cached_quotes = {}
        self.last_fetch_time = 0.0
        self._auth_ok = auth_ok
        self.connect_calls = 0

    def connect(self) -> bool:
        self.connect_calls += 1
        if not self._auth_ok:
            self.is_authenticated = False
            self.jwt_token = None
            return False
        self.is_authenticated = True
        self.jwt_token = "angel-mem-jwt-token"
        self.feed_token = "angel-mem-feed-token"
        return True

    def fetch_live_quotes(self):
        return {}


class TestMultiBrokerConnectionsAndSessionAuth(unittest.TestCase):
    def _new_runtime(self, tmp: str, *, with_angel: bool = True, with_groww: bool = False, extra_env: dict | None = None) -> TradeLensAppRuntime:
        env = {
            "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
            "TRADELENS_PUBLIC_EOD_DISABLE": "1",
        }
        if with_groww:
            env["GROWW_API_KEY"] = "groww-test-key"
            env["GROWW_API_SECRET"] = "groww-test-secret"
        if extra_env:
            env.update(extra_env)
        prov = _DummyProvider(configured=with_angel, auth_ok=with_angel)
        rt = TradeLensAppRuntime(
            environ=env,
            state_dir=Path(tmp) / "state",
            provider=prov,
            stage_b_progress_path=Path(tmp) / "stage_b_progress.json",
        )
        return rt

    def test_01_no_auto_auth_on_startup_or_status_and_groww_zerodha_honest_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("urllib.request.urlopen", side_effect=AssertionError("External HTTP forbidden")), patch(
                "socket.create_connection", side_effect=AssertionError("External socket forbidden")
            ):
                rt = self._new_runtime(tmp, with_angel=True, with_groww=False)
                h = make_api_handler(rt)
                st, payload = _dispatch_api(h, "GET", "/api/brokers/status")

            self.assertEqual(st, 200)
            self.assertEqual(rt.provider.connect_calls, 0)
            self.assertFalse(payload["order_execution_enabled"])
            self.assertTrue(payload["read_only"])

            by_id = {p["provider_id"]: p for p in payload["providers"]}
            self.assertEqual(by_id["angel_one"]["connection_state"], "AUTH_REQUIRED")
            self.assertFalse(by_id["angel_one"]["authenticated"])
            self.assertFalse(by_id["angel_one"]["data_connected"])
            self.assertIsNone(by_id["angel_one"]["last_authenticated_at"])

            self.assertEqual(by_id["groww"]["connection_state"], "NOT_CONFIGURED")
            self.assertFalse(by_id["groww"]["authenticated"])
            self.assertFalse(by_id["groww"]["data_connected"])

            self.assertEqual(by_id["zerodha"]["connection_state"], "NOT_CONFIGURED")
            self.assertEqual(by_id["zerodha"]["capabilities"]["authentication"], "NOT_CONFIGURED")
            self.assertFalse(by_id["zerodha"]["authenticated"])
            self.assertFalse(by_id["zerodha"]["data_connected"])

            raw_json = json.dumps(payload)
            for secret_marker in ("angel-test-key", "angel-test-pwd", "JBSWY3DPEHPK3PXP", "angel-mem-jwt-token"):
                self.assertNotIn(secret_marker, raw_json)

    def test_02_explicit_angel_one_connect_disconnect_preserves_other_sessions_and_auth_separation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._new_runtime(tmp, with_angel=True, with_groww=True)
            rt.groww_adapter.set_access_token("groww-session-token-xyz")
            h = make_api_handler(rt)

            # Status before connect -> AUTH_REQUIRED
            _, pre = _dispatch_api(h, "GET", "/api/brokers/status")
            pre_map = {p["provider_id"]: p for p in pre["providers"]}
            self.assertEqual(pre_map["angel_one"]["connection_state"], "AUTH_REQUIRED")
            self.assertEqual(pre_map["groww"]["connection_state"], "AUTHENTICATED")

            # Explicit Angel One auth (skipping live network tick fetch)
            with patch.object(rt.ws_feed, "start"):
                st_auth, body_auth = _dispatch_raw(
                    h, "POST", "/api/broker/authenticate", body={"verify_fresh_tick": False}
                )
            self.assertEqual(st_auth, 200)
            self.assertEqual(body_auth["signals"]["broker_auth_status"], "AUTHENTICATED")
            self.assertIsNotNone(body_auth["signals"]["last_broker_auth_timestamp"])

            _, mid = _dispatch_api(h, "GET", "/api/brokers/status")
            mid_map = {p["provider_id"]: p for p in mid["providers"]}
            # Auth is AUTHENTICATED, Data Connection stays disconnected (outside hours / no WS ticks)
            self.assertEqual(mid_map["angel_one"]["connection_state"], "AUTHENTICATED")
            self.assertTrue(mid_map["angel_one"]["authenticated"])
            self.assertFalse(mid_map["angel_one"]["data_connected"])
            self.assertIsNotNone(mid_map["angel_one"]["last_authenticated_at"])
            self.assertNotIn("angel-mem-jwt-token", json.dumps(mid))

            # Explicit Angel One disconnect does NOT clear Groww session
            st_out, body_out = _dispatch_raw(h, "POST", "/api/broker/logout", body={})
            self.assertEqual(st_out, 200)
            self.assertEqual(body_out["signals"]["broker_auth_status"], "EXPLICIT_AUTH_REQUIRED")

            _, post = _dispatch_api(h, "GET", "/api/brokers/status")
            post_map = {p["provider_id"]: p for p in post["providers"]}
            self.assertEqual(post_map["angel_one"]["connection_state"], "AUTH_REQUIRED")
            self.assertFalse(post_map["angel_one"]["authenticated"])
            self.assertEqual(post_map["groww"]["connection_state"], "AUTHENTICATED")
            self.assertTrue(post_map["groww"]["authenticated"])

    def test_03_preferred_provider_selection_validation_persistence_and_independence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._new_runtime(tmp, with_angel=True, with_groww=True)
            h = make_api_handler(rt)

            # Cannot select unauthenticated Angel One even for supported live_quotes
            st_unauth, err_unauth = _dispatch_raw(
                h, "POST", "/api/brokers/preferences", body={"purpose": "live_quotes", "provider_id": "angel_one"}
            )
            self.assertEqual(st_unauth, 400)
            self.assertIn("authenticated", err_unauth["error"].lower())

            # Authenticate Angel One -> still reject portfolio_holdings (UNSUPPORTED)
            with patch.object(rt.ws_feed, "start"):
                _dispatch_raw(h, "POST", "/api/broker/authenticate", body={"verify_fresh_tick": False})

            st_unsup, err_unsup = _dispatch_raw(
                h, "POST", "/api/brokers/preferences", body={"purpose": "portfolio_holdings", "provider_id": "angel_one"}
            )
            self.assertEqual(st_unsup, 400)
            self.assertIn("UNSUPPORTED", err_unsup["error"])

            # Reject invalid purpose or unknown provider
            st_bad_p, _ = _dispatch_raw(
                h, "POST", "/api/brokers/preferences", body={"purpose": "place_orders", "provider_id": "angel_one"}
            )
            self.assertEqual(st_bad_p, 400)

            # Select independent verified capabilities for Angel One
            for purpose in ("live_quotes", "historical_candles", "open_positions"):
                st_ok, body_ok = _dispatch_raw(
                    h, "POST", "/api/brokers/preferences", body={"purpose": purpose, "provider_id": "angel_one"}
                )
                self.assertEqual(st_ok, 200)
                self.assertEqual(body_ok["preferences"][purpose], "angel_one")
            self.assertIsNone(body_ok["preferences"]["portfolio_holdings"])

            # Clear one preference independently
            st_clr, body_clr = _dispatch_raw(
                h, "POST", "/api/brokers/preferences", body={"purpose": "open_positions", "provider_id": None}
            )
            self.assertEqual(st_clr, 200)
            self.assertIsNone(body_clr["preferences"]["open_positions"])
            self.assertEqual(body_clr["preferences"]["live_quotes"], "angel_one")

            # Restart round-trip: file exists and reloads cleanly
            pref_file = Path(tmp) / "state" / "broker_preferences.json"
            self.assertTrue(pref_file.exists())
            rt2 = self._new_runtime(tmp, with_angel=True, with_groww=True)
            _, reloaded = _dispatch_api(make_api_handler(rt2), "GET", "/api/brokers/status")
            self.assertEqual(reloaded["preferences"]["live_quotes"], "angel_one")
            self.assertEqual(reloaded["preferences"]["historical_candles"], "angel_one")
            self.assertIsNone(reloaded["preferences"]["open_positions"])

    def test_04_local_owner_access_works_without_session_auth_and_remote_stays_read_only(self) -> None:
        self.assertIn("/api/broker/logout", HOME_OWNER_ONLY_ENDPOINTS)
        self.assertIn("/api/brokers/preferences", HOME_OWNER_ONLY_ENDPOINTS)

        with tempfile.TemporaryDirectory() as tmp:
            priv_pem, pub_pem = DeviceKeyCrypto.generate_keypair()
            rt = self._new_runtime(
                tmp,
                extra_env={
                    "TRADELENS_REMOTE_ACCESS_ENABLED": "1",
                    "TRADELENS_ALLOWED_VPN_CIDRS": "100.64.0.0/10",
                    "TRADELENS_ALLOWED_PEER_IPS": "100.64.0.25",
                    "TRADELENS_OWNER_SECRET": "owner-secret-abc-123",
                    "TRADELENS_STATE_HMAC_SECRET": "test-hmac-secret-at-least-32-chars-long",
                },
            )
            h = make_api_handler(rt)

            # Local loopback works for /api/brokers/status & /api/setup/state WITHOUT remote device registration
            st_local, _ = _dispatch_api(h, "GET", "/api/brokers/status")
            self.assertEqual(st_local, 200)
            st_setup, setup_body = _dispatch_api(h, "GET", "/api/setup/state")
            self.assertEqual(st_setup, 200)
            self.assertEqual(setup_body["probes"]["remote_auth"]["device_counts"]["total"], 0)

            # Register + approve device and complete challenge-response session
            rt.remote_access.register_device(
                device_id="office-mac-1",
                device_name="Office Mac",
                public_key_pem=pub_pem,
                owner_secret="owner-secret-abc-123",
                approve=True,
                allowed_ips=["100.64.0.25"],
            )
            st_ch, ch_body = _dispatch_raw(
                h, "POST", "/api/remote/challenge", client_ip="100.64.0.25", host="100.64.0.10:8000",
                body={"device_id": "office-mac-1"}
            )
            self.assertEqual(st_ch, 200)

            sig = DeviceKeyCrypto.sign_challenge(priv_pem, ch_body["challenge_string"])
            st_auth, auth_body = _dispatch_raw(
                h, "POST", "/api/remote/auth", client_ip="100.64.0.25", host="100.64.0.10:8000",
                body={"device_id": "office-mac-1", "challenge_id": ch_body["challenge_id"], "signature": sig}
            )
            self.assertEqual(st_auth, 200)
            tok = auth_body["access_token"]

            # Remote session can read /api/setup/state (minimized) but NEVER mutate broker auth, preferences, or orders
            st_rem_setup, rem_setup = _dispatch_raw(
                h, "GET", "/api/setup/state", client_ip="100.64.0.25", host="100.64.0.10:8000",
                headers={"Authorization": f"Bearer {tok}"}
            )
            self.assertEqual(st_rem_setup, 200)
            self.assertTrue(rem_setup["is_remote_view"])
            self.assertNotIn("owner-secret-abc-123", json.dumps(rem_setup))

            for blocked_ep, body in (
                ("/api/broker/authenticate", {}),
                ("/api/broker/logout", {}),
                ("/api/brokers/preferences", {"purpose": "live_quotes", "provider_id": "angel_one"}),
                ("/api/order", {}),
            ):
                st_blk, _ = _dispatch_raw(
                    h, "POST", blocked_ep, client_ip="100.64.0.25", host="100.64.0.10:8000",
                    headers={"Authorization": f"Bearer {tok}"}, body=body
                )
                self.assertEqual(st_blk, 403, f"Expected 403 for remote POST {blocked_ep}, got {st_blk}")

            # Revoke device invalidates remote session immediately
            rt.remote_access.revoke_device("office-mac-1", owner_secret="owner-secret-abc-123")
            st_after_rev, _ = _dispatch_raw(
                h, "GET", "/api/setup/state", client_ip="100.64.0.25", host="100.64.0.10:8000",
                headers={"Authorization": f"Bearer {tok}"}
            )
            self.assertEqual(st_after_rev, 403)

    def test_05_session_auth_rationalized_under_setup_not_header(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        js = BROKER_STATUS_JS.read_text(encoding="utf-8")

        # Removed confusing Session Auth trigger/modal from global header
        self.assertNotIn('id="remoteAuthBtn"', html)
        self.assertNotIn('id="remoteAuthModal"', html)

        # Moved cleanly under Setup & Remote Access with explicit Not Configured state
        setup_match = re.search(r'<section id="panel-setup"[\s\S]*?</section>', html)
        self.assertIsNotNone(setup_match)
        setup_html = setup_match.group(0)
        self.assertIn('id="setupRemoteSessionCard"', setup_html)
        self.assertIn('id="setupRemoteAuthStatusBadge"', setup_html)
        self.assertIn("Remote Access: Not Configured", setup_html)
        self.assertIn('id="remoteChallengeRaw"', setup_html)
        self.assertIn("Path A (Persistent Keychain CLI)", setup_html)
        self.assertIn("Path B (Ephemeral Browser RAM Key)", setup_html)

        # Ensure Broker Connections UI never calls portfolio endpoints directly and never renders credential inputs
        brokers_match = re.search(r'<section id="panel-brokers"[\s\S]*?</section>', html)
        self.assertIsNotNone(brokers_match)
        brokers_html = brokers_match.group(0)
        input_tags = re.findall(r"<input\b[^>]*>", brokers_html, flags=re.I)
        self.assertTrue(
            all('id="brokersSubSymbolInput"' in tag for tag in input_tags),
            f"Unexpected <input> in #panel-brokers: {input_tags}",
        )
        self.assertNotIn('type="password"', brokers_html.lower())
        self.assertIn('id="brokersPreferencesPanel"', brokers_html)
        self.assertNotIn("/api/brokers/groww/holdings", js)
        self.assertNotIn("/api/brokers/groww/positions", js)
        self.assertNotIn("/api/brokers/zerodha/holdings", js)
        self.assertNotIn("/api/brokers/zerodha/positions", js)
        self.assertNotIn("ANGEL_PASSWORD", html)
        self.assertNotIn("GROWW_API_SECRET", html)

    def test_06_broker_status_js_behavioral_contracts_via_node(self) -> None:
        node_script = """
import assert from 'node:assert/strict';

const authCalls = [];
const listeners = {};
const byId = {};
function mkEl(id) {
  const cls = new Set();
  const el = {
    id, textContent: '', value: '', disabled: false,
    className: '', classList: {
      add: (...c) => c.forEach(x => cls.add(x)),
      remove: (...c) => c.forEach(x => cls.delete(x)),
      contains: (c) => cls.has(c),
    },
    _innerHTML: '',
    set innerHTML(v) { this._innerHTML = String(v); },
    get innerHTML() { return this._innerHTML; },
    addEventListener: (ev, fn) => { (listeners[id + ':' + ev] = listeners[id + ':' + ev] || []).push(fn); },
    querySelectorAll: () => [],
    setAttribute: () => {},
    getAttribute: () => null,
  };
  return el;
}
['brokersRefreshBtn', 'brokersStatusBanner', 'brokersLastRefreshed', 'brokersOrderExecBadge', 'brokersCardsGrid', 'brokersPreferencesGrid', 'brokersPreferencesFeedback'].forEach(id => {
  byId[id] = mkEl(id);
});

globalThis.document = { getElementById: (id) => byId[id] || null };
globalThis.window = { location: { protocol: 'http:', hostname: '127.0.0.1', port: '8000' } };
globalThis.Headers = class Headers {};
globalThis.fetch = async (url, opts) => {
  authCalls.push({ url, method: (opts && opts.method) || 'GET' });
  return {
    ok: true,
    status: 200,
    json: async () => ({
      order_execution_enabled: false,
      read_only: true,
      evaluated_at_utc: '2026-12-26T03:45:00+00:00',
      preferences: { live_quotes: null, historical_candles: null, portfolio_holdings: null, open_positions: null },
      providers: [
        {
          provider_id: 'angel_one',
          display_name: 'Angel One SmartAPI',
          connection_state: 'AUTH_REQUIRED',
          authenticated: false,
          data_connected: false,
          capabilities: { authentication: 'SUPPORTED', live_quotes: 'SUPPORTED', historical_candles: 'SUPPORTED', portfolio_holdings: 'UNSUPPORTED', open_positions: 'SUPPORTED' },
          last_authenticated_at: null,
          last_known_data_timestamp: null,
          diagnostics: { ws_running: false, valid_tick_count: 0, subscribed_instrument_count: 0, freshness_status: 'UNAVAILABLE' },
          reason: 'Explicit owner authentication required.'
        },
        {
          provider_id: 'groww',
          display_name: 'Groww',
          connection_state: 'NOT_CONFIGURED',
          authenticated: false,
          data_connected: false,
          capabilities: { authentication: 'SUPPORTED', live_quotes: 'NOT_CONFIGURED', historical_candles: 'NOT_VERIFIED', portfolio_holdings: 'NOT_VERIFIED', open_positions: 'NOT_VERIFIED' },
          last_authenticated_at: null,
          last_known_data_timestamp: null,
          diagnostics: { ready_for_authentication: false, auth_expired: false, freshness_status: 'UNAVAILABLE' },
          reason: 'Groww not configured.'
        },
        {
          provider_id: 'zerodha',
          display_name: 'Zerodha Kite',
          connection_state: 'NOT_CONFIGURED',
          authenticated: false,
          data_connected: false,
          capabilities: { authentication: 'NOT_CONFIGURED', live_quotes: 'NOT_CONFIGURED', historical_candles: 'NOT_CONFIGURED', portfolio_holdings: 'SUPPORTED', open_positions: 'SUPPORTED' },
          last_authenticated_at: null,
          last_known_data_timestamp: null,
          diagnostics: { freshness_status: 'UNAVAILABLE' },
          reason: 'Zerodha not configured.'
        }
      ]
    })
  };
};

// Rewrite static /assets/core/api.js import dynamically by loading broker_status via data/file or testing deriveProviderActionState directly after loading api.js
"""
        # Use Node with a tiny loader hook or inline temp module resolving /assets/core/api.js
        with tempfile.TemporaryDirectory() as tmp:
            loader_path = Path(tmp) / "run_check.mjs"
            api_js = (REPO_ROOT / "frontend" / "assets" / "core" / "api.js").read_text(encoding="utf-8")
            bs_js = BROKER_STATUS_JS.read_text(encoding="utf-8").replace(
                "import { apiFetch } from '/assets/core/api.js';",
                api_js,
            )
            harness_path = Path(tmp) / "broker_status_bundled.mjs"
            harness_path.write_text(bs_js, encoding="utf-8")
            loader_path.write_text(
                node_script
                + f"""
const mod = await import({json.dumps(harness_path.as_uri())});
const ctrl = mod.createBrokerStatusController();
await ctrl.loadBrokersStatus();

// Only read-only GET status + symbol-coverage must have been called on load (ZERO auth calls!)
assert.deepEqual(authCalls.map(c => c.method + ' ' + c.url.replace('http://127.0.0.1:8000', '')), ['GET /api/brokers/status', 'GET /api/brokers/symbol-coverage']);

// Verify action availability per provider
const angelPre = mod.deriveProviderActionState({{ provider_id: 'angel_one', connection_state: 'AUTH_REQUIRED', authenticated: false, capabilities: {{ authentication: 'SUPPORTED' }} }});
assert.equal(angelPre.canConnect, true);
assert.equal(angelPre.canDisconnect, false);

const angelAuth = mod.deriveProviderActionState({{ provider_id: 'angel_one', connection_state: 'AUTHENTICATED', authenticated: true, capabilities: {{ authentication: 'SUPPORTED' }} }});
assert.equal(angelAuth.canConnect, false);
assert.equal(angelAuth.canDisconnect, true);

const growwUnconf = mod.deriveProviderActionState({{ provider_id: 'groww', connection_state: 'NOT_CONFIGURED', authenticated: false, capabilities: {{ authentication: 'SUPPORTED' }}, diagnostics: {{ ready_for_authentication: false }} }});
assert.equal(growwUnconf.canConnect, false);

const growwReady = mod.deriveProviderActionState({{ provider_id: 'groww', connection_state: 'AUTH_REQUIRED', authenticated: false, capabilities: {{ authentication: 'SUPPORTED' }}, diagnostics: {{ ready_for_authentication: true }} }});
assert.equal(growwReady.canConnect, true);

const zerodhaUnconf = mod.deriveProviderActionState({{ provider_id: 'zerodha', connection_state: 'NOT_CONFIGURED', authenticated: false, capabilities: {{ authentication: 'NOT_CONFIGURED' }} }});
assert.equal(zerodhaUnconf.canConnect, false);

assert(byId['brokersCardsGrid'].innerHTML.includes('Authenticate Angel One'));
assert(byId['brokersCardsGrid'].innerHTML.includes('Last Successful Auth'));
assert(byId['brokersPreferencesGrid'].innerHTML.includes('prefSelect-live_quotes'));
assert(byId['brokersPreferencesGrid'].innerHTML.includes('prefSelect-portfolio_holdings'));
console.log('NODE_BROKER_UI_BEHAVIOR_OK');
""",
                encoding="utf-8",
            )
            proc = subprocess.run(["node", str(loader_path)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"Node check failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
            self.assertIn("NODE_BROKER_UI_BEHAVIOR_OK", proc.stdout)

    def test_07_cors_preflight_401_origin_echo_and_api_js_no_static_port_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._new_runtime(
                tmp,
                extra_env={"TRADELENS_OWNER_SECRET": "owner-secret-abc-123"},
            )
            h = make_api_handler(rt)

            # 1. Legitimate loopback frontend origin receives exact ACAO on OPTIONS preflight
            raw_opt = (
                "OPTIONS /api/broker/authenticate HTTP/1.1\r\n"
                "Host: 127.0.0.1:8000\r\n"
                "Origin: http://127.0.0.1:8080\r\n"
                "Access-Control-Request-Method: POST\r\n"
                "Access-Control-Request-Headers: content-type, x-tradelens-owner-secret\r\n\r\n"
            )
            import io
            def _dispatch_with_headers(raw_req: str):
                rf = io.BytesIO(raw_req.encode("utf-8"))
                wf = io.BytesIO()
                class _S:
                    def makefile(self, m, *a, **k): return rf if "r" in m else wf
                    def sendall(self, d): wf.write(d)
                    def setsockopt(self, *a, **k): pass
                    def close(self): pass
                h(_S(), ("127.0.0.1", 50000), None)
                head, _, body = wf.getvalue().partition(b"\r\n\r\n")
                lines = head.decode("utf-8", errors="replace").split("\r\n")
                code = int(lines[0].split(" ", 2)[1])
                hdrs = {k.strip().lower(): v.strip() for ln in lines[1:] if ":" in ln for k, v in [ln.split(":", 1)]}
                return code, hdrs, json.loads(body.decode("utf-8")) if body else {}

            st_opt, hdrs_opt, _ = _dispatch_with_headers(raw_opt)
            self.assertEqual(st_opt, 200)
            self.assertEqual(hdrs_opt.get("access-control-allow-origin"), "http://127.0.0.1:8080")
            self.assertNotEqual(hdrs_opt.get("access-control-allow-origin"), "*")

            # 2. 401 OWNER_AUTH_REQUIRED from legitimate origin still carries ACAO so browser shows real JSON error
            raw_401 = (
                "POST /api/broker/authenticate HTTP/1.1\r\n"
                "Host: 127.0.0.1:8000\r\n"
                "Origin: http://127.0.0.1:8080\r\n"
                "Content-Type: application/json\r\n"
                "Content-Length: 2\r\n\r\n{}"
            )
            st_401, hdrs_401, body_401 = _dispatch_with_headers(raw_401)
            self.assertEqual(st_401, 401)
            self.assertEqual(body_401.get("reason_code"), "OWNER_AUTH_REQUIRED")
            self.assertEqual(hdrs_401.get("access-control-allow-origin"), "http://127.0.0.1:8080")

            # 3. Unapproved origin is rejected 403 WITHOUT Access-Control-Allow-Origin
            raw_bad = (
                "POST /api/broker/authenticate HTTP/1.1\r\n"
                "Host: 127.0.0.1:8000\r\n"
                "Origin: http://evil.attacker.example\r\n"
                "Content-Type: application/json\r\n"
                "Content-Length: 2\r\n\r\n{}"
            )
            st_bad, hdrs_bad, _ = _dispatch_with_headers(raw_bad)
            self.assertEqual(st_bad, 403)
            self.assertNotIn("access-control-allow-origin", hdrs_bad)

            # 4. api.js never falls back to static port :8080/:8081
            api_js = (REPO_ROOT / "frontend" / "assets" / "core" / "api.js").read_text(encoding="utf-8")
            with tempfile.TemporaryDirectory() as ntmp:
                check_mjs = Path(ntmp) / "api_check.mjs"
                api_mjs = Path(ntmp) / "api.mjs"
                api_mjs.write_text(api_js, encoding="utf-8")
                check_mjs.write_text(
                    f"""
import assert from 'node:assert/strict';
globalThis.window = {{ location: {{ protocol: 'http:', hostname: '127.0.0.1', port: '8080' }} }};
const mod = await import({json.dumps(api_mjs.as_uri())});
assert.deepEqual(mod.resolveApiCandidates('/api/broker/authenticate'), ['http://127.0.0.1:8000/api/broker/authenticate']);
globalThis.window = {{ location: {{ protocol: 'http:', hostname: '127.0.0.1', port: '8081' }} }};
assert.deepEqual(mod.resolveApiCandidates('/api/brokers/preferences'), ['http://127.0.0.1:8000/api/brokers/preferences']);
console.log('API_JS_NO_FALLBACK_OK');
""",
                    encoding="utf-8",
                )
                proc = subprocess.run(["node", str(check_mjs)], capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("API_JS_NO_FALLBACK_OK", proc.stdout)


    def test_08_owner_auth_workflow_header_attachment_and_401_recovery(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        # UI invariants: shared bar outside #panel-brokers, read-only card inside #panel-brokers, zero inputs inside #panel-brokers
        self.assertIn('id="authGateDialog"', html)
        self.assertIn('id="authGateStep1"', html)
        self.assertIn('id="authGateStep2"', html)
        self.assertIn('id="authGateBrokersList"', html)
        self.assertIn('id="globalOwnerAuthBar"', html)
        self.assertIn('id="globalOwnerSecretInput"', html)
        self.assertIn('id="brokersOwnerAuthCard"', html)
        self.assertIn('id="brokersUnlockOwnerBtn"', html)
        self.assertIn('id="brokersLockOwnerBtn"', html)
        self.assertIn("Guest Mode", html)
        self.assertIn("Open Access Gate", html)
        self.assertNotIn("localStorage.setItem('tradelens_owner", html)
        self.assertNotIn("sessionStorage.setItem('tradelens_owner", html)
        self.assertNotIn("localStorage.setItem('adminOwner", html)

        brokers_match = re.search(r'<section id="panel-brokers"[\s\S]*?</section>', html)
        self.assertIsNotNone(brokers_match)
        brokers_html_2 = brokers_match.group(0)
        input_tags_2 = re.findall(r"<input\b[^>]*>", brokers_html_2, flags=re.I)
        self.assertTrue(
            all('id="brokersSubSymbolInput"' in tag for tag in input_tags_2),
            f"Unexpected <input> in #panel-brokers: {input_tags_2}",
        )
        self.assertNotIn('type="password"', brokers_html_2.lower())

        # 1. Verify inline script blocks parse cleanly in Node
        scripts = re.findall(r"<script[^>]*>([\s\S]*?)</script>", html)
        self.assertGreaterEqual(len(scripts), 1)
        with tempfile.TemporaryDirectory() as ntmp:
            for idx, src in enumerate(scripts):
                if not src.strip():
                    continue
                is_module = "export " in src or "import " in src
                p = Path(ntmp) / f"inline_{idx}.{'mjs' if is_module else 'js'}"
                p.write_text(src, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True, check=False)
                self.assertEqual(chk.returncode, 0, f"Inline script {idx} syntax error:\n{chk.stderr}")

        # 2. Verify api.js + broker_status.js owner-auth header contract & 401 recovery in Node
        with tempfile.TemporaryDirectory() as ntmp:
            api_js = (REPO_ROOT / "frontend" / "assets" / "core" / "api.js").read_text(encoding="utf-8")
            bs_js = BROKER_STATUS_JS.read_text(encoding="utf-8").replace(
                "import { apiFetch } from '/assets/core/api.js';",
                api_js,
            )
            bundle = Path(ntmp) / "bundle.mjs"
            bundle.write_text(bs_js, encoding="utf-8")
            check_mjs = Path(ntmp) / "owner_auth_check.mjs"
            check_mjs.write_text(
                f"""
import assert from 'node:assert/strict';

const calls = [];
const byId = {{}};
function mkEl(id) {{
  const cls = new Set();
  const listeners = {{}};
  return {{
    id, textContent: '', value: '', disabled: false, className: '',
    classList: {{
      add: (...c) => c.forEach(x => cls.add(x)),
      remove: (...c) => c.forEach(x => cls.delete(x)),
      toggle: (c, force) => force === undefined ? (cls.has(c) ? cls.delete(c) : cls.add(c)) : (force ? cls.add(c) : cls.delete(c)),
      contains: (c) => cls.has(c),
    }},
    _innerHTML: '',
    set innerHTML(v) {{ this._innerHTML = String(v); }},
    get innerHTML() {{ return this._innerHTML; }},
    addEventListener: (ev, fn) => {{ (listeners[ev] = listeners[ev] || []).push(fn); }},
    querySelectorAll: () => [],
    setAttribute: () => {{}},
    getAttribute: () => null,
  }};
}}
['brokersRefreshBtn', 'brokersStatusBanner', 'brokersLastRefreshed', 'brokersOrderExecBadge', 'brokersCardsGrid', 'brokersPreferencesGrid', 'brokersPreferencesFeedback', 'brokersOwnerAuthBadge', 'brokersOwnerAuthDetail', 'brokersUnlockOwnerBtn', 'brokersLockOwnerBtn'].forEach(id => {{ byId[id] = mkEl(id); }});

globalThis.document = {{ getElementById: (id) => byId[id] || null }};
globalThis.window = {{ location: {{ protocol: 'http:', hostname: '127.0.0.1', port: '8080' }} }};
globalThis.Headers = class Headers {{
  constructor(init) {{ this._m = new Map(); if (init) Object.entries(init).forEach(([k, v]) => this._m.set(k.toLowerCase(), v)); }}
  set(k, v) {{ this._m.set(String(k).toLowerCase(), String(v)); }}
  get(k) {{ return this._m.get(String(k).toLowerCase()) || null; }}
}};

let nextStatus = 200;
globalThis.fetch = async (url, opts) => {{
  calls.push({{ url, method: opts.method || 'GET', hasOwnerAuthFlag: 'ownerAuth' in opts, ownerSecret: opts.headers.get('X-TradeLens-Owner-Secret') }});
  if (url.endsWith('/api/brokers/status')) {{
    return {{ ok: true, status: 200, json: async () => ({{ order_execution_enabled: false, read_only: true, preferences: {{}}, providers: [] }}) }};
  }}
  if (nextStatus === 401) {{
    return {{ ok: false, status: 401, json: async () => ({{ error: 'Valid Home Mac owner authentication required.', reason_code: 'OWNER_AUTH_REQUIRED' }}) }};
  }}
  return {{ ok: true, status: 200, json: async () => ({{ order_execution_enabled: false, read_only: true, preferences: {{}}, providers: [] }}) }};
}};

const mod = await import({json.dumps(bundle.as_uri())});
let secret = 'secret-xyz';
let ownerAuthRequiredCount = 0;
mod.setOwnerSecretProvider(() => secret);

// 1. Default apiFetch omits X-TradeLens-Owner-Secret and strips internal flag
await mod.apiFetch('/api/brokers/status');
assert.equal(calls[0].ownerSecret, null);
assert.equal(calls[0].hasOwnerAuthFlag, false);

// 2. ownerAuth: true attaches X-TradeLens-Owner-Secret and strips internal flag
await mod.apiFetch('/api/broker/authenticate', {{ method: 'POST', ownerAuth: true, body: '{{}}' }});
assert.equal(calls[1].ownerSecret, 'secret-xyz');
assert.equal(calls[1].hasOwnerAuthFlag, false);

// 3. Clearing secret stops header attachment immediately
secret = '';
await mod.apiFetch('/api/broker/authenticate', {{ method: 'POST', ownerAuth: true, body: '{{}}' }});
assert.equal(calls[2].ownerSecret, null);

// 4. Owner auth summary reflects required / authorized / invalid / expired / remote_readonly / unavailable states
const ctrl = mod.createBrokerStatusController({{
  getOwnerAuthState: () => ({{ status: 'required' }}),
  onOwnerAuthRequired: () => {{ ownerAuthRequiredCount += 1; }},
}});
ctrl.renderOwnerAuthSummary({{ status: 'required' }});
assert.equal(byId['brokersOwnerAuthBadge'].textContent, 'Owner Auth: Required');
ctrl.renderOwnerAuthSummary({{ status: 'authorized' }});
assert.equal(byId['brokersOwnerAuthBadge'].textContent, 'Owner Auth: Authorized');
ctrl.renderOwnerAuthSummary({{ status: 'invalid' }});
assert.equal(byId['brokersOwnerAuthBadge'].textContent, 'Owner Auth: Invalid');
ctrl.renderOwnerAuthSummary({{ status: 'expired' }});
assert.equal(byId['brokersOwnerAuthBadge'].textContent, 'Owner Auth: Expired');
ctrl.renderOwnerAuthSummary({{ status: 'remote_readonly' }});
assert.equal(byId['brokersOwnerAuthBadge'].textContent, 'Remote Read-Only (No Owner Auth)');
ctrl.renderOwnerAuthSummary({{ status: 'unavailable' }});
assert.equal(byId['brokersOwnerAuthBadge'].textContent, 'Owner Auth: Unavailable');
console.log('OWNER_AUTH_JS_OK');
""",
                encoding="utf-8",
            )
            proc = subprocess.run(["node", str(check_mjs)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"Owner auth Node check failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
            self.assertIn("OWNER_AUTH_JS_OK", proc.stdout)

        # 3. Backend HTTP contract: missing/wrong secret -> 401 OWNER_AUTH_REQUIRED with ACAO; valid secret -> 200 (mocked provider)
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._new_runtime(
                tmp,
                with_angel=True,
                extra_env={"TRADELENS_OWNER_SECRET": "owner-secret-abc-123"},
            )
            h = make_api_handler(rt)

            import io
            def _post_auth(owner_secret: str | None = None):
                hdr_extra = f"X-TradeLens-Owner-Secret: {owner_secret}\r\n" if owner_secret is not None else ""
                payload_s = json.dumps({"verify_fresh_tick": False})
                raw = (
                    "POST /api/broker/authenticate HTTP/1.1\r\n"
                    "Host: 127.0.0.1:8000\r\n"
                    "Origin: http://127.0.0.1:8080\r\n"
                    "Content-Type: application/json\r\n"
                    f"{hdr_extra}"
                    f"Content-Length: {len(payload_s)}\r\n\r\n{payload_s}"
                )
                rf = io.BytesIO(raw.encode("utf-8"))
                wf = io.BytesIO()
                class _S:
                    def makefile(self, m, *a, **k): return rf if "r" in m else wf
                    def sendall(self, d): wf.write(d)
                    def setsockopt(self, *a, **k): pass
                    def close(self): pass
                h(_S(), ("127.0.0.1", 50001), None)
                head, _, body = wf.getvalue().partition(b"\r\n\r\n")
                lines = head.decode("utf-8", errors="replace").split("\r\n")
                code = int(lines[0].split(" ", 2)[1])
                hdrs = {k.strip().lower(): v.strip() for ln in lines[1:] if ":" in ln for k, v in [ln.split(":", 1)]}
                return code, hdrs, json.loads(body.decode("utf-8")) if body else {}

            st_miss, h_miss, b_miss = _post_auth(None)
            self.assertEqual(st_miss, 401)
            self.assertEqual(b_miss.get("reason_code"), "OWNER_AUTH_REQUIRED")
            self.assertEqual(h_miss.get("access-control-allow-origin"), "http://127.0.0.1:8080")
            self.assertEqual(rt.provider.connect_calls, 0)

            st_bad, h_bad, b_bad = _post_auth("wrong-secret")
            self.assertEqual(st_bad, 401)
            self.assertEqual(b_bad.get("reason_code"), "OWNER_AUTH_REQUIRED")
            self.assertEqual(h_bad.get("access-control-allow-origin"), "http://127.0.0.1:8080")
            self.assertEqual(rt.provider.connect_calls, 0)

            with patch.object(rt.ws_feed, "start"):
                st_ok, h_ok, b_ok = _post_auth("owner-secret-abc-123")
            self.assertEqual(st_ok, 200)
            self.assertEqual(b_ok["signals"]["broker_auth_status"], "AUTHENTICATED")
            self.assertEqual(h_ok.get("access-control-allow-origin"), "http://127.0.0.1:8080")
            self.assertFalse(b_ok["order_execution_enabled"])
            self.assertEqual(rt.provider.connect_calls, 1)

    def test_10_office_owner_isolation_and_invalid_vs_expired_ui_mapping(self):
        import stat
        from backend.app.runtime.security import OWNER_SECRET_RECOVERY_PHRASE, RemoteAccessManager

        # 1. Independent Office Owner recovery isolates from Home secret and preserves 0600 mode
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            mgr = RemoteAccessManager(state_path=state_dir / "remote_auth.json")
            mgr.configure_owner_secret("home-mac-secret-do-not-reuse-123")
            self.assertTrue(mgr.verify_owner_secret("home-mac-secret-do-not-reuse-123"))

            res = mgr.recover_owner_secret(
                "office-mac-independent-secret-456",
                confirm_phrase=OWNER_SECRET_RECOVERY_PHRASE,
            )
            self.assertTrue(res.get("old_owner_secret_invalidated"))
            self.assertFalse(res.get("stored_plaintext_in_env"))
            self.assertFalse(res.get("order_execution_enabled"))
            self.assertFalse(mgr.verify_owner_secret("home-mac-secret-do-not-reuse-123"))
            self.assertTrue(mgr.verify_owner_secret("office-mac-independent-secret-456"))
            mode = stat.S_IMODE((state_dir / "remote_auth.json").stat().st_mode)
            self.assertEqual(mode, 0o600)

        # 2. Frontend index.html maps 401 with rejected secret to 'invalid', not 'expired'
        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn("setOwnerAuthState('invalid', 'Invalid Owner Secret.');", html)
        self.assertNotIn("setOwnerAuthState('expired', 'Invalid or expired Owner Secret.');", html)
        self.assertIn("setOwnerAuthState('unavailable',", html)
        self.assertIn("Owner Auth: Invalid", html)
        self.assertIn("Owner Auth: Unavailable", html)


if __name__ == "__main__":
    unittest.main()
