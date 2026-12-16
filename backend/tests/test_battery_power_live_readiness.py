"""Regression tests ensuring AC power is advisory only and not mandatory for Angel One LIVE readiness."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.app.runtime.health_and_safety import (
    BrokerAuthState,
    EngineState,
    FeedState,
    FreshnessState,
    RuntimeHealthCoordinator,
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
    _seq = 70000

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


def _dispatch_handler(handler_cls, method: str, path: str, headers: dict | None = None):
    req_headers = {"Host": "127.0.0.1:8000"}
    if headers:
        req_headers.update(headers)
    lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in req_headers.items()]
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")
    sock = _InMemoryHTTPRequest(raw_req)
    handler_cls(sock, ("127.0.0.1", 54321), _DummyHTTPServer())
    raw_resp = sock._wfile.getvalue()
    head_bytes, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
    status_code = int(head_bytes.decode("utf-8", errors="replace").splitlines()[0].split()[1])
    return status_code, json.loads(body_bytes.decode("utf-8", errors="replace"))


class _StubBrokerProvider:
    def __init__(self) -> None:
        self.is_authenticated = False
        self.jwt_token = None
        self.cached_quotes = {}
        self.last_fetch_time = 0.0
        self.expire_on_next_fetch = False

    def connect(self) -> bool:
        self.is_authenticated = True
        self.jwt_token = "eyJhbGciOiJIUzUxMiJ9.stub.sig"
        return True

    def fetch_live_quotes(self, _allow_reconnect: bool = True):
        if self.expire_on_next_fetch:
            self.is_authenticated = False
            self.jwt_token = None
            return dict(self.cached_quotes)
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
        candles = [
            {
                "timestamp": f"2026-12-14T09:{15 + (i % 40):02d}:00+05:30",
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


class _MockClock:
    def __init__(self) -> None:
        self.utc = datetime(2026, 12, 15, 5, 0, 0, tzinfo=timezone.utc)  # 10:30 IST
        self.mono = 1000.0

    def now_utc(self) -> datetime:
        return self.utc

    def now_mono(self) -> float:
        return self.mono

    def advance(self, wall_sec: float, mono_sec: float | None = None) -> None:
        self.utc = self.utc + timedelta(seconds=wall_sec)
        self.mono += wall_sec if mono_sec is None else mono_sec


def _build_runtime(
    tmp_path: Path,
    clock: _MockClock,
    power_mode: dict[str, str],
    probe_secret: str = "battery_probe_secret_123",
):
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    hist_dir = tmp_path / "historical"
    hist_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_text(json.dumps({"initial_capital": 50000.0, "trades": []}), encoding="utf-8")

    def _runner(cmd):
        if cmd == ["sysctl", "-n", "hw.model"]:
            return 0, "Mac15,6\n", ""
        if cmd == ["pmset", "-g", "custom"]:
            return 0, "Battery Power:\n sleep 1\nAC Power:\n sleep 1\n", ""
        if cmd == ["pmset", "-g", "batt"]:
            return 0, power_mode["batt_output"], ""
        return 0, "26.0\n", ""

    provider = _StubBrokerProvider()
    health = RuntimeHealthCoordinator(freshness_ttl_seconds=15.0, clock=clock.now_utc)
    health.mark_vpn_status(False, "Tailscale stopped.")
    power = PowerAndSleepMonitor(
        state_dir / "heartbeat.json",
        wall_clock=clock.now_utc,
        mono_clock=clock.now_mono,
        cmd_runner=_runner,
    )
    mgr = RemoteAccessManager(
        state_path=state_dir / "remote_auth.json",
        owner_secret="OwnerPass!2026",
        remote_mode_enabled=False,
    )
    rt = TradeLensAppRuntime(
        state_dir=state_dir,
        provider=provider,
        remote_access=mgr,
        health_coordinator=health,
        power_monitor=power,
        ledger_path=ledger_path,
        historical_dir=hist_dir,
        allow_sample_fallback=False,
        freshness_ttl_seconds=15.0,
        environ={
            "ANGEL_API_KEY": "test_key_1234",
            "ANGEL_CLIENT_CODE": "TEST1234",
            "ANGEL_PASSWORD": "test_password",
            "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP",
            "TRADELENS_SUPERVISOR_PROBE_SECRET": probe_secret,
        },
    )
    power._on_unexpected_sleep = rt._handle_unexpected_sleep
    return rt, provider, health, power


class TestBatteryPowerLiveReadiness(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.clock = _MockClock()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _simulate_ws_tick(self, health) -> None:
        from backend.app.runtime.health_and_safety import SubscriptionState, TransportState
        now = self.clock.now_utc()
        health.mark_ws_transport(TransportState.SOCKET_CONNECTED, "Mock WS connected.")
        health.mark_ws_subscription(SubscriptionState.SUBSCRIBED, count=12, detail="Mock WS subscribed.")
        health.record_market_data_tick(
            tick_timestamp=now,
            now_utc=now,
            exchange_timestamp=now,
            source="WEBSOCKET_V2",
        )

    def test_01_auth_and_live_status_succeed_on_battery_with_advisory_warning(self) -> None:
        power_mode = {"batt_output": "Now drawing from 'Battery Power'\n -InternalBattery-0\t65%; discharging;"}
        rt, _provider, health, _power = _build_runtime(self.tmp_path, self.clock, power_mode)

        auth_snap = rt.authenticate_broker(verify_fresh_tick=True)
        self.assertEqual(auth_snap["signals"]["broker_auth_status"], BrokerAuthState.AUTHENTICATED)
        self.assertEqual(auth_snap["data_status"], "REST_SNAPSHOT")
        self._simulate_ws_tick(health)
        auth_snap = rt.get_health_payload()
        self.assertEqual(auth_snap["signals"]["feed_connectivity"], FeedState.CONNECTED)
        self.assertEqual(auth_snap["signals"]["market_data_freshness"], FreshnessState.FRESH)
        self.assertEqual(auth_snap["power"]["power_source"], "BATTERY_POWER")
        self.assertEqual(auth_snap["engine_status"], EngineState.LIVE)
        self.assertEqual(auth_snap["data_status"], "LIVE")
        self.assertFalse(auth_snap["order_execution_enabled"])
        self.assertEqual(auth_snap["failure_reasons"], [])
        self.assertTrue(any("BATTERY_POWER_WARNING" in w for w in auth_snap["warnings"]))

        # Scan on battery must serve LIVE universe without gating out AC power.
        scan = rt.get_scan_payload()
        self.assertEqual(scan["engine_status"], EngineState.LIVE)
        self.assertEqual(scan["data_status"], "LIVE")
        self.assertEqual(len(scan["all_watchlist_stocks"]), 1)
        self.assertTrue(any("BATTERY_POWER_WARNING" in w for w in scan["warnings"]))

        # Stale data on battery still degrades cleanly after 15.0s TTL.
        self.clock.advance(20.0, 20.0)
        stale_snap = rt.get_health_payload()
        self.assertEqual(stale_snap["engine_status"], EngineState.DEGRADED)
        self.assertEqual(stale_snap["data_status"], "STALE")
        self.assertEqual(stale_snap["signals"]["market_data_freshness"], FreshnessState.STALE)
        self.assertTrue(any("STALE_MARKET_DATA" in r for r in stale_snap["failure_reasons"]))

        # Restore fresh tick before testing expiry & low battery.
        self._simulate_ws_tick(health)
        self.assertEqual(rt.get_health_payload()["engine_status"], EngineState.LIVE)

    def test_02_low_battery_warning_and_expired_auth_on_battery(self) -> None:
        power_mode = {"batt_output": "Now drawing from 'Battery Power'\n -InternalBattery-0\t14%; discharging;"}
        rt, provider, health, _power = _build_runtime(self.tmp_path, self.clock, power_mode)

        rt.authenticate_broker(verify_fresh_tick=True)
        self._simulate_ws_tick(health)
        snap = rt.get_health_payload()
        self.assertEqual(snap["engine_status"], EngineState.LIVE)
        self.assertEqual(snap["data_status"], "LIVE")
        self.assertTrue(any("BATTERY_POWER_WARNING" in w for w in snap["warnings"]))
        self.assertTrue(any("LOW_BATTERY_WARNING" in w for w in snap["warnings"]))
        self.assertTrue(any("LOW_BATTERY_WARNING" in w for w in snap["power"]["warnings"]))

        # Expired broker auth must remain UNAVAILABLE on battery.
        provider.expire_on_next_fetch = True
        rt._refresh_live_quotes_locked()
        exp_snap = rt.get_health_payload()
        self.assertEqual(exp_snap["signals"]["broker_auth_status"], BrokerAuthState.EXPIRED)
        self.assertEqual(exp_snap["engine_status"], EngineState.UNAVAILABLE)
        self.assertEqual(exp_snap["data_status"], "UNAVAILABLE")
        self.assertTrue(any("BROKER_AUTH_EXPIRED" in r for r in exp_snap["failure_reasons"]))

    def test_03_sleep_and_unexpected_shutdown_protection_preserved_on_battery(self) -> None:
        power_mode = {"batt_output": "Now drawing from 'Battery Power'\n -InternalBattery-0\t55%; discharging;"}
        rt, provider, health, power = _build_runtime(self.tmp_path, self.clock, power_mode)

        rt.authenticate_broker(verify_fresh_tick=True)
        self._simulate_ws_tick(health)
        self.assertEqual(rt.get_health_payload()["engine_status"], EngineState.LIVE)

        # Simulate unexpected sleep on battery (wall clock jumps 180s while mono advances 1s).
        self.clock.advance(wall_sec=180.0, mono_sec=1.0)
        sleep_snap = rt.get_health_payload()
        self.assertTrue(power.unexpected_sleep_detected)
        self.assertNotEqual(sleep_snap["data_status"], "LIVE")
        self.assertEqual(sleep_snap["engine_status"], EngineState.DEGRADED)
        self.assertEqual(provider.cached_quotes, {})
        self.assertTrue(any("HOME_SLEEP_DETECTED" in r for r in sleep_snap["failure_reasons"]))

        # Simulate process restart reading dirty heartbeat.json (clean_shutdown=False).
        hb_path = self.tmp_path / "state" / "heartbeat.json"
        self.assertTrue(hb_path.exists())
        rt_after_crash, _, _, _ = _build_runtime(self.tmp_path / "restarted", self.clock, power_mode)
        (self.tmp_path / "restarted" / "state" / "heartbeat.json").write_text(hb_path.read_text(encoding="utf-8"), encoding="utf-8")
        rt_restarted, _, _, _ = _build_runtime(self.tmp_path / "restarted", self.clock, power_mode)
        boot_snap = rt_restarted.get_health_payload()
        self.assertEqual(boot_snap["engine_status"], EngineState.UNAVAILABLE)
        self.assertTrue(boot_snap["power"]["unexpected_shutdown_detected"])
        self.assertTrue(any("RECOVERED_FROM_UNEXPECTED_SHUTDOWN" in r for r in boot_snap["failure_reasons"]))

    def test_04_ac_power_normal_and_supervisor_responsive_on_battery(self) -> None:
        power_mode = {"batt_output": "Now drawing from 'AC Power'\n -InternalBattery-0\t98%; charged;"}
        probe_secret = "battery_sup_probe_secret"
        rt, _provider, health, power = _build_runtime(self.tmp_path, self.clock, power_mode, probe_secret=probe_secret)

        rt.authenticate_broker(verify_fresh_tick=True)
        self._simulate_ws_tick(health)
        ac_snap = rt.get_health_payload()
        self.assertEqual(ac_snap["power"]["power_source"], "AC_POWER")
        self.assertEqual(ac_snap["engine_status"], EngineState.LIVE)
        self.assertEqual(ac_snap["data_status"], "LIVE")
        self.assertEqual(ac_snap["warnings"], [])
        self.assertEqual(ac_snap["failure_reasons"], [])
        self.assertTrue(power.evaluate_policy(now_utc=self.clock.now_utc()).should_hold_awake_assertion)

        # Unplug to battery while supervisor runs health probes -> responsive, zero restarts, stays LIVE.
        power_mode["batt_output"] = "Now drawing from 'Battery Power'\n -InternalBattery-0\t62%; discharging;"
        handler_cls = make_api_handler(rt)

        def _in_memory_urlopen(req, timeout=2.0, context=None):
            hdrs = {k: v for k, v in req.header_items()}
            st, body = _dispatch_handler(handler_cls, req.get_method(), "/api/health", headers=hdrs)
            return _FakeHTTPResponse(st, json.dumps(body).encode("utf-8"))

        sup_dir = self.tmp_path / "sup_state"
        sup = TradeLensSupervisor(
            state_dir=sup_dir,
            services=[
                SupervisedServiceSpec(
                    name="backend",
                    command=["mock-backend"],
                    health_url="http://127.0.0.1:8000/api/health",
                    startup_grace_seconds=0.0,
                    max_consecutive_health_failures=3,
                )
            ],
            restart_policy=RestartPolicy(max_restarts=3, window_seconds=300.0),
            power_monitor=PowerAndSleepMonitor(
                sup_dir / "sup_hb.json",
                wall_clock=self.clock.now_utc,
                mono_clock=self.clock.now_mono,
                cmd_runner=lambda c: (0, power_mode["batt_output"], "") if c == ["pmset", "-g", "batt"] else (0, "Mac15,6\n", ""),
            ),
            process_spawner=lambda _spec: _DummyProc(),
            health_probe=lambda url: default_http_health_probe(url, timeout=2.0, probe_secret=probe_secret),
            mono_clock=self.clock.now_mono,
            wall_clock=self.clock.now_utc,
        )
        try:
            sup.startup()
            with patch("backend.app.runtime.supervisor.urllib.request.urlopen", side_effect=_in_memory_urlopen):
                for _ in range(4):
                    self.clock.advance(1.0, 1.0)
                    sup.step_once()
            self.assertEqual(sup.states["backend"].consecutive_health_failures, 0)
            self.assertEqual(sup.states["backend"].restart_count_total, 0)
            self.assertEqual(sup.states["backend"].status, "RUNNING")
            batt_live = rt.get_health_payload()
            self.assertEqual(batt_live["engine_status"], EngineState.LIVE)
            self.assertEqual(batt_live["data_status"], "LIVE")
        finally:
            sup.shutdown(owner_initiated=False, reason="TEST_END")


if __name__ == "__main__":
    unittest.main()
