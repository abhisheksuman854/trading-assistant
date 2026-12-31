"""Deterministic mocked-adapter tests for Lesson 11.6.70 dynamic symbol subscriptions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.app.core.symbol_subscription import (
    BrokerTokenResolver,
    SubscriptionLifecycleState,
    SymbolSubscriptionManager,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler


class _FakeClock:
    def __init__(self, initial: datetime) -> None:
        self.now = initial
        self.mono = 100.0

    def utc(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return self.mono


class _MockSubAdapter:
    def __init__(
        self,
        *,
        acknowledge: bool = False,
        reject: bool = False,
        rate_limited: bool = False,
        corr_seq_start: int = 1,
    ) -> None:
        self.acknowledge = acknowledge
        self.reject = reject
        self.rate_limited = rate_limited
        self._corr_seq = corr_seq_start
        self.subscribed_calls: List[Dict[str, Any]] = []
        self.unsubscribed_calls: List[Dict[str, Any]] = []

    def subscribe_quotes(
        self,
        symbols: Sequence[str],
        *,
        exchange: str = "NSE",
        resolved_tokens: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, Any]:
        self.subscribed_calls.append(
            {"symbols": list(symbols), "exchange": exchange, "tokens": dict(resolved_tokens or {})}
        )
        if self.rate_limited:
            return {"ok": False, "rate_limited": True, "reason": "MOCK_RATE_LIMIT"}
        if self.reject:
            return {"ok": False, "rejected": True, "reason": "MOCK_REJECTED"}
        corr_id = f"corr-{self._corr_seq}"
        self._corr_seq += 1
        return {
            "ok": True,
            "acknowledged": self.acknowledge,
            "rejected": False,
            "correlation_id": corr_id,
            "reason": "NO_FIRST_TICK_RECEIVED" if self.acknowledge else "AWAITING_BROKER_ACK",
        }

    def unsubscribe_quotes(
        self,
        symbols: Sequence[str],
        *,
        exchange: str = "NSE",
        resolved_tokens: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, Any]:
        self.unsubscribed_calls.append(
            {"symbols": list(symbols), "exchange": exchange, "tokens": dict(resolved_tokens or {})}
        )
        return {"ok": True, "unsubscribed": list(symbols)}


class TestSymbolSubscription(unittest.TestCase):
    def test_01_token_resolution_valid_missing_ambiguous_and_cross_broker_isolation(self) -> None:
        resolver = BrokerTokenResolver(
            broker_token_masters={
                "custom_ambig": {
                    "DUPA": {"symbol": "DUP", "token": "111", "exchange": "NSE"},
                    "DUPB": {"symbol": "DUP", "token": "222", "exchange": "NSE"},
                    "EXP": {"symbol": "EXP", "token": "333", "exchange": "NSE", "expired": True},
                    "SHR1": {"symbol": "SHR1", "token": "999", "exchange": "NSE"},
                    "SHR2": {"symbol": "SHR2", "token": "999", "exchange": "NSE"},
                }
            }
        )
        tcs = resolver.resolve(broker_id="angel_one", symbol="tcs", exchange="NSE")
        self.assertTrue(tcs.ok)
        self.assertEqual(tcs.symbol, "TCS")
        self.assertTrue(bool(tcs.token))

        # No cross-broker token assumption: Groww and Zerodha have no local master
        self.assertFalse(resolver.resolve(broker_id="groww", symbol="TCS", exchange="NSE").ok)
        self.assertFalse(resolver.resolve(broker_id="zerodha", symbol="TCS", exchange="NSE").ok)

        # Missing, ambiguous, expired, and shared-token rejections
        self.assertFalse(resolver.resolve(broker_id="angel_one", symbol="ZZZZNOTREAL", exchange="NSE").ok)
        amb = resolver.resolve(broker_id="custom_ambig", symbol="DUP", exchange="NSE")
        self.assertFalse(amb.ok)
        self.assertIn("AMBIGUOUS", str(amb.reason))
        exp = resolver.resolve(broker_id="custom_ambig", symbol="EXP", exchange="NSE")
        self.assertFalse(exp.ok)
        self.assertIn("EXPIRED", str(exp.reason))
        shr = resolver.resolve(broker_id="custom_ambig", symbol="SHR1", exchange="NSE")
        self.assertFalse(shr.ok)
        self.assertIn("AMBIGUOUS_SHARED_TOKEN", str(shr.reason))

    def test_02_broker_selection_capability_and_auth_guards(self) -> None:
        mgr = SymbolSubscriptionManager()
        r_none = mgr.request_subscriptions(
            selected_broker=None,
            authenticated=False,
            capability_supported=False,
            ws_connected=False,
            symbols=["TCS"],
        )
        self.assertFalse(r_none["ok"])
        self.assertEqual(r_none["reason"], "NO_BROKER_SELECTED")
        self.assertFalse(r_none["cross_broker_fallback_used"])
        self.assertFalse(r_none["order_execution_enabled"])

        r_auth = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=False,
            capability_supported=True,
            ws_connected=False,
            symbols=["TCS"],
        )
        self.assertFalse(r_auth["ok"])
        self.assertEqual(r_auth["state"], SubscriptionLifecycleState.AUTHENTICATION_REQUIRED.value)

        r_cap = mgr.request_subscriptions(
            selected_broker="groww",
            authenticated=True,
            capability_supported=False,
            ws_connected=False,
            symbols=["TCS"],
        )
        self.assertFalse(r_cap["ok"])
        self.assertEqual(r_cap["state"], SubscriptionLifecycleState.CAPABILITY_UNAVAILABLE.value)

    def test_03_deduplication_queue_capacity_broker_limit_and_rate_limit(self) -> None:
        clk = _FakeClock(datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc))
        mgr = SymbolSubscriptionManager(
            max_queue_size=2,
            broker_limits={"angel_one": 2},
            rate_limit_max_requests=3,
            rate_limit_window_seconds=10.0,
            clock=clk.utc,
            mono_clock=clk.monotonic,
        )
        adapter = _MockSubAdapter(acknowledge=True)

        r1 = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["TCS", "TCS"],
            adapter=adapter,
        )
        self.assertTrue(r1["ok"])
        self.assertEqual(len(adapter.subscribed_calls), 1)
        self.assertEqual(adapter.subscribed_calls[0]["symbols"], ["TCS"])
        self.assertTrue(r1["results"][1].get("deduplicated"))

        # Second distinct symbol fills capacity=2
        r2 = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["INFY"],
            adapter=adapter,
        )
        self.assertTrue(r2["ok"])

        # Third distinct symbol exceeds queue capacity
        r3 = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["RELIANCE"],
            adapter=adapter,
        )
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["results"][0]["state"], SubscriptionLifecycleState.SUBSCRIPTION_REJECTED.value)
        self.assertIn("QUEUE_CAPACITY_EXCEEDED", r3["results"][0]["reason"])

        # Fourth call in same 10s window hits rate limit (max=3)
        r4 = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["MARUTI"],
            adapter=adapter,
        )
        self.assertFalse(r4["ok"])
        self.assertEqual(r4["state"], SubscriptionLifecycleState.RATE_LIMITED.value)

        # Broker limit test with larger queue capacity
        mgr_lim = SymbolSubscriptionManager(
            max_queue_size=10,
            broker_limits={"angel_one": 1},
            clock=clk.utc,
            mono_clock=clk.monotonic,
        )
        mgr_lim.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["TCS"],
            adapter=adapter,
        )
        lim_res = mgr_lim.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["INFY"],
            adapter=adapter,
        )
        self.assertEqual(lim_res["results"][0]["reason"], "SUBSCRIPTION_LIMIT_REACHED")

    def test_04_ack_first_tick_stale_heartbeat_duplicate_and_out_of_order(self) -> None:
        t0 = datetime(2026, 12, 31, 4, 30, 0, tzinfo=timezone.utc)  # 10:00 IST
        clk = _FakeClock(t0)
        mgr = SymbolSubscriptionManager(freshness_ttl_seconds=15.0, clock=clk.utc, mono_clock=clk.monotonic)
        adapter = _MockSubAdapter(acknowledge=False)

        req = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["TCS"],
            adapter=adapter,
        )
        self.assertEqual(req["results"][0]["state"], SubscriptionLifecycleState.SUBSCRIPTION_PENDING.value)

        # Ack moves to WAITING_FOR_FIRST_TICK, NOT LIVE_DATA_READY
        mgr.mark_acknowledged(broker_id="angel_one", symbols=["TCS"])
        rec = mgr.get_record(broker_id="angel_one", symbol="TCS")
        assert rec is not None
        self.assertEqual(rec.state, SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK)

        # Heartbeat never establishes readiness
        hb = mgr.record_observation(
            broker_id="angel_one",
            symbol="TCS",
            price=4100.0,
            exchange_timestamp=t0,
            is_heartbeat=True,
            market_session="REGULAR_MARKET_HOURS",
        )
        assert hb is not None
        self.assertEqual(hb["state"], SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK.value)
        self.assertFalse(hb["live_ready"])

        # Index tick never establishes equity readiness
        idx = mgr.record_observation(
            broker_id="angel_one",
            symbol="TCS",
            price=25000.0,
            exchange_timestamp=t0,
            is_index_tick=True,
            market_session="REGULAR_MARKET_HOURS",
        )
        assert idx is not None
        self.assertFalse(idx["live_ready"])

        # Invalid exchange timestamp rejected
        bad_ts = mgr.record_observation(
            broker_id="angel_one",
            symbol="TCS",
            price=4100.0,
            exchange_timestamp=None,
            market_session="REGULAR_MARKET_HOURS",
        )
        assert bad_ts is not None
        self.assertFalse(bad_ts["live_ready"])

        # Valid fresh first tick -> LIVE_DATA_READY
        good = mgr.record_observation(
            broker_id="angel_one",
            symbol="TCS",
            price=4125.5,
            exchange_timestamp=t0,
            sequence_number=10,
            market_session="REGULAR_MARKET_HOURS",
        )
        assert good is not None
        self.assertEqual(good["state"], SubscriptionLifecycleState.LIVE_DATA_READY.value)
        self.assertTrue(good["live_ready"])

        # Duplicate tick rejected
        dup = mgr.record_observation(
            broker_id="angel_one",
            symbol="TCS",
            price=4125.5,
            exchange_timestamp=t0,
            sequence_number=10,
            market_session="REGULAR_MARKET_HOURS",
        )
        assert dup is not None
        self.assertEqual(dup["state"], SubscriptionLifecycleState.LIVE_DATA_STALE.value)
        self.assertEqual(dup["reason"], "DUPLICATE_TICK_IGNORED")

        # Out-of-order tick rejected
        ooo = mgr.record_observation(
            broker_id="angel_one",
            symbol="TCS",
            price=4120.0,
            exchange_timestamp=t0 - timedelta(seconds=5),
            sequence_number=9,
            market_session="REGULAR_MARKET_HOURS",
        )
        assert ooo is not None
        self.assertEqual(ooo["reason"], "OUT_OF_ORDER_TICK_REJECTED")

        # Stale after >15s
        clk.now = t0 + timedelta(seconds=20)
        snap = mgr.snapshot(selected_broker="angel_one", market_session="REGULAR_MARKET_HOURS")
        self.assertEqual(snap["subscriptions"][0]["state"], SubscriptionLifecycleState.LIVE_DATA_STALE.value)
        self.assertFalse(snap["subscriptions"][0]["live_ready"])

    def test_05_reconnect_restoration_and_unsubscription(self) -> None:
        t0 = datetime(2026, 12, 31, 4, 30, 0, tzinfo=timezone.utc)
        clk = _FakeClock(t0)
        mgr = SymbolSubscriptionManager(clock=clk.utc, mono_clock=clk.monotonic)
        adapter = _MockSubAdapter(acknowledge=True)

        mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["TCS", "INFY"],
            adapter=adapter,
        )
        mgr.on_connection_lost(broker_id="angel_one")
        lost = mgr.get_record(broker_id="angel_one", symbol="TCS")
        assert lost is not None
        self.assertEqual(lost.state, SubscriptionLifecycleState.CONNECTION_LOST)

        restored = mgr.restore_on_reconnect(broker_id="angel_one", adapter=adapter)
        self.assertEqual(set(restored["restored"]), {"TCS", "INFY"})
        self.assertFalse(restored["cross_broker_fallback_used"])

        unsub = mgr.unsubscribe_symbols(selected_broker="angel_one", symbols=["TCS"], adapter=adapter)
        self.assertEqual(unsub["unsubscribed"], ["TCS"])
        self.assertIsNone(mgr.get_record(broker_id="angel_one", symbol="TCS"))
        self.assertEqual(len(adapter.unsubscribed_calls), 1)

    def test_06_api_endpoints_no_auto_subscribe_and_frontend_syntax(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rt = TradeLensAppRuntime(
                environ={"TRADELENS_OWNER_SECRET": "test-owner-secret-123"},
                state_dir=Path(tmpdir),
            )
            # No automatic subscription on startup/page load
            init_sub = rt.get_symbol_subscriptions_payload()
            self.assertEqual(init_sub["total_tracked"], 0)
            self.assertFalse(init_sub["auto_subscribe_enabled"])
            self.assertFalse(init_sub["order_execution_enabled"])

            srv = ThreadingHTTPServer(("127.0.0.1", 0), make_api_handler(rt))
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                req_get = Request(
                    f"http://127.0.0.1:{port}/api/brokers/subscriptions",
                    headers={"X-TradeLens-Owner-Secret": "test-owner-secret-123"},
                )
                with urlopen(req_get, timeout=10) as r:
                    body = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(body["total_tracked"], 0)
                    self.assertFalse(body["order_execution_enabled"])

                # Unauthenticated owner request rejected with 401
                req_no_auth = Request(
                    f"http://127.0.0.1:{port}/api/brokers/subscriptions",
                    data=json.dumps({"symbols": ["TCS"], "exchange": "NSE"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(req_no_auth, timeout=10)
                self.assertEqual(ctx.exception.code, 401)

                # Authorized owner request with no broker selected -> NO_BROKER_SELECTED (no silent selection)
                req_auth = Request(
                    f"http://127.0.0.1:{port}/api/brokers/subscriptions",
                    data=json.dumps({"symbols": ["TCS"], "exchange": "NSE"}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-TradeLens-Owner-Secret": "test-owner-secret-123",
                    },
                    method="POST",
                )
                with urlopen(req_auth, timeout=10) as r:
                    sub_res = json.loads(r.read().decode("utf-8"))
                    self.assertFalse(sub_res["ok"])
                    self.assertEqual(sub_res["reason"], "NO_BROKER_SELECTED")
                    self.assertFalse(sub_res["cross_broker_fallback_used"])
                    self.assertFalse(sub_res["order_execution_enabled"])

                with urlopen(f"http://127.0.0.1:{port}/api/brokers/symbol-coverage", timeout=10) as r:
                    cov = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(cov["summary"]["total"], 5)
                    self.assertEqual(cov["summary"]["live_ready"], 0)
            finally:
                srv.shutdown()
                srv.server_close()

        env = dict(os.environ)
        env["PATH"] = f"/opt/homebrew/bin:{env.get('PATH', '')}"
        js_file = Path(__file__).resolve().parents[2] / "frontend" / "assets" / "features" / "broker_status.js"
        chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, env=env, check=False)
        self.assertEqual(chk.returncode, 0, f"JS syntax error in broker_status.js: {chk.stderr}")

    def test_07_correlation_id_mapping_concurrent_batches_and_cleanup(self) -> None:
        t0 = datetime(2026, 12, 31, 4, 30, 0, tzinfo=timezone.utc)
        clk = _FakeClock(t0)
        mgr = SymbolSubscriptionManager(clock=clk.utc, mono_clock=clk.monotonic)
        adapter = _MockSubAdapter(acknowledge=False)

        b1 = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["TCS"],
            adapter=adapter,
        )
        b2 = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["INFY"],
            adapter=adapter,
        )
        c1 = b1["results"][0]["correlation_id"]
        c2 = b2["results"][0]["correlation_id"]
        self.assertNotEqual(c1, c2)

        # Unknown correlation ID is ignored
        self.assertEqual(mgr.handle_correlation_ack(broker_id="angel_one", correlation_id="unknown-cid", ok=True), [])

        # Ack batch 2 ONLY -> INFY moves to WAITING_FOR_FIRST_TICK, TCS stays SUBSCRIPTION_PENDING
        acked2 = mgr.handle_correlation_ack(broker_id="angel_one", correlation_id=c2, ok=True)
        self.assertEqual(acked2, ["INFY"])
        self.assertEqual(mgr.get_record(broker_id="angel_one", symbol="INFY").state, SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK)
        self.assertEqual(mgr.get_record(broker_id="angel_one", symbol="TCS").state, SubscriptionLifecycleState.SUBSCRIPTION_PENDING)

        # Duplicate ack for batch 2 is ignored
        self.assertEqual(mgr.handle_correlation_ack(broker_id="angel_one", correlation_id=c2, ok=True), [])

        # Reject batch 1 ONLY -> TCS moves to SUBSCRIPTION_REJECTED
        rej1 = mgr.handle_correlation_ack(broker_id="angel_one", correlation_id=c1, ok=False, reason="REJECTED_BY_WS")
        self.assertEqual(rej1, ["TCS"])
        self.assertEqual(mgr.get_record(broker_id="angel_one", symbol="TCS").state, SubscriptionLifecycleState.SUBSCRIPTION_REJECTED)
        self.assertEqual(mgr.get_record(broker_id="angel_one", symbol="INFY").state, SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK)

        # Timeout cleanup removes stale pending batch
        b3 = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["MARUTI"],
            adapter=adapter,
        )
        c3 = b3["results"][0]["correlation_id"]
        clk.mono += 35.0
        self.assertEqual(mgr.handle_correlation_ack(broker_id="angel_one", correlation_id=c3, ok=True), [])

    def test_08_baseline_limit_accounting_and_baseline_safe_unsubscribe(self) -> None:
        clk = _FakeClock(datetime(2026, 12, 31, 4, 30, 0, tzinfo=timezone.utc))
        mgr = SymbolSubscriptionManager(
            max_queue_size=20,
            broker_limits={"angel_one": 3},
            clock=clk.utc,
            mono_clock=clk.monotonic,
        )
        adapter = _MockSubAdapter(acknowledge=False)
        # Baseline already has 2 tokens ("11536" = TCS, "99926000" = NIFTY 50)
        baseline = ["11536", "99926000"]

        # Requesting TCS (already in baseline) does NOT double-count -> occupied remains 2 <= 3
        r_tcs = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["TCS"],
            adapter=adapter,
            baseline_tokens=baseline,
        )
        self.assertTrue(r_tcs["ok"])

        # Requesting INFY (new token) brings occupied to 3 == limit -> allowed
        r_infy = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["INFY"],
            adapter=adapter,
            baseline_tokens=baseline,
        )
        self.assertTrue(r_infy["ok"])

        # Requesting MARUTI (new token) would exceed limit 3 -> rejected with SUBSCRIPTION_LIMIT_REACHED
        r_maruti = mgr.request_subscriptions(
            selected_broker="angel_one",
            authenticated=True,
            capability_supported=True,
            ws_connected=True,
            symbols=["MARUTI"],
            adapter=adapter,
            baseline_tokens=baseline,
        )
        self.assertFalse(r_maruti["ok"])
        self.assertEqual(r_maruti["results"][0]["reason"], "SUBSCRIPTION_LIMIT_REACHED")

        # Unsubscribing TCS (baseline token) removes dynamic record but does NOT call adapter unsubscribe
        unsub_tcs = mgr.unsubscribe_symbols(
            selected_broker="angel_one",
            symbols=["TCS"],
            adapter=adapter,
            baseline_tokens=baseline,
        )
        self.assertEqual(unsub_tcs["unsubscribed"], ["TCS"])
        self.assertEqual(unsub_tcs["preserved_baseline"], ["TCS"])
        self.assertEqual(len(adapter.unsubscribed_calls), 0)

        # Repeated unsubscribe is idempotent
        unsub_again = mgr.unsubscribe_symbols(
            selected_broker="angel_one",
            symbols=["TCS"],
            adapter=adapter,
            baseline_tokens=baseline,
        )
        self.assertTrue(unsub_again["ok"])
        self.assertEqual(unsub_again["unsubscribed"], [])

        # Unsubscribing INFY (non-baseline) calls adapter unsubscribe
        unsub_infy = mgr.unsubscribe_symbols(
            selected_broker="angel_one",
            symbols=["INFY"],
            adapter=adapter,
            baseline_tokens=baseline,
        )
        self.assertEqual(unsub_infy["unsubscribed"], ["INFY"])
        self.assertEqual(len(adapter.unsubscribed_calls), 1)
        self.assertEqual(adapter.unsubscribed_calls[0]["symbols"], ["INFY"])

    def test_09_angel_one_ws_baseline_protected_unsubscribe(self) -> None:
        from backend.app.data.angel_one_ws import AngelOneSmartWebSocketFeed, EXCHANGE_NSE_CM

        sent: List[str] = []

        class _FakeConn:
            def send_text(self, text: str) -> None:
                sent.append(text)

            def close(self) -> None:
                pass

        feed = AngelOneSmartWebSocketFeed(
            on_transport_state=lambda *a: None,
            on_subscription_state=lambda *a: None,
            on_tick=lambda *a: None,
        )
        feed._running = True
        feed._active_conn = _FakeConn()
        feed._connection_gen = 1
        feed._token_list = [{"exchangeType": EXCHANGE_NSE_CM, "tokens": ["99926000", "11536"]}]
        feed._baseline_tokens = {(EXCHANGE_NSE_CM, "99926000"), (EXCHANGE_NSE_CM, "11536")}

        sub_res = feed.subscribe_tokens(["1594"])
        self.assertEqual(sub_res["added"], 1)
        self.assertTrue(bool(sub_res["correlation_id"]))

        # Attempt to unsubscribe baseline token 11536 + dynamic token 1594 -> only 1594 removed
        removed_count = feed.unsubscribe_tokens(["11536", "1594"])
        self.assertEqual(removed_count, 1)
        remaining = feed._token_list[0]["tokens"]
        self.assertIn("99926000", remaining)
        self.assertIn("11536", remaining)
        self.assertNotIn("1594", remaining)

    def test_10_preference_change_syncs_symbol_coverage_and_handles_races(self) -> None:
        js_path = Path(__file__).resolve().parents[2] / "frontend" / "assets" / "features" / "broker_status.js"
        js_src = js_path.read_text(encoding="utf-8")
        # Strip ES module import/export keywords so Node can run createBrokerStatusController in isolation.
        stripped = (
            js_src
            .replace("import { apiFetch } from '/assets/core/api.js';", "")
            .replace("export function formatCandleReadinessSummary", "function formatCandleReadinessSummary")
            .replace("export function deriveProviderActionState", "function deriveProviderActionState")
            .replace("export function createBrokerStatusController", "function createBrokerStatusController")
        )

        node_script = f"""
