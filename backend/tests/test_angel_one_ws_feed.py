"""Comprehensive mocked regression tests for Angel One SmartWebSocket V2 feed integration."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.data.angel_one import AngelOneSmartAPIProvider
from app.data.angel_one_ws import (
    EXCHANGE_CDE_FO,
    EXCHANGE_NSE_CM,
    MODE_LTP,
    MODE_QUOTE,
    MODE_SNAP_QUOTE,
    WebSocketAuthError,
    build_smartapi_binary_packet,
    decode_smartapi_binary_packet,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.app.runtime.health_and_safety import (
    BrokerAuthState,
    EngineState,
    FeedState,
    FreshnessState,
    MarketDataDeliveryState,
    RuntimeHealthCoordinator,
    SubscriptionState,
    TransportState,
)
from backend.app.runtime.power_policy import PowerAndSleepMonitor
from backend.app.runtime.security import RemoteAccessManager
from backend.tests.test_health_probe_starvation_regression import _dispatch_handler


class _MockClock:
    def __init__(self, initial_utc: Optional[datetime] = None) -> None:
        # 2026-12-15 05:00:00Z == 10:30:00 IST (Tuesday, NSE cash session OPEN)
        self.utc = initial_utc or datetime(2026, 12, 15, 5, 0, 0, tzinfo=timezone.utc)
        self.mono = 1000.0
        self._lock = threading.Lock()

    def now_utc(self) -> datetime:
        with self._lock:
            return self.utc

    def now_mono(self) -> float:
        with self._lock:
            return self.mono

    def advance(self, wall_sec: float, mono_sec: Optional[float] = None) -> datetime:
        with self._lock:
            self.utc = self.utc + timedelta(seconds=wall_sec)
            self.mono += wall_sec if mono_sec is None else mono_sec
            return self.utc


class _FakeWSTransport:
    """Thread-safe in-memory RFC 6455 transport double for AngelOneSmartWebSocketFeed."""

    def __init__(self, controller: "_FakeWSController", idx: int) -> None:
        self._ctrl = controller
        self.idx = idx
        self.url: Optional[str] = None
        self.headers: Dict[str, str] = {}
        self.sent_texts: List[str] = []
        self.closed = False
        self._inbox: Deque[Any] = deque()
        self._cv = threading.Condition()

    def connect(self, url: str, headers: Dict[str, str], timeout: float = 10.0) -> None:
        self.url = url
        self.headers = dict(headers)
        if self._ctrl.connect_side_effect is not None:
            eff = self._ctrl.connect_side_effect
            if callable(eff):
                err = eff(self.idx)
                if err is not None:
                    raise err
            else:
                raise eff
        self._ctrl.on_transport_connected(self)

    def send_text(self, payload: str) -> None:
        self.sent_texts.append(payload)
        try:
            data = json.loads(payload)
            if isinstance(data, dict) and data.get("action") in (0, 1) and data.get("correlationID"):
                ack = json.dumps({"correlationID": data["correlationID"], "status": "SUCCESS"})
                self.push_text(ack)
        except Exception:
            pass
        if payload == "ping" and self._ctrl.auto_pong:
            self.push_text("pong")

    def push_binary(self, payload: bytes) -> None:
        with self._cv:
            self._inbox.append((0x2, payload))
            self._cv.notify_all()

    def push_text(self, payload: str) -> None:
        with self._cv:
            self._inbox.append((0x1, payload.encode("utf-8")))
            self._cv.notify_all()

    def push_close(self, reason: str = "") -> None:
        with self._cv:
            self._inbox.append((0x8, reason.encode("utf-8")))
            self._cv.notify_all()

    def push_error(self, exc: Exception) -> None:
        with self._cv:
            self._inbox.append(exc)
            self._cv.notify_all()

    def recv_frame(self, timeout: float = 1.0) -> Optional[Tuple[int, bytes]]:
        with self._cv:
            if self.closed:
                raise EOFError("Transport closed locally.")
            if not self._inbox:
                self._cv.wait(timeout=min(timeout, 0.05))
            if self.closed:
                raise EOFError("Transport closed locally.")
            if not self._inbox:
                return None
            item = self._inbox.popleft()
        if isinstance(item, Exception):
            raise item
        return item

    def close(self) -> None:
        with self._cv:
            self.closed = True
            self._cv.notify_all()


class _FakeWSController:
    def __init__(self, connect_side_effect: Any = None, auto_pong: bool = True) -> None:
        self.transports: List[_FakeWSTransport] = []
        self.connect_side_effect = connect_side_effect
        self.auto_pong = auto_pong
        self._lock = threading.Lock()
        self._connected_event = threading.Event()
        self.connect_events: Dict[int, threading.Event] = {}

    def factory(self) -> _FakeWSTransport:
        with self._lock:
            idx = len(self.transports) + 1
            t = _FakeWSTransport(self, idx)
            self.transports.append(t)
            return t

    def on_transport_connected(self, transport: _FakeWSTransport) -> None:
        with self._lock:
            ev = self.connect_events.setdefault(transport.idx, threading.Event())
            ev.set()
            self._connected_event.set()

    def wait_connected(self, count: int = 1, timeout: float = 2.0) -> _FakeWSTransport:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if len(self.transports) >= count:
                    t = self.transports[count - 1]
                    ev = self.connect_events.get(t.idx)
                    if ev is not None and ev.is_set():
                        return t
            time.sleep(0.01)
        raise AssertionError(f"Timed out waiting for WS transport #{count}")


class _MockBrokerProvider(AngelOneSmartAPIProvider):
    """AngelOneSmartAPIProvider subclass with deterministic offline auth/candles."""

    def __init__(
        self,
        *,
        connect_ok: bool = True,
        jwt_token: str = "jwt_dummy_secret_xyz",
        feed_token: str = "feed_dummy_secret_xyz",
        rest_quotes: Optional[Dict[str, Any]] = None,
        stocks_fn: Optional[Any] = None,
    ) -> None:
        super().__init__(
            api_key="api_dummy_secret_key",
            client_code="AAAM0000",
            password="pass_dummy_secret_pw",
            totp_secret="JBSWY3DPEHPK3PXP",
        )
        self._connect_ok = connect_ok
        self._mock_jwt = jwt_token
        self._mock_feed = feed_token
        self._mock_rest_quotes = rest_quotes or {}
        self._stocks_fn = stocks_fn

    def connect(self) -> bool:
        if not self._connect_ok:
            self.is_authenticated = False
            self.jwt_token = None
            self.feed_token = None
            return False
        self.is_authenticated = True
        self.jwt_token = self._mock_jwt
        self.feed_token = self._mock_feed
        self.last_fetch_time = time.time()
        return True

    def fetch_live_quotes(self, _allow_reconnect: bool = True) -> Dict[str, Dict[str, Any]]:
        self.last_fetch_time = time.time()
        if self._mock_rest_quotes:
            with self._quotes_lock:
                self.cached_quotes.update(self._mock_rest_quotes)
            return dict(self._mock_rest_quotes)
        return {}

    def get_all_stocks(self, _allow_reconnect: bool = True) -> List[Dict[str, Any]]:
        if self._stocks_fn is not None:
            return self._stocks_fn()
        return []


def _wait_until(predicate, timeout: float = 2.0, desc: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for {desc}")


class TestAngelOneSmartWebSocketV2Feed(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.clock = _MockClock()
        self.power_mode = {"batt": "Now drawing from 'AC Power'\n -InternalBattery-0\t95%; charged;"}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _build_runtime(
        self,
        provider: Optional[_MockBrokerProvider] = None,
        ctrl: Optional[_FakeWSController] = None,
        clock: Optional[_MockClock] = None,
        freshness_ttl_seconds: float = 15.0,
    ) -> Tuple[TradeLensAppRuntime, _MockBrokerProvider, _FakeWSController, RuntimeHealthCoordinator]:
        clk = clock or self.clock
        prov = provider or _MockBrokerProvider()
        ws_ctrl = ctrl or _FakeWSController()
        state_dir = self.tmp_path / f"state_{time.monotonic_ns()}"
        state_dir.mkdir(parents=True, exist_ok=True)
        hist_dir = self.tmp_path / "historical"
        hist_dir.mkdir(parents=True, exist_ok=True)
        ledger_path = self.tmp_path / f"ledger_{time.monotonic_ns()}.json"
        ledger_path.write_text(json.dumps({"initial_capital": 50000.0, "trades": []}), encoding="utf-8")

        health = RuntimeHealthCoordinator(freshness_ttl_seconds=freshness_ttl_seconds, clock=clk.now_utc)
        health.mark_vpn_status(False, "Tailscale disabled in WS test.")
        power = PowerAndSleepMonitor(
            state_dir / "heartbeat.json",
            wall_clock=clk.now_utc,
            mono_clock=clk.now_mono,
            cmd_runner=lambda c: (0, self.power_mode["batt"], "") if c == ["pmset", "-g", "batt"] else (0, "Mac15,6\n", ""),
        )
        mgr = RemoteAccessManager(
            state_path=state_dir / "remote_auth.json",
            owner_secret="OwnerPass!2026",
            remote_mode_enabled=False,
        )
        # Bind directly through TradeLensAppRuntime with injected transport + fast clock/timers
        rt = TradeLensAppRuntime(
            state_dir=state_dir,
            provider=prov,
            remote_access=mgr,
            health_coordinator=health,
            power_monitor=power,
            ledger_path=ledger_path,
            historical_dir=hist_dir,
            allow_sample_fallback=False,
            freshness_ttl_seconds=freshness_ttl_seconds,
            ws_transport_factory=ws_ctrl.factory,
            ws_clock=clk.now_utc,
            ws_mono_clock=clk.now_mono,
            environ={
                "ANGEL_API_KEY": "api_dummy_secret_key",
                "ANGEL_CLIENT_CODE": "AAAM0000",
                "ANGEL_PASSWORD": "pass_dummy_secret_pw",
                "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP",
                "TRADELENS_SUPERVISOR_PROBE_SECRET": "sup_secret_123",
            },
        )
        # Speed up reconnect/heartbeat inside the runtime-owned ws_feed cleanly for fast deterministic tests
        rt.ws_feed._heartbeat_interval_sec = 0.08
        rt.ws_feed._reconnect_base_sec = 0.05
        rt.ws_feed._reconnect_max_sec = 0.20
        rt.ws_feed._max_reconnect_attempts = 5
        self.addCleanup(lambda: rt.ws_feed.stop(reason="TEST_CLEANUP"))
        return rt, prov, ws_ctrl, health

    def _ms(self, dt: Optional[datetime] = None) -> int:
        return int((dt or self.clock.now_utc()).timestamp() * 1000)

    def test_01_explicit_auth_starts_single_ws_connection_with_required_headers(self) -> None:
        rt, prov, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)

        self.assertTrue(rt.ws_feed.is_running)
        self.assertEqual(len(ctrl.transports), 1)
        self.assertEqual(tr.headers["Authorization"], prov.jwt_token)
        self.assertEqual(tr.headers["x-api-key"], prov.api_key)
        self.assertEqual(tr.headers["x-client-code"], prov.client_code)
        self.assertEqual(tr.headers["x-feed-token"], prov.feed_token)
        _wait_until(lambda: any('"action": 1' in m for m in tr.sent_texts), desc="subscribe request")
        _wait_until(
            lambda: rt.get_health_payload()["signals"]["subscription_status"] == SubscriptionState.SUBSCRIBED,
            desc="SUBSCRIBED ack",
        )

    def test_02_duplicate_auth_and_concurrent_scans_do_not_create_duplicate_connections(self) -> None:
        rt, prov, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        t1 = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="sub 1")

        # Repeated auth with identical session reuses the single active connection (no duplicate socket).
        rt.authenticate_broker(verify_fresh_tick=True)
        self.assertEqual(len(ctrl.transports), 1)
        self.assertFalse(t1.closed)

        # Session token rotation cleanly replaces the prior socket rather than leaving 2 open sockets.
        prov._mock_jwt = "jwt_rotated_2"
        prov._mock_feed = "feed_rotated_2"
        rt.authenticate_broker(verify_fresh_tick=True)
        t2 = ctrl.wait_connected(2)
        _wait_until(lambda: t1.closed, desc="first transport closed")

        # Concurrent scans do not start additional WS connections.
        threads = [threading.Thread(target=rt.get_scan_payload) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=2.0)

        self.assertEqual(len(ctrl.transports), 2)
        self.assertFalse(t2.closed)
        self.assertTrue(rt.ws_feed.is_running)

    def test_03_auth_failure_does_not_start_ws_connection(self) -> None:
        rt, _, ctrl, _ = self._build_runtime(provider=_MockBrokerProvider(connect_ok=False))
        snap = rt.authenticate_broker(verify_fresh_tick=True)
        self.assertEqual(snap["signals"]["broker_auth_status"], BrokerAuthState.AUTH_FAILED)
        self.assertEqual(len(ctrl.transports), 0)
        self.assertFalse(rt.ws_feed.is_running)
        self.assertEqual(snap["signals"]["transport_status"], TransportState.SOCKET_DISCONNECTED)

    def test_04_auth_and_ws_connected_without_ticks_is_not_live(self) -> None:
        rt, _, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        snap = rt.get_health_payload()
        self.assertEqual(snap["signals"]["broker_auth_status"], BrokerAuthState.AUTHENTICATED)
        self.assertEqual(snap["signals"]["transport_status"], TransportState.SOCKET_CONNECTED)
        self.assertEqual(snap["signals"]["subscription_status"], SubscriptionState.SUBSCRIBED)
        self.assertEqual(snap["signals"]["market_data_delivery_status"], MarketDataDeliveryState.WAITING_FOR_TICKS)
        self.assertEqual(snap["signals"]["market_data_freshness"], FreshnessState.UNAVAILABLE)
        self.assertNotEqual(snap["engine_status"], EngineState.LIVE)
        self.assertEqual(snap["data_status"], "UNAVAILABLE")

    def test_05_binary_ltp_quote_snapquote_and_currency_decoding(self) -> None:
        exch_ms = self._ms()
        ltp_pkt = build_smartapi_binary_packet(
            token="99926000", ltp=24512.35, exchange_type=EXCHANGE_NSE_CM, mode=MODE_LTP, exchange_timestamp_ms=exch_ms
        )
        d_ltp = decode_smartapi_binary_packet(ltp_pkt)
        self.assertEqual(d_ltp["subscription_mode"], MODE_LTP)
        self.assertAlmostEqual(d_ltp["last_traded_price"], 24512.35, places=2)
        self.assertTrue(d_ltp["exchange_timestamp_available"])

        quote_pkt = build_smartapi_binary_packet(
            token="99926009",
            ltp=52100.50,
            exchange_type=EXCHANGE_NSE_CM,
            mode=MODE_QUOTE,
            exchange_timestamp_ms=exch_ms,
            volume_trade_for_the_day=12345,
            open_price=51900.0,
            high_price=52200.0,
            low_price=51800.0,
            closed_price=51950.0,
        )
        d_q = decode_smartapi_binary_packet(quote_pkt)
        self.assertEqual(d_q["volume_trade_for_the_day"], 12345)
        self.assertAlmostEqual(d_q["closed_price"], 51950.0, places=2)

        snap_pkt = build_smartapi_binary_packet(
            token="1234",
            ltp=84.5125,
            exchange_type=EXCHANGE_CDE_FO,
            mode=MODE_SNAP_QUOTE,
            exchange_timestamp_ms=exch_ms,
            last_traded_timestamp=int(exch_ms / 1000),
        )
        d_sq = decode_smartapi_binary_packet(snap_pkt)
        self.assertAlmostEqual(d_sq["last_traded_price"], 84.5125, places=4)
        self.assertIsNotNone(d_sq["last_traded_timestamp_utc"])

        # Verify end-to-end ingestion updates cached quotes & last_market_data_timestamp
        rt, prov, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")
        tr.push_binary(quote_pkt)
        _wait_until(lambda: "BANKNIFTY" in prov.cached_quotes, desc="BANKNIFTY quote updated")
        snap = rt.get_health_payload()
        self.assertEqual(snap["engine_status"], EngineState.LIVE)
        self.assertEqual(snap["data_status"], "LIVE")
        self.assertAlmostEqual(prov.cached_quotes["BANKNIFTY"]["ltp"], 52100.50, places=2)

    def test_06_packet_without_exchange_timestamp_is_rejected_from_freshness(self) -> None:
        rt, _, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        # Packet with exchange_timestamp_ms = 0 must NOT mark stream LIVE
        pkt_no_ts = build_smartapi_binary_packet(
            token="99926000", ltp=24500.0, mode=MODE_QUOTE, exchange_timestamp_ms=0
        )
        tr.push_binary(pkt_no_ts)
        _wait_until(lambda: rt.health.rejected_packet_count >= 1, desc="rejected missing exchange timestamp")

        snap = rt.get_health_payload()
        self.assertFalse(snap["signals"]["exchange_timestamp_available"])
        self.assertIsNotNone(snap["signals"]["exchange_time_limitation"])
        self.assertNotEqual(snap["data_status"], "LIVE")

    def test_07_continuous_ticks_sustain_live_beyond_15s_ttl(self) -> None:
        rt, _, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        # Simulate 60s of trading with ticks pushed every 5s (> 4x the 15s TTL)
        for step in range(12):
            pkt = build_smartapi_binary_packet(
                token="99926000",
                ltp=24500.0 + step,
                mode=MODE_QUOTE,
                exchange_timestamp_ms=self._ms(),
            )
            tr.push_binary(pkt)
            _wait_until(lambda s=step + 1: rt.health.valid_tick_count >= s, desc=f"tick {step + 1}")
            snap = rt.get_health_payload()
            self.assertEqual(snap["engine_status"], EngineState.LIVE, f"Dropped out of LIVE at step {step}")
            self.assertEqual(snap["data_status"], "LIVE")
            self.clock.advance(5.0, 5.0)

        snap_final = rt.get_health_payload()
        self.assertEqual(snap_final["signals"]["valid_tick_count"], 12)
        self.assertEqual(snap_final["engine_status"], EngineState.LIVE)

    def test_08_silent_socket_past_15s_ttl_degrades_to_stale(self) -> None:
        rt, _, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        tr.push_binary(
            build_smartapi_binary_packet(token="99926000", ltp=24500.0, mode=MODE_QUOTE, exchange_timestamp_ms=self._ms())
        )
        _wait_until(lambda: rt.get_health_payload()["engine_status"] == EngineState.LIVE, desc="LIVE")

        # Advance past 15.0s TTL with zero further market-data packets
        self.clock.advance(16.0, 16.0)
        snap = rt.get_health_payload()
        self.assertEqual(snap["signals"]["transport_status"], TransportState.SOCKET_CONNECTED)
        self.assertEqual(snap["signals"]["market_data_freshness"], FreshnessState.STALE)
        self.assertEqual(snap["signals"]["market_data_delivery_status"], MarketDataDeliveryState.STALE)
        self.assertEqual(snap["data_status"], "STALE")
        self.assertEqual(snap["engine_status"], EngineState.DEGRADED)

    def test_09_heartbeat_pong_alone_does_not_sustain_fresh_or_live(self) -> None:
        rt, _, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        tr.push_binary(
            build_smartapi_binary_packet(token="99926000", ltp=24500.0, mode=MODE_QUOTE, exchange_timestamp_ms=self._ms())
        )
        _wait_until(lambda: rt.get_health_payload()["engine_status"] == EngineState.LIVE, desc="LIVE")

        # Advance 20s while receiving multiple heartbeat "pong" replies
        for _ in range(4):
            self.clock.advance(5.0, 5.0)
            tr.push_text("pong")
        _wait_until(lambda: rt.health.last_heartbeat_pong_timestamp is not None, desc="pong recorded")

        snap = rt.get_health_payload()
        self.assertEqual(snap["signals"]["market_data_freshness"], FreshnessState.STALE)
        self.assertEqual(snap["data_status"], "STALE")
        self.assertEqual(snap["engine_status"], EngineState.DEGRADED)

    def test_10_disconnect_and_bounded_reconnect_restores_subscription_and_live(self) -> None:
        rt, _, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        t1 = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="sub 1")

        # Unexpected EOF on transport 1 -> reconnects cleanly to transport 2 and re-subscribes
        t1.push_error(EOFError("Simulated network drop"))
        t2 = ctrl.wait_connected(2)
        _wait_until(lambda: any('"action": 1' in m for m in t2.sent_texts), desc="resubscribe on reconnect")
        t2.push_binary(
            build_smartapi_binary_packet(token="99926000", ltp=24600.0, mode=MODE_QUOTE, exchange_timestamp_ms=self._ms())
        )
        _wait_until(lambda: rt.get_health_payload()["engine_status"] == EngineState.LIVE, desc="LIVE restored after reconnect")
        self.assertGreaterEqual(rt.ws_feed.get_diagnostics()["reconnect_attempts"], 1)

    def test_11_auth_expiry_halts_reconnect_loop_and_marks_expired(self) -> None:
        ctrl = _FakeWSController()
        rt, prov, ctrl, _ = self._build_runtime(ctrl=ctrl)
        rt.authenticate_broker(verify_fresh_tick=True)
        t1 = ctrl.wait_connected(1)

        # Next connect attempts would also fail auth, and 401 on frame/close immediately halts reconnect.
        t1.push_error(WebSocketAuthError("401 Invalid Token"))
        _wait_until(lambda: rt.health.broker_auth_status == BrokerAuthState.EXPIRED, desc="EXPIRED auth state")
        time.sleep(0.15)

        snap = rt.get_health_payload()
        self.assertEqual(snap["signals"]["broker_auth_status"], BrokerAuthState.EXPIRED)
        self.assertFalse(prov.is_authenticated)
        self.assertFalse(rt.ws_feed.is_running)
        self.assertEqual(len(ctrl.transports), 1, "Auth expiry must NOT loop reconnects")
        self.assertEqual(snap["engine_status"], EngineState.UNAVAILABLE)

    def test_12_stale_generation_callback_cannot_corrupt_active_generation(self) -> None:
        rt, prov, ctrl, health = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        ctrl.wait_connected(1)
        gen1 = rt.ws_feed.active_generation

        prov._mock_jwt = "jwt_rotated_gen2"
        prov._mock_feed = "feed_rotated_gen2"
        rt.authenticate_broker(verify_fresh_tick=True)
        t2 = ctrl.wait_connected(2)
        gen2 = rt.ws_feed.active_generation
        self.assertGreater(gen2, gen1)

        t2.push_binary(
            build_smartapi_binary_packet(token="99926000", ltp=24700.0, mode=MODE_QUOTE, exchange_timestamp_ms=self._ms())
        )
        _wait_until(lambda: rt.get_health_payload()["engine_status"] == EngineState.LIVE, desc="gen2 LIVE")

        # Simulate stale delayed callbacks from old generation gen1
        rt._on_ws_transport_state(TransportState.SOCKET_DISCONNECTED, "Late old disconnect", gen1)
        rt._on_ws_packet_rejected("Late old decode error", gen1)
        rt._on_ws_auth_expired("Late old auth expiry", gen1)

        snap = rt.get_health_payload()
        self.assertEqual(snap["engine_status"], EngineState.LIVE)
        self.assertEqual(snap["signals"]["broker_auth_status"], BrokerAuthState.AUTHENTICATED)
        self.assertEqual(health.rejected_packet_count, 0)

    def test_13_outside_nse_trading_hours_refuses_live(self) -> None:
        # 2026-12-15 17:00:00Z == 22:30:00 IST (Tuesday night, market closed)
        after_hours_clock = _MockClock(datetime(2026, 12, 15, 17, 0, 0, tzinfo=timezone.utc))
        rt, _, ctrl, _ = self._build_runtime(clock=after_hours_clock)
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        tr.push_binary(
            build_smartapi_binary_packet(
                token="99926000", ltp=24500.0, mode=MODE_QUOTE, exchange_timestamp_ms=self._ms(after_hours_clock.now_utc())
            )
        )
        _wait_until(lambda: rt.health.valid_tick_count >= 1, desc="after-hours tick")

        snap = rt.get_health_payload()
        self.assertFalse(snap["signals"]["in_trading_hours"])
        self.assertEqual(snap["signals"]["market_data_delivery_status"], MarketDataDeliveryState.OUTSIDE_TRADING_HOURS)
        self.assertNotEqual(snap["engine_status"], EngineState.LIVE)
        self.assertNotEqual(snap["data_status"], "LIVE")

    def test_14_rest_snapshot_state_strictly_separate_from_ws_live(self) -> None:
        # Provider has no feed_token so WS doesn't start, REST returns quotes -> REST_SNAPSHOT only!
        prov = _MockBrokerProvider(
            feed_token="",
            rest_quotes={"NIFTY 50": {"ltp": 24450.0, "open": 24400.0, "high": 24500.0, "low": 24380.0, "percentChange": 0.2}},
        )
        rt, _, _, _ = self._build_runtime(provider=prov)
        snap = rt.authenticate_broker(verify_fresh_tick=True)
        self.assertEqual(snap["data_status"], "REST_SNAPSHOT")
        self.assertEqual(snap["signals"]["feed_source"], "REST_SNAPSHOT")
        self.assertIsNotNone(snap["signals"]["last_rest_snapshot_timestamp"])
        self.assertNotEqual(snap["engine_status"], EngineState.LIVE)
        self.assertNotEqual(snap["signals"]["market_data_delivery_status"], MarketDataDeliveryState.RECEIVING_TICKS)

        scan = rt.get_scan_payload()
        self.assertEqual(scan["data_status"], "REST_SNAPSHOT")
        self.assertEqual(scan["all_watchlist_stocks"], [])

    def test_15_malformed_and_truncated_binary_packets_handled_safely(self) -> None:
        rt, _, ctrl, health = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        tr.push_binary(b"\x02\x01short")  # Truncated packet
        tr.push_binary(b"\x63\x01" + b"\x00" * 60)  # Unknown mode 99
        _wait_until(lambda: health.rejected_packet_count >= 2, desc="2 malformed packets counted")

        snap = rt.get_health_payload()
        self.assertTrue(rt.ws_feed.is_running, "Worker thread must survive malformed packets cleanly")
        self.assertEqual(snap["data_status"], "UNAVAILABLE")
        self.assertGreaterEqual(snap["feed_diagnostics"]["decode_error_count"], 2)

    def test_16_indices_populate_independently_when_equity_universe_is_empty(self) -> None:
        prov = _MockBrokerProvider(stocks_fn=lambda: [])  # Equity scan yields empty list
        rt, _, ctrl, _ = self._build_runtime(provider=prov)
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        # Push WS ticks only for NIFTY 50 & BANK NIFTY; leave SENSEX & INDIA VIX missing
        exch_ms = self._ms()
        tr.push_binary(
            build_smartapi_binary_packet(
                token="99926000", ltp=24800.25, closed_price=24700.0, mode=MODE_QUOTE, exchange_timestamp_ms=exch_ms
            )
        )
        tr.push_binary(
            build_smartapi_binary_packet(
                token="99926009", ltp=52300.0, closed_price=52000.0, mode=MODE_QUOTE, exchange_timestamp_ms=exch_ms
            )
        )
        _wait_until(lambda: rt.health.valid_tick_count >= 2, desc="2 index ticks")

        scan = rt.get_scan_payload()
        self.assertEqual(scan["data_status"], "LIVE")
        self.assertEqual(scan["all_watchlist_stocks"], [])
        self.assertEqual(scan["empty_universe_reason"], "LIVE_EQUITY_CANDLE_FETCH_EMPTY")
        by_sym = {idx["symbol"]: idx for idx in scan["indices"]}
        self.assertAlmostEqual(by_sym["NIFTY 50"]["value"], 24800.25, places=2)
        self.assertAlmostEqual(by_sym["BANKNIFTY"]["value"], 52300.0, places=2)
        # Missing indices must report UNAVAILABLE (value=None), NEVER fabricated prices
        self.assertEqual(by_sym["FINNIFTY"]["data_status"], "UNAVAILABLE")
        self.assertIsNone(by_sym["FINNIFTY"]["value"])
        self.assertIn("FINNIFTY", scan["missing_instruments"])
        self.assertIn("INDIA VIX", scan["missing_instruments"])

        # /api/indices also reflects real index ticks + unavailable missing indices
        handler_cls = make_api_handler(rt)
        st, idx_payload = _dispatch_handler(handler_cls, "GET", "/api/indices")
        self.assertEqual(st, 200)
        idx_map = {x["symbol"]: x for x in idx_payload["indices"]}
        self.assertAlmostEqual(idx_map["NIFTY 50"]["value"], 24800.25, places=2)
        self.assertIsNone(idx_map["INDIA VIX"]["value"])

    def test_17_unexpected_home_mac_sleep_stops_and_invalidates_ws_session(self) -> None:
        rt, prov, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        tr.push_binary(
            build_smartapi_binary_packet(token="99926000", ltp=24555.0, mode=MODE_QUOTE, exchange_timestamp_ms=self._ms())
        )
        _wait_until(lambda: rt.get_health_payload()["engine_status"] == EngineState.LIVE, desc="LIVE before sleep")

        # Unexpected sleep: wall clock jumps +180s while monotonic jumps +1s
        self.clock.advance(wall_sec=180.0, mono_sec=1.0)
        snap = rt.get_health_payload()
        self.assertFalse(rt.ws_feed.is_running)
        self.assertEqual(snap["signals"]["transport_status"], TransportState.SOCKET_DISCONNECTED)
        self.assertNotEqual(snap["data_status"], "LIVE")
        self.assertEqual(prov.cached_quotes, {})
        self.assertTrue(any("HOME_SLEEP_DETECTED" in r for r in snap["failure_reasons"]))

    def test_18_clean_owner_shutdown_closes_ws_without_hang(self) -> None:
        rt, _, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        res = rt.request_owner_shutdown(reason="TEST_OWNER_STOP")
        self.assertEqual(res["status"], "SHUTTING_DOWN")
        _wait_until(lambda: not rt.ws_feed.is_running, desc="WS stopped")
        self.assertTrue(tr.closed)
        self.assertEqual(rt.get_health_payload()["signals"]["transport_status"], TransportState.SOCKET_DISCONNECTED)

    def test_19_health_scan_and_logs_redact_all_broker_secrets(self) -> None:
        rt, prov, ctrl, _ = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")
        tr.push_binary(
            build_smartapi_binary_packet(token="99926000", ltp=24500.0, mode=MODE_QUOTE, exchange_timestamp_ms=self._ms())
        )
        _wait_until(lambda: rt.get_health_payload()["engine_status"] == EngineState.LIVE, desc="LIVE")
        # Trigger an error containing a secret to ensure log + state redaction holds
        rt._on_ws_transport_state(TransportState.SOCKET_RECONNECTING, f"Err token={prov.feed_token} key={prov.api_key}", rt.ws_feed.active_generation)

        health_text = json.dumps(rt.get_health_payload())
        scan_text = json.dumps(rt.get_scan_payload())
        log_path = rt.state_dir / "feed_diagnostics.log"
        log_text = log_path.read_text(encoding="utf-8") if log_path.exists() else ""

        for secret in (prov.jwt_token, prov.feed_token, prov.api_key, prov.password, prov.totp_secret):
            self.assertNotIn(secret, health_text)
            self.assertNotIn(secret, scan_text)
            self.assertNotIn(secret, log_text)

    def test_20_battery_power_ws_live_and_health_responsive_during_blocked_scan(self) -> None:
        self.power_mode["batt"] = "Now drawing from 'Battery Power'\n -InternalBattery-0\t62%; discharging;"
        gate = threading.Event()
        entered = threading.Event()

        def _slow_stocks():
            entered.set()
            gate.wait(timeout=3.0)
            return []

        rt, _, ctrl, _ = self._build_runtime(provider=_MockBrokerProvider(stocks_fn=_slow_stocks))
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")
        tr.push_binary(
            build_smartapi_binary_packet(token="99926000", ltp=24500.0, mode=MODE_QUOTE, exchange_timestamp_ms=self._ms())
        )
        _wait_until(lambda: rt.get_health_payload()["engine_status"] == EngineState.LIVE, desc="LIVE on battery")

        snap = rt.get_health_payload()
        self.assertEqual(snap["power"]["power_source"], "BATTERY_POWER")
        self.assertEqual(snap["engine_status"], EngineState.LIVE)
        self.assertFalse(snap["order_execution_enabled"])
        self.assertTrue(any("BATTERY_POWER_WARNING" in w for w in snap["warnings"]))

        scan_thread = threading.Thread(target=rt.get_scan_payload, daemon=True)
        scan_thread.start()
        self.assertTrue(entered.wait(timeout=2.0))
        t0 = time.monotonic()
        mid_health = rt.get_health_payload()
        elapsed = time.monotonic() - t0
        gate.set()
        scan_thread.join(timeout=2.0)

        self.assertLess(elapsed, 0.5)
        self.assertEqual(mid_health["engine_status"], EngineState.LIVE)

    def test_21_freshness_cannot_be_sustained_by_ack_or_heartbeat_or_local_clock(self) -> None:
        rt, _, ctrl, health = self._build_runtime()
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        # 1. Connection & subscription ACKs alone cannot mark FRESH/LIVE
        self.assertEqual(health.compute_freshness()["market_data_freshness"], FreshnessState.UNAVAILABLE)
        self.assertNotEqual(rt.get_health_payload()["engine_status"], EngineState.LIVE)

        # 2. Heartbeat pongs alone cannot mark FRESH/LIVE
        tr.push_text("pong")
        _wait_until(lambda: health.last_heartbeat_pong_timestamp is not None, desc="pong recorded")
        self.assertEqual(health.compute_freshness()["market_data_freshness"], FreshnessState.UNAVAILABLE)

        # 3. Direct call without source="WEBSOCKET_V2" or without exchange_timestamp cannot mark FRESH/LIVE
        ok_rest = health.record_market_data_tick(tick_timestamp=self.clock.now_utc(), now_utc=self.clock.now_utc(), source="REST_SNAPSHOT")
        self.assertFalse(ok_rest)
        ok_no_exch = health.record_market_data_tick(
            tick_timestamp=self.clock.now_utc(), now_utc=self.clock.now_utc(), exchange_timestamp=None, source="WEBSOCKET_V2"
        )
        self.assertFalse(ok_no_exch)
        self.assertNotEqual(rt.get_health_payload()["engine_status"], EngineState.LIVE)

        # 4. Old/stale exchange timestamp (20s behind current trading clock) cannot mark FRESH/LIVE even if arrived now!
        stale_exch_ms = int((self.clock.now_utc() - timedelta(seconds=20)).timestamp() * 1000)
        tr.push_binary(
            build_smartapi_binary_packet(token="99926000", ltp=24500.0, mode=MODE_QUOTE, exchange_timestamp_ms=stale_exch_ms)
        )
        _wait_until(lambda: health.stale_exchange_tick_count >= 1, desc="stale exchange timestamp rejected")
        self.assertNotEqual(rt.get_health_payload()["engine_status"], EngineState.LIVE)


if __name__ == "__main__":
    unittest.main()
