"""Regression tests for backend health-probe non-blocking behavior and stock-universe caching."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from backend.app.data.angel_one import AngelOneSmartAPIProvider, TOKEN_MAP
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.app.runtime.health_and_safety import (
    BrokerAuthState,
    EngineState,
    RuntimeHealthCoordinator,
    SubscriptionState,
    TransportState,
)
from backend.app.runtime.power_policy import PowerAndSleepMonitor
from backend.app.runtime.security import RemoteAccessManager
from backend.app.runtime.supervisor import (
    RestartPolicy,
    SupervisedServiceSpec,
    TradeLensSupervisor,
    default_http_health_probe,
)


class _DummyProc:
    _seq = 60000

    def __init__(self) -> None:
        _DummyProc._seq += 1
        self.pid = _DummyProc._seq
        self._exit_code = None

    def poll(self):
        return self._exit_code

    def terminate(self) -> None:
        if self._exit_code is None:
            self._exit_code = 0

    def wait(self, timeout=None):
        return self._exit_code

    def kill(self) -> None:
        if self._exit_code is None:
            self._exit_code = -9


class _InMemoryHTTPRequest:
    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass


class _DummyHTTPServer:
    server_name = "127.0.0.1"
    server_port = 8000


def _dispatch_handler(
    handler_cls,
    method: str,
    path: str,
    client_ip: str = "127.0.0.1",
    body: dict | None = None,
    headers: dict | None = None,
):
    req_headers = {"Host": "127.0.0.1:8000"}
    if headers:
        req_headers.update(headers)
    raw_body = b""
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
        req_headers["Content-Length"] = str(len(raw_body))

    lines = [f"{method} {path} HTTP/1.1"]
    for k, v in req_headers.items():
        lines.append(f"{k}: {v}")
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + raw_body
    sock = _InMemoryHTTPRequest(raw_req)
    handler_cls(sock, (client_ip, 54321), _DummyHTTPServer())
    raw_resp = sock._wfile.getvalue()
    head_bytes, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
    status_line = head_bytes.decode("utf-8", errors="replace").splitlines()[0]
    status_code = int(status_line.split()[1])
    text_body = body_bytes.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(text_body)
    except Exception:
        parsed = text_body
    return status_code, parsed


class _FakeHTTPResponse:
    def __init__(self, status: int, body_bytes: bytes) -> None:
        self.status = status
        self._body = body_bytes

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


class _BlockingStubProvider:
    def __init__(self, release_event: threading.Event | None = None, delay_sec: float = 0.0) -> None:
        self.is_authenticated = False
        self.jwt_token = None
        self.cached_quotes = {}
        self.last_fetch_time = 0.0
        self.release_event = release_event
        self.delay_sec = delay_sec
        self.get_all_stocks_calls = 0
        self.entered_fetch = threading.Event()
        self._call_lock = threading.Lock()

    def connect(self) -> bool:
        self.is_authenticated = True
        self.jwt_token = "eyJhbGciOiJIUzUxMiJ9.stub.sig"
        return True

    def fetch_live_quotes(self, _allow_reconnect: bool = True):
        self.last_fetch_time = time.time()
        self.cached_quotes = {
            "NIFTY 50": {"ltp": 24850.0, "close": 24750.0, "percentChange": 0.40},
            "RELIANCE": {
                "ltp": 2910.0,
                "open": 2900.0,
                "high": 2925.0,
                "low": 2895.0,
                "tradeVolume": 1200000,
                "percentChange": 0.65,
            },
        }
        return dict(self.cached_quotes)

    def get_indices(self, _allow_reconnect: bool = True):
        return [{"symbol": "NIFTY 50", "value": 24850.0, "change_pts": 100.0, "change_pct": 0.40, "data_status": "LIVE"}]

    def get_live_positions(self, _allow_reconnect: bool = True):
        return {"positions": [], "total_pnl": 0.0, "realised_pnl": 0.0, "unrealised_pnl": 0.0, "has_live_positions": False}

    def get_all_stocks(self, _allow_reconnect: bool = True):
        with self._call_lock:
            self.get_all_stocks_calls += 1
        self.entered_fetch.set()
        if self.release_event is not None:
            self.release_event.wait(timeout=10.0)
        if self.delay_sec > 0:
            time.sleep(self.delay_sec)
        candles = [
            {
                "timestamp": f"2026-12-15T09:{15 + (i % 40):02d}:00+05:30",
                "open": 2890.0 + i,
                "high": 2915.0 + i,
                "low": 2885.0 + i,
                "close": 2900.0 + i,
                "volume": 50000 + i * 100,
                "candle_status": "HISTORICAL",
            }
            for i in range(60)
        ]
        return [
            {
                "symbol": "RELIANCE",
                "name": "Reliance Industries",
                "category": "Energy / Nifty 50",
                "lot_size": 250,
                "cmp": 2910.0,
                "live_change_pct": 0.65,
                "volume": 1200000,
                "data_status": "LIVE",
                "days_to_earnings": 30,
                "days_to_expiry": 15,
                "candles": candles,
                "fundamentals": {
                    "is_banking": False,
                    "pe": 24.0,
                    "pb": 2.9,
                    "industry_pe": 25.0,
                    "roe": 16.0,
                    "roce": 18.0,
                    "debt_to_equity": 0.4,
                    "interest_coverage": 10.0,
                    "current_ratio": 1.4,
                    "quick_ratio": 1.1,
                },
            }
        ]


def _make_runtime(tmp_dir: Path, provider, probe_secret: str = "probe_secret_123456") -> TradeLensAppRuntime:
    state_dir = tmp_dir / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    hist_dir = tmp_dir / "historical"
    hist_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = tmp_dir / "ledger.json"
    ledger_path.write_text(json.dumps({"initial_capital": 50000.0, "trades": []}), encoding="utf-8")

    trading_clock = lambda: datetime(2026, 12, 15, 5, 0, 0, tzinfo=timezone.utc)  # 10:30 IST
    health = RuntimeHealthCoordinator(freshness_ttl_seconds=30.0, clock=trading_clock)
    health.mark_vpn_status(False, "Tailscale disabled in unit test.")
    power = PowerAndSleepMonitor(
        state_dir / "heartbeat.json",
        wall_clock=trading_clock,
        cmd_runner=lambda _c: (0, "AC Power\nNow drawing from 'AC Power'\n100%", ""),
    )
    mgr = RemoteAccessManager(
        state_path=state_dir / "remote_auth.json",
        owner_secret="OwnerPass!2026",
        remote_mode_enabled=False,
    )
    env = {
        "ANGEL_API_KEY": "test_key_1234",
        "ANGEL_CLIENT_CODE": "TEST1234",
        "ANGEL_PASSWORD": "test_password",
        "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP",
        "TRADELENS_SUPERVISOR_PROBE_SECRET": probe_secret,
    }
    return TradeLensAppRuntime(
        state_dir=state_dir,
        provider=provider,
        remote_access=mgr,
        health_coordinator=health,
        power_monitor=power,
        ledger_path=ledger_path,
        historical_dir=hist_dir,
        allow_sample_fallback=False,
        freshness_ttl_seconds=30.0,
        environ=env,
    )


def _simulate_ws_live(rt: TradeLensAppRuntime) -> None:
    now = rt.health._now()
    rt.health.mark_ws_transport(TransportState.SOCKET_CONNECTED, "Mock WS connected.")
    rt.health.mark_ws_subscription(SubscriptionState.SUBSCRIBED, count=12, detail="Mock WS subscribed.")
    rt.health.record_market_data_tick(
        tick_timestamp=now,
        now_utc=now,
        exchange_timestamp=now,
        source="WEBSOCKET_V2",
    )


class TestHealthProbeStarvationRegression(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_health_responds_under_2s_while_universe_fetch_blocked(self) -> None:
        release = threading.Event()
        provider = _BlockingStubProvider(release_event=release)
        probe_secret = "probe_secret_regression_01"
        rt = _make_runtime(self.tmp_path, provider, probe_secret=probe_secret)
        handler_cls = make_api_handler(rt)

        # Unauthenticated /api/health must report UNAVAILABLE / EXPLICIT_AUTH_REQUIRED (never false readiness).
        st_boot, boot_health = _dispatch_handler(handler_cls, "GET", "/api/health")
        self.assertEqual(st_boot, 200)
        self.assertEqual(boot_health["engine_status"], EngineState.UNAVAILABLE)
        self.assertEqual(boot_health["signals"]["broker_auth_status"], BrokerAuthState.EXPLICIT_AUTH_REQUIRED)

        rt.authenticate_broker(verify_fresh_tick=True)
        _simulate_ws_live(rt)

        scan_result = {}

        def _run_scan() -> None:
            st, body = _dispatch_handler(handler_cls, "GET", "/api/scan")
            scan_result["status"] = st
            scan_result["body"] = body

        def _in_memory_urlopen(req, timeout=2.0, context=None):
            hdrs = {k: v for k, v in req.header_items()}
            st, body = _dispatch_handler(handler_cls, req.get_method(), "/api/health", headers=hdrs)
            return _FakeHTTPResponse(st, json.dumps(body).encode("utf-8"))

        try:
            scan_thread = threading.Thread(target=_run_scan, daemon=True)
            scan_thread.start()
            self.assertTrue(provider.entered_fetch.wait(timeout=2.0), "Scan never reached get_all_stocks()")

            # Probe /api/health via default_http_health_probe with 2.0s budget while /api/scan is blocked.
            with patch("backend.app.runtime.supervisor.urllib.request.urlopen", side_effect=_in_memory_urlopen):
                for _ in range(3):
                    t0 = time.monotonic()
                    ok, detail = default_http_health_probe(
                        "http://127.0.0.1:8000/api/health",
                        timeout=2.0,
                        probe_secret=probe_secret,
                    )
                    elapsed = time.monotonic() - t0
                    self.assertTrue(ok, f"Health probe failed while scan was blocked: {detail}")
                    self.assertLess(elapsed, 2.0, f"Health probe exceeded 2.0s budget ({elapsed:.3f}s)")

            st_mid, live_health = _dispatch_handler(handler_cls, "GET", "/api/health")
            self.assertEqual(st_mid, 200)
            self.assertEqual(live_health["signals"]["broker_auth_status"], BrokerAuthState.AUTHENTICATED)

            release.set()
            scan_thread.join(timeout=5.0)
            self.assertEqual(scan_result.get("status"), 200)
            self.assertEqual(scan_result["body"]["data_status"], "LIVE")
        finally:
            release.set()

    def test_02_slow_or_failed_candle_request_does_not_starve_supervisor_probes(self) -> None:
        provider = AngelOneSmartAPIProvider(
            api_key="test_key_1234",
            client_code="TEST1234",
            password="test_password",
            totp_secret="JBSWY3DPEHPK3PXP",
        )
        provider.connect = lambda: (
            setattr(provider, "is_authenticated", True)
            or setattr(provider, "jwt_token", "mock_jwt")
            or True
        )
        provider.fetch_live_quotes = lambda _allow_reconnect=True: (
            setattr(provider, "last_fetch_time", time.time())
            or setattr(
                provider,
                "cached_quotes",
                {
                    "RELIANCE": {
                        "ltp": 2910.0,
                        "open": 2900.0,
                        "high": 2925.0,
                        "low": 2895.0,
                        "tradeVolume": 1000,
                        "percentChange": 0.5,
                    },
                    "TCS": {
                        "ltp": 4100.0,
                        "open": 4080.0,
                        "high": 4120.0,
                        "low": 4070.0,
                        "tradeVolume": 800,
                        "percentChange": 0.4,
                    },
                },
            )
            or dict(provider.cached_quotes)
        )

        # Simulate slow and partially failing historical candle calls without touching real network.
        def _slow_or_failing_candles(token, exchange="NSE", interval="ONE_DAY", _allow_reconnect=True):
            if token == TOKEN_MAP["TCS"]["token"]:
                time.sleep(0.25)
                return []  # Simulated candle failure/empty return
            time.sleep(0.25)
            return [
                {
                    "timestamp": f"2026-12-14T09:{15 + (i % 40):02d}:00+05:30",
                    "open": 2900.0 + i,
                    "high": 2920.0 + i,
                    "low": 2890.0 + i,
                    "close": 2910.0 + i,
                    "volume": 1000 + i * 10,
                    "is_closed": True,
                    "timeframe": interval,
                    "candle_status": "HISTORICAL",
                }
                for i in range(30)
            ]

        provider.fetch_historical_candles = _slow_or_failing_candles
        probe_secret = "probe_secret_regression_02"
        rt = _make_runtime(self.tmp_path, provider, probe_secret=probe_secret)
        rt.authenticate_broker(verify_fresh_tick=True)
        _simulate_ws_live(rt)
        handler_cls = make_api_handler(rt)

        def _in_memory_urlopen(req, timeout=2.0, context=None):
            hdrs = {k: v for k, v in req.header_items()}
            st, body = _dispatch_handler(handler_cls, req.get_method(), "/api/health", headers=hdrs)
            return _FakeHTTPResponse(st, json.dumps(body).encode("utf-8"))

        now_mono = [2000.0]
        now_utc = [datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)]
        sup_state_dir = self.tmp_path / "sup_state"
        sup = TradeLensSupervisor(
            state_dir=sup_state_dir,
            services=[
                SupervisedServiceSpec(
                    name="backend",
                    command=["mock-backend"],
                    health_url="http://127.0.0.1:8000/api/health",
                    startup_grace_seconds=0.0,
                    max_consecutive_health_failures=3,
                )
            ],
            restart_policy=RestartPolicy(max_restarts=3, window_seconds=300.0, initial_backoff_seconds=1.0),
            power_monitor=PowerAndSleepMonitor(
                sup_state_dir / "sup_hb.json",
                wall_clock=lambda: now_utc[0],
                mono_clock=lambda: now_mono[0],
                cmd_runner=lambda _c: (0, "AC Power\n100%", ""),
            ),
            process_spawner=lambda _spec: _DummyProc(),
            health_probe=lambda url: default_http_health_probe(url, timeout=2.0, probe_secret=probe_secret),
            mono_clock=lambda: now_mono[0],
            wall_clock=lambda: now_utc[0],
        )

        scan_done = threading.Event()
        scan_errors = []
        scan_payloads = []

        def _scan() -> None:
            try:
                scan_payloads.append(rt.get_scan_payload())
            except Exception as exc:
                scan_errors.append(exc)
            finally:
                scan_done.set()

        try:
            sup.startup()
            with patch("backend.app.runtime.supervisor.urllib.request.urlopen", side_effect=_in_memory_urlopen):
                t = threading.Thread(target=_scan, daemon=True)
                t.start()
                while not scan_done.is_set():
                    now_mono[0] += 0.1
                    sup.step_once()
                    time.sleep(0.05)
                t.join(timeout=2.0)

            self.assertEqual(scan_errors, [])
            self.assertEqual(len(scan_payloads), 1)
            self.assertEqual(scan_payloads[0]["data_status"], "LIVE")
            self.assertEqual(sup.states["backend"].consecutive_health_failures, 0)
            self.assertEqual(sup.states["backend"].restart_count_total, 0)
            self.assertEqual(sup.states["backend"].status, "RUNNING")
            self.assertEqual(rt.health.broker_auth_status, BrokerAuthState.AUTHENTICATED)
        finally:
            sup.shutdown(owner_initiated=False, reason="TEST_END")

    def test_03_concurrent_scans_coalesced_no_duplicate_fetches(self) -> None:
        release = threading.Event()
        provider = _BlockingStubProvider(release_event=release)
        rt = _make_runtime(self.tmp_path, provider)
        rt.authenticate_broker(verify_fresh_tick=True)
        _simulate_ws_live(rt)

        results = []
        errors = []
        res_lock = threading.Lock()

        def _worker() -> None:
            try:
                payload = rt.get_scan_payload()
                with res_lock:
                    results.append(payload)
            except Exception as exc:
                with res_lock:
                    errors.append(exc)

        threads = [threading.Thread(target=_worker) for _ in range(5)]
        for t in threads:
            t.start()
        self.assertTrue(provider.entered_fetch.wait(timeout=2.0))
        time.sleep(0.1)
        release.set()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 5)
        self.assertEqual(provider.get_all_stocks_calls, 1, "Concurrent scans must share single in-flight fetch")
        for res in results:
            self.assertEqual(res["data_status"], "LIVE")
            self.assertEqual(len(res["all_watchlist_stocks"]), 1)

        # Follow-up scan within TTL uses bounded cache rather than refiring provider.
        cached_res = rt.get_scan_payload()
        self.assertEqual(cached_res["data_status"], "LIVE")
        self.assertEqual(provider.get_all_stocks_calls, 1)

        # Direct AngelOneSmartAPIProvider concurrent calls also coalesce + cache cleanly.
        angel = AngelOneSmartAPIProvider(
            api_key="test_key_1234",
            client_code="TEST1234",
            password="test_password",
            totp_secret="JBSWY3DPEHPK3PXP",
        )
        angel.is_authenticated = True
        angel.jwt_token = "mock_jwt"
        candle_calls = {"count": 0}
        candle_gate = threading.Event()
        first_entered = threading.Event()

        angel.fetch_live_quotes = lambda _allow_reconnect=True: (
            setattr(angel, "last_fetch_time", time.time())
            or setattr(angel, "cached_quotes", {"RELIANCE": {"ltp": 2910.0, "tradeVolume": 1000, "percentChange": 0.5}})
            or dict(angel.cached_quotes)
        )

        def _gated_candles(token, exchange="NSE", interval="ONE_DAY", _allow_reconnect=True):
            candle_calls["count"] += 1
            first_entered.set()
            candle_gate.wait(timeout=5.0)
            return []

        angel.fetch_historical_candles = _gated_candles

        direct_results = []
        direct_threads = [threading.Thread(target=lambda: direct_results.append(angel.get_all_stocks())) for _ in range(4)]
        for t in direct_threads:
            t.start()
        self.assertTrue(first_entered.wait(timeout=2.0))
        time.sleep(0.05)
        candle_gate.set()
        for t in direct_threads:
            t.join(timeout=5.0)

        self.assertEqual(len(direct_results), 4)
        self.assertEqual(candle_calls["count"], 1, "Concurrent AngelOne get_all_stocks calls must coalesce")

    def test_04_broker_auth_intact_during_scan_and_fails_closed_on_401_expiry(self) -> None:
        release = threading.Event()
        provider = _BlockingStubProvider(release_event=release)
        rt = _make_runtime(self.tmp_path, provider)
        rt.authenticate_broker(verify_fresh_tick=True)
        _simulate_ws_live(rt)

        scan_thread = threading.Thread(target=rt.get_scan_payload, daemon=True)
        scan_thread.start()
        self.assertTrue(provider.entered_fetch.wait(timeout=2.0))

        mid_health = rt.get_health_payload()
        self.assertEqual(mid_health["signals"]["broker_auth_status"], BrokerAuthState.AUTHENTICATED)
        self.assertTrue(provider.is_authenticated)

        release.set()
        scan_thread.join(timeout=5.0)

        post_health = rt.get_health_payload()
        self.assertEqual(post_health["signals"]["broker_auth_status"], BrokerAuthState.AUTHENTICATED)

        # If provider reports session expiry during a subsequent scan after cache invalidation, fail closed.
        rt.invalidate_universe_cache()
        orig_get_all = provider.get_all_stocks

        def _expire_auth(_allow_reconnect: bool = True):
            provider.is_authenticated = False
            provider.jwt_token = None
            return []

        provider.get_all_stocks = _expire_auth
        stocks, snap = rt._active_stock_universe()
        self.assertEqual(stocks, [])
        self.assertEqual(snap["signals"]["broker_auth_status"], BrokerAuthState.EXPIRED)
        self.assertEqual(snap["engine_status"], EngineState.UNAVAILABLE)
        provider.get_all_stocks = orig_get_all

    def test_05_genuine_backend_failure_still_detected_by_supervisor(self) -> None:
        def _raise_http_500(req, timeout=1.0, context=None):
            raise urllib.error.HTTPError(req.full_url, 500, "Internal Server Error", {}, None)

        now_mono = [3000.0]
        now_utc = [datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)]
        sup_state_dir = self.tmp_path / "sup_fail_state"
        sup = TradeLensSupervisor(
            state_dir=sup_state_dir,
            services=[
                SupervisedServiceSpec(
                    name="backend",
                    command=["mock-backend"],
                    health_url="http://127.0.0.1:8000/api/health",
                    startup_grace_seconds=0.0,
                    max_consecutive_health_failures=3,
                )
            ],
            restart_policy=RestartPolicy(max_restarts=3, window_seconds=300.0, initial_backoff_seconds=2.0),
            power_monitor=PowerAndSleepMonitor(
                sup_state_dir / "sup_hb.json",
                wall_clock=lambda: now_utc[0],
                mono_clock=lambda: now_mono[0],
                cmd_runner=lambda _c: (0, "AC Power\n100%", ""),
            ),
            process_spawner=lambda _spec: _DummyProc(),
            health_probe=lambda url: default_http_health_probe(url, timeout=1.0),
            mono_clock=lambda: now_mono[0],
            wall_clock=lambda: now_utc[0],
        )

        try:
            sup.startup()
            with patch("backend.app.runtime.supervisor.urllib.request.urlopen", side_effect=_raise_http_500):
                sup.step_once()
                self.assertEqual(sup.states["backend"].consecutive_health_failures, 1)
                sup.step_once()
                self.assertEqual(sup.states["backend"].consecutive_health_failures, 2)
                sup.step_once()
            self.assertEqual(sup.states["backend"].status, "RESTARTING")
            self.assertEqual(sup.states["backend"].restart_count_total, 1)
            self.assertIn("HTTP Error 500", sup.states["backend"].last_failure_reason or "")
        finally:
            sup.shutdown(owner_initiated=False, reason="TEST_END")


if __name__ == "__main__":
    unittest.main()