const assert = require('assert');
const elements = new Map();
function makeEl(id) {{
  const el = {{
    id,
    textContent: '',
    innerHTML: '',
    value: '',
    className: '',
    hidden: false,
    classList: {{ add() {{}}, remove() {{}}, toggle() {{}} }},
    addEventListener() {{}},
    querySelectorAll() {{ return []; }},
  }};
  elements.set(id, el);
  return el;
}}
for (const id of [
  'brokersMarketDataSelect', 'brokersReadinessBadge', 'brokersReadinessMessage',
  'brokersReadinessMeta', 'brokersHistoricalFallbackLine', 'brokersSymbolCoverageSummary',
  'brokersSymbolCoverageBody', 'brokersStatusBanner', 'brokersCardsGrid',
  'brokersPreferencesGrid', 'brokersPreferencesFeedback', 'brokersLastRefreshed',
  'brokersOrderExecBadge', 'brokersCandleReadiness'
]) makeEl(id);

const document = {{
  getElementById: (id) => elements.get(id) || null,
}};

const calls = [];
let nextPrefMode = 'ok';
let nextCovMode = 'ok';
let deferredResolvers = [];

function statusPayload(brokerId) {{
  return {{
    order_execution_enabled: false,
    read_only: true,
    evaluated_at_utc: '2026-12-31T10:45:00Z',
    preferences: {{ market_data: brokerId }},
    providers: [
      {{ provider_id: 'angel_one', display_name: 'Angel One SmartAPI', authenticated: true, connection_state: 'CONNECTED', capabilities: {{ live_quotes: 'SUPPORTED' }} }},
      {{ provider_id: 'groww', display_name: 'Groww', authenticated: false, connection_state: 'AUTH_REQUIRED', capabilities: {{ live_quotes: 'NOT_CONFIGURED' }} }},
    ],
    market_data_routing: {{
      status: {{
        selected_broker: brokerId,
        selected_broker_display: brokerId === 'angel_one' ? 'Angel One SmartAPI' : (brokerId || 'None selected'),
        authenticated: brokerId === 'angel_one',
        live_data_readiness: brokerId === 'angel_one' ? 'LIVE_DATA_READY' : 'NO_BROKER_SELECTED',
        historical_fallback: {{ source: 'PUBLIC_NSE_EOD', archive_source: 'candidate_34', exchange_session_date: '2026-12-28' }},
      }},
      capability_matrix: {{}},
    }},
  }};
}}

function covPayload(brokerId, liveReadyCount) {{
  return {{
    selected_broker: brokerId,
    summary: {{ total: 1, live_ready: liveReadyCount, waiting: 0, unsupported: 0, auth_required: 0, stale_or_unavailable: 1 - liveReadyCount }},
    symbols: [{{
      symbol: 'NIFTY 50',
      coverage_state: liveReadyCount ? 'LIVE_DATA_READY' : 'LIVE_DATA_UNAVAILABLE',
      last_observation_timestamp: liveReadyCount ? '2026-12-31T10:45:00Z' : null,
      unavailable_reason: liveReadyCount ? null : 'NO_BROKER_SELECTED',
      live_ready: Boolean(liveReadyCount),
      subscription_lifecycle_state: 'NOT_REQUESTED',
      user_requested: false,
    }}],
  }};
}}

async function apiFetch(url, opts = {{}}) {{
  const method = (opts.method || 'GET').toUpperCase();
  calls.push({{ url, method, body: opts.body ? JSON.parse(opts.body) : null }});
  assert(!url.includes('/api/brokers/subscriptions'), 'Must not call subscriptions endpoint');

  if (url === '/api/brokers/preferences' && method === 'POST') {{
    const reqBroker = JSON.parse(opts.body).provider_id;
    if (nextPrefMode === 'fail') {{
      return {{ ok: false, status: 400, json: async () => ({{ error: 'BAD_PREF' }}) }};
    }}
    if (nextPrefMode === 'defer') {{
      return await new Promise((resolve) => {{
        deferredResolvers.push(() => resolve({{ ok: true, status: 200, json: async () => statusPayload(reqBroker) }}));
      }});
    }}
    return {{ ok: true, status: 200, json: async () => statusPayload(reqBroker) }};
  }}

  if (url === '/api/brokers/symbol-coverage' && method === 'GET') {{
    if (nextCovMode === 'fail') {{
      return {{ ok: false, status: 500, json: async () => ({{ error: 'COV_FAIL' }}) }};
    }}
    if (nextCovMode === 'defer_groww_then_angel') {{
      if (calls.filter((c) => c.url === '/api/brokers/symbol-coverage').length === 1) {{
        return await new Promise((resolve) => {{
          deferredResolvers.push(() => resolve({{ ok: true, status: 200, json: async () => covPayload('groww', 0) }}));
        }});
      }}
      return {{ ok: true, status: 200, json: async () => covPayload('angel_one', 1) }};
    }}
    return {{ ok: true, status: 200, json: async () => covPayload('angel_one', 1) }};
  }}
  throw new Error('Unexpected fetch: ' + url);
}}

{stripped}

(async () => {{
  const ctrl = createBrokerStatusController({{ getOwnerAuthState: () => ({{ status: 'authorized' }}) }});

  // 1 & 2. Successful preference change triggers symbol-coverage GET AFTER preference POST
  await ctrl.handlePreferenceChange('market_data', 'angel_one');
  assert.strictEqual(calls.length, 2);
  assert.strictEqual(calls[0].url, '/api/brokers/preferences');
  assert.strictEqual(calls[1].url, '/api/brokers/symbol-coverage');
  assert(elements.get('brokersSymbolCoverageSummary').textContent.includes('Fresh Live: 1'));
  assert(elements.get('brokersSymbolCoverageBody').innerHTML.includes('LIVE_DATA_READY'));

  // 3. Failed preference update preserves selection and does NOT trigger symbol-coverage GET
  calls.length = 0;
  nextPrefMode = 'fail';
  await ctrl.handlePreferenceChange('market_data', 'groww');
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(ctrl.state.lastSuccessPayload.preferences.market_data, 'angel_one');

  // 4. Failed coverage refresh preserves confirmed broker selection and shows coverage error
  calls.length = 0;
  nextPrefMode = 'ok';
  nextCovMode = 'fail';
  await ctrl.handlePreferenceChange('market_data', 'groww');
  assert.strictEqual(ctrl.state.lastSuccessPayload.preferences.market_data, 'groww');
  assert(elements.get('brokersSymbolCoverageSummary').textContent.includes('Coverage refresh failed'));
  assert(elements.get('brokersSymbolCoverageBody').innerHTML.includes('Unable to refresh symbol coverage'));

  // 5. Race condition: older coverage response cannot overwrite newer selection's coverage
  calls.length = 0;
  deferredResolvers = [];
  nextPrefMode = 'ok';
  nextCovMode = 'defer_groww_then_angel';
  const p1 = ctrl.handlePreferenceChange('market_data', 'groww');
  await new Promise((r) => setTimeout(r, 10));
  const p2 = ctrl.handlePreferenceChange('market_data', 'angel_one');
  await p2;
  // Now resolve the older groww coverage request late
  while (deferredResolvers.length) deferredResolvers.shift()();
  await p1;
  assert(elements.get('brokersSymbolCoverageSummary').textContent.includes('Fresh Live: 1'));
  assert(elements.get('brokersSymbolCoverageBody').innerHTML.includes('LIVE_DATA_READY'));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        env = dict(os.environ)
        env["PATH"] = f"/opt/homebrew/bin:{env.get('PATH', '')}"
        res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, env=env, check=False)
        self.assertEqual(res.returncode, 0, f"Frontend preference-coverage sync test failed: {res.stderr}\n{res.stdout}")
