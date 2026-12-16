"""Regression tests for post-market data presentation, WS fixes, and Chart Study OHLCV foundation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.data.angel_one_ws import EXCHANGE_NSE_CM, MODE_QUOTE, build_smartapi_binary_packet
from app.data.chart_ohlcv_service import (
    ChartOHLCVService,
    OHLCVBar,
    aggregate_ohlcv_bars,
    compute_chart_studies,
)
from app.data.session_clock import IST_ZONE
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.app.runtime.health_and_safety import (
    EngineState,
    FreshnessState,
    MarketDataDeliveryState,
    RuntimeHealthCoordinator,
    SubscriptionState,
)
from backend.app.runtime.power_policy import PowerAndSleepMonitor
from backend.app.runtime.security import RemoteAccessManager
from backend.tests.test_angel_one_ws_feed import _FakeWSController, _MockBrokerProvider, _MockClock, _wait_until
from backend.tests.test_health_probe_starvation_regression import _dispatch_handler


def _make_sample_1m_bars(
    *,
    session_date: str = "2026-12-15",
    count: int = 60,
    start_hh: int = 9,
    start_mm: int = 15,
    symbol: str = "RELIANCE",
    is_index: bool = False,
    data_source: str = "ANGEL_ONE_HISTORICAL",
    skip_indices: Optional[set[int]] = None,
) -> list[OHLCVBar]:
    skip = skip_indices or set()
    base_dt = datetime.strptime(f"{session_date} {start_hh:02d}:{start_mm:02d}:00", "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=IST_ZONE
    )
    bars: list[OHLCVBar] = []
    px = 2900.0
    for i in range(count):
        if i in skip:
            px += 1.5
            continue
        st = base_dt + timedelta(minutes=i)
        en = st + timedelta(minutes=1)
        o = round(px, 2)
        c = round(px + (2.0 if i % 2 == 0 else -1.0), 2)
        h = round(max(o, c) + 1.5, 2)
        l = round(min(o, c) - 1.2, 2)
        bars.append(
            OHLCVBar(
                timestamp=st.isoformat(),
                end_time=en.isoformat(),
                open=o,
                high=h,
                low=l,
                close=c,
                volume=None if is_index else (1000 + i * 50),
                instrument_identity=symbol,
                exchange="NSE",
                timeframe="1m",
                data_source=data_source,
                session_date=session_date,
                data_completeness_status="COMPLETE",
                is_closed=True,
                is_session_open=(st.hour == 9 and st.minute == 15),
                is_session_close=False,
            )
        )
        px = c
    return bars


class TestPostMarketAndChartStudyFoundation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _build_runtime(
        self,
        *,
        clock: _MockClock,
        provider: Optional[_MockBrokerProvider] = None,
        state_dir: Optional[Path] = None,
    ):
        prov = provider or _MockBrokerProvider()
        ctrl = _FakeWSController()
        sdir = state_dir or (self.tmp_path / "state")
        sdir.mkdir(parents=True, exist_ok=True)
        hist_dir = self.tmp_path / "historical"
        hist_dir.mkdir(parents=True, exist_ok=True)
        ledger = self.tmp_path / "ledger.json"
        if not ledger.exists():
            ledger.write_text(json.dumps({"initial_capital": 50000.0, "trades": []}), encoding="utf-8")

        health = RuntimeHealthCoordinator(freshness_ttl_seconds=15.0, clock=clock.now_utc)
        health.mark_vpn_status(False, "Tailscale disabled in test.")
        power = PowerAndSleepMonitor(
            sdir / "heartbeat.json",
            wall_clock=clock.now_utc,
            mono_clock=clock.now_mono,
            cmd_runner=lambda c: (0, "Now drawing from 'AC Power'\n -InternalBattery-0\t95%; charged;", "")
            if c == ["pmset", "-g", "batt"]
            else (0, "Mac15,6\n", ""),
        )
        mgr = RemoteAccessManager(
            state_path=sdir / "remote_auth.json",
            owner_secret="OwnerPass!2026",
            remote_mode_enabled=False,
        )
        rt = TradeLensAppRuntime(
            state_dir=sdir,
            provider=prov,
            remote_access=mgr,
            health_coordinator=health,
            power_monitor=power,
            ledger_path=ledger,
            historical_dir=hist_dir,
            allow_sample_fallback=False,
            freshness_ttl_seconds=15.0,
            ws_transport_factory=ctrl.factory,
            ws_clock=clock.now_utc,
            ws_mono_clock=clock.now_mono,
            environ={
                "ANGEL_API_KEY": "api_dummy_secret_key",
                "ANGEL_CLIENT_CODE": "AAAM0000",
                "ANGEL_PASSWORD": "pass_dummy_secret_pw",
                "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP",
            },
        )
        rt.ws_feed._heartbeat_interval_sec = 0.08
        rt.ws_feed._reconnect_base_sec = 0.05
        rt.ws_feed._reconnect_max_sec = 0.2
        self.addCleanup(lambda: rt.ws_feed.stop(reason="TEST_CLEANUP"))
        return rt, prov, ctrl, health

    def test_01_02_03_04_post_market_index_visibility_prev_close_and_unavailable(self) -> None:
        # 2026-12-16 07:05 IST == 01:35 UTC (before 09:15 IST NSE market open)
        off_hours_clock = _MockClock(datetime(2026, 12, 16, 1, 35, 0, tzinfo=timezone.utc))
        rt, prov, ctrl, _ = self._build_runtime(clock=off_hours_clock)
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        exch_ms = int(off_hours_clock.now_utc().timestamp() * 1000)
        # NIFTY 50 has official previous close (closed_price=24600); BANKNIFTY has closed_price=0 (unavailable prev close)
        tr.push_binary(
            build_smartapi_binary_packet(
                token="99926000",
                ltp=24800.50,
                closed_price=24600.0,
                exchange_type=EXCHANGE_NSE_CM,
                mode=MODE_QUOTE,
                exchange_timestamp_ms=exch_ms,
            )
        )
        tr.push_binary(
            build_smartapi_binary_packet(
                token="99926009",
                ltp=52125.0,
                closed_price=0.0,
                exchange_type=EXCHANGE_NSE_CM,
                mode=MODE_QUOTE,
                exchange_timestamp_ms=exch_ms,
            )
        )
        _wait_until(lambda: "BANKNIFTY" in prov.cached_quotes, desc="post-market ticks cached")

        scan = rt.get_scan_payload()
        self.assertNotEqual(scan["engine_status"], EngineState.LIVE)
        self.assertNotEqual(scan["data_status"], "LIVE")

        by_sym = {x["symbol"]: x for x in scan["indices"]}
        # 1 & 2: Valid last-known price visible outside hours, NEVER labeled LIVE
        nifty = by_sym["NIFTY 50"]
        self.assertAlmostEqual(nifty["value"], 24800.50, places=2)
        self.assertEqual(nifty["presentation_status"], "LAST_RECEIVED")
        self.assertEqual(nifty["data_status"], "LAST_RECEIVED")
        self.assertFalse(nifty["is_live"])
        self.assertEqual(nifty["market_session_status"], "MARKET_CLOSED")
        self.assertIsNotNone(nifty["source_timestamp"])

        # 3: Official previous close cleanly distinguished from LTP
        self.assertAlmostEqual(nifty["previous_close"], 24600.0, places=2)
        self.assertAlmostEqual(nifty["change_pts"], 200.50, places=2)
        self.assertAlmostEqual(nifty["change_pct"], 0.82, places=2)

        bn = by_sym["BANKNIFTY"]
        self.assertAlmostEqual(bn["value"], 52125.0, places=2)
        self.assertIsNone(bn["previous_close"])
        self.assertIsNone(bn["change_pts"])
        self.assertIsNone(bn["change_pct"])

        # 4: Missing indices remain UNAVAILABLE without ₹0 fabrication
        vix = by_sym["INDIA VIX"]
        self.assertEqual(vix["data_status"], "UNAVAILABLE")
        self.assertIsNone(vix["value"])

    def test_05_06_first_connection_no_replaced_reason_and_genuine_replace_preserves_reason(self) -> None:
        clock = _MockClock(datetime(2026, 12, 16, 1, 35, 0, tzinfo=timezone.utc))
        rt, prov, ctrl, _ = self._build_runtime(clock=clock)
        rt.authenticate_broker(verify_fresh_tick=True)
        ctrl.wait_connected(1)

        # 5: First connection must NOT report REPLACED_BY_NEW_SESSION
        diag1 = rt.ws_feed.get_diagnostics()
        self.assertIsNone(diag1["last_disconnect_reason"])

        # 6: Genuine active socket replacement records REPLACED_BY_NEW_SESSION
        prov._mock_jwt = "jwt_new_2"
        prov._mock_feed = "feed_new_2"
        rt.authenticate_broker(verify_fresh_tick=True)
        ctrl.wait_connected(2)
        diag2 = rt.ws_feed.get_diagnostics()
        self.assertEqual(diag2["last_disconnect_reason"], "REPLACED_BY_NEW_SESSION")

    def test_07_outside_hours_universe_diagnostics_report_outside_trading_hours(self) -> None:
        off_hours_clock = _MockClock(datetime(2026, 12, 16, 1, 35, 0, tzinfo=timezone.utc))
        rt, _, ctrl, _ = self._build_runtime(clock=off_hours_clock)
        rt.authenticate_broker(verify_fresh_tick=True)
        ctrl.wait_connected(1)

        scan = rt.get_scan_payload()
        self.assertEqual(scan["empty_universe_reason"], MarketDataDeliveryState.OUTSIDE_TRADING_HOURS)
        self.assertNotIn("UNIVERSE_SKIPPED_NOT_LIVE:UNAVAILABLE", str(scan["empty_universe_reason"]))

    def test_08_12_historical_charts_accessible_offline_after_close_without_refreshing_live(self) -> None:
        off_hours_clock = _MockClock(datetime(2026, 12, 16, 1, 35, 0, tzinfo=timezone.utc))
        rt, _, _, health = self._build_runtime(clock=off_hours_clock)
        handler_cls = make_api_handler(rt)

        # Historical NIFTY archive remains accessible locally outside hours & unauthenticated
        st, chart = _dispatch_handler(handler_cls, "GET", "/api/charts/ohlcv?symbol=NIFTY%2050&timeframe=5m&session_date=2026-11-05")
        self.assertEqual(st, 200)
        self.assertEqual(chart["symbol"], "NIFTY 50")
        self.assertEqual(chart["timeframe"], "5m")
        self.assertEqual(chart["data_status"], "HISTORICAL")
        self.assertEqual(chart["chart_status"], "HISTORICAL")
        self.assertFalse(chart["is_live"])
        self.assertGreater(chart["bar_count"], 50)
        self.assertEqual(chart["data_source"], "HISTORICAL_SPOT_STORE")

        # 12: Reading historical charts must NEVER refresh LIVE freshness
        health_snap = rt.get_health_payload()
        self.assertIsNone(health_snap["signals"]["last_market_data_timestamp"])
        self.assertEqual(health_snap["signals"]["valid_tick_count"], 0)
        self.assertEqual(health_snap["signals"]["market_data_freshness"], FreshnessState.UNAVAILABLE)
        self.assertNotEqual(health_snap["engine_status"], EngineState.LIVE)

        # Verify local-only boundary: remote requests to /api/charts/ohlcv stay blocked (401/403)
        st_rem, _ = _dispatch_handler(handler_cls, "GET", "/api/charts/ohlcv?symbol=NIFTY%2050", client_ip="100.64.0.25")
        self.assertIn(st_rem, (401, 403))

    def test_09_10_ohlcv_aggregation_all_timeframes_and_incomplete_gap_handling(self) -> None:
        now_ist = datetime(2026, 12, 15, 16, 0, 0, tzinfo=IST_ZONE)
        # 75 full 1m bars from 09:15 to 10:29 IST
        full_1m = _make_sample_1m_bars(count=75, is_index=False)

        b5 = aggregate_ohlcv_bars(full_1m, "5m", is_index=False, now_ist=now_ist)
        self.assertEqual(len(b5), 15)
        self.assertEqual(b5[0].open, full_1m[0].open)
        self.assertEqual(b5[0].high, max(b.high for b in full_1m[:5]))
        self.assertEqual(b5[0].low, min(b.low for b in full_1m[:5]))
        self.assertEqual(b5[0].close, full_1m[4].close)
        self.assertEqual(b5[0].volume, sum(b.volume or 0 for b in full_1m[:5]))
        self.assertEqual(b5[0].data_completeness_status, "COMPLETE")
        self.assertTrue(b5[0].is_session_open)

        b15 = aggregate_ohlcv_bars(full_1m, "15m", is_index=False, now_ist=now_ist)
        self.assertEqual(len(b15), 5)

        b30 = aggregate_ohlcv_bars(full_1m, "30m", is_index=False, now_ist=now_ist)
        # 09:15-09:45 (30m complete), 09:45-10:15 (30m complete), 10:15-10:45 (15/30 bars -> INCOMPLETE)
        self.assertEqual(len(b30), 3)
        self.assertEqual(b30[0].data_completeness_status, "COMPLETE")
        self.assertEqual(b30[2].data_completeness_status, "INCOMPLETE")

        b1h = aggregate_ohlcv_bars(full_1m, "1h", is_index=False, now_ist=now_ist)
        # 09:15-10:15 (60m complete) and 10:15-11:15 (15/60 bars -> INCOMPLETE)
        self.assertEqual(len(b1h), 2)
        self.assertEqual(b1h[0].observed_bars_in_bucket, 60)
        self.assertEqual(b1h[0].data_completeness_status, "COMPLETE")

        b1d = aggregate_ohlcv_bars(full_1m, "1d", is_index=False, now_ist=now_ist)
        self.assertEqual(len(b1d), 1)
        self.assertEqual(b1d[0].open, full_1m[0].open)
        self.assertEqual(b1d[0].close, full_1m[-1].close)

        # 10: Missing 1m bars in bucket 2 (indices 6,7) -> bucket incomplete, never fabricated!
        gapped_1m = _make_sample_1m_bars(count=10, is_index=False, skip_indices={6, 7})
        gapped_5m = aggregate_ohlcv_bars(gapped_1m, "5m", is_index=False, now_ist=now_ist)
        self.assertEqual(len(gapped_5m), 2)
        self.assertEqual(gapped_5m[0].data_completeness_status, "COMPLETE")
        self.assertEqual(gapped_5m[1].observed_bars_in_bucket, 3)
        self.assertEqual(gapped_5m[1].expected_bars_in_bucket, 5)
        self.assertEqual(gapped_5m[1].data_completeness_status, "INCOMPLETE")

    def test_11_indicators_respect_ordering_warmup_and_volume_availability(self) -> None:
        day1 = _make_sample_1m_bars(session_date="2026-12-14", count=20, symbol="RELIANCE", is_index=False)
        day2 = _make_sample_1m_bars(session_date="2026-12-15", count=20, symbol="RELIANCE", is_index=False)
        # Reverse order on input -> compute_chart_studies must sort chronologically!
        unsorted_bars = list(reversed(day1 + day2))
        studies = compute_chart_studies(unsorted_bars, is_index=False)

        self.assertEqual(studies["bars_count"], 40)
        self.assertTrue(studies["ema"]["9"]["warmup_complete"])
        self.assertTrue(studies["ema"]["20"]["warmup_complete"])
        self.assertFalse(studies["ema"]["50"]["warmup_complete"])
        self.assertEqual(studies["ema"]["50"]["status"], "INSUFFICIENT_DATA")
        self.assertFalse(studies["ema"]["200"]["warmup_complete"])
        self.assertEqual(studies["vwap"]["status"], "VALID_SESSION_VWAP")
        self.assertEqual(len(studies["vwap"]["series"]), 40)
        self.assertTrue(all(v is None for v in studies["rsi"]["series"][:14]))
        self.assertIsNotNone(studies["rsi"]["series"][-1])
        self.assertTrue(studies["macd"]["warmup_complete"])
        self.assertTrue(studies["structure_levels"]["previous_day"]["available"])
        self.assertEqual(studies["structure_levels"]["previous_day"]["session_date"], "2026-12-14")
        self.assertTrue(studies["structure_levels"]["opening_range"]["available"])

        # Index without volume reports UNAVAILABLE_NO_VOLUME cleanly for VWAP
        idx_studies = compute_chart_studies(
            _make_sample_1m_bars(session_date="2026-12-15", count=20, symbol="NIFTY 50", is_index=True),
            is_index=True,
        )
        self.assertEqual(idx_studies["vwap"]["status"], "UNAVAILABLE_NO_VOLUME")
        self.assertTrue(all(v is None for v in idx_studies["vwap"]["series"]))

    def test_12b_intraday_ws_bars_persist_across_service_restarts(self) -> None:
        sdir = self.tmp_path / "persist_state"
        t_open = datetime(2026, 12, 15, 3, 45, 0, tzinfo=timezone.utc)  # 09:15 IST
        svc1 = ChartOHLCVService(state_dir=sdir, clock=lambda: t_open.astimezone(IST_ZONE))
        svc1.record_ws_packet(symbol="BANKNIFTY", ltp=52000.0, exchange_dt_utc=t_open, is_index=True)
        svc1.record_ws_packet(
            symbol="BANKNIFTY", ltp=52040.0, exchange_dt_utc=t_open + timedelta(minutes=1), is_index=True
        )
        svc1.flush_all()

        # Reload after restart during market close -> bars preserved with PERSISTED_WS_V2 provenance!
        after_close = datetime(2026, 12, 15, 11, 0, 0, tzinfo=timezone.utc)  # 16:30 IST
        svc2 = ChartOHLCVService(state_dir=sdir, clock=lambda: after_close.astimezone(IST_ZONE))
        payload = svc2.get_chart_payload(symbol="BANKNIFTY", timeframe="1m")
        self.assertEqual(payload["bar_count"], 2)
        self.assertEqual(payload["data_source"], "PERSISTED_WS_V2")
        self.assertEqual(payload["chart_status"], "LAST_RECEIVED")
        self.assertFalse(payload["is_live"])

    def test_13_live_ticks_transition_to_stale_after_ttl(self) -> None:
        trading_clock = _MockClock(datetime(2026, 12, 15, 5, 0, 0, tzinfo=timezone.utc))  # 10:30 IST
        rt, _, ctrl, _ = self._build_runtime(clock=trading_clock)
        rt.authenticate_broker(verify_fresh_tick=True)
        tr = ctrl.wait_connected(1)
        _wait_until(lambda: rt.health.subscription_status == SubscriptionState.SUBSCRIBED, desc="SUBSCRIBED")

        exch_ms = int(trading_clock.now_utc().timestamp() * 1000)
        tr.push_binary(
            build_smartapi_binary_packet(
                token="99926000", ltp=24750.0, closed_price=24650.0, mode=MODE_QUOTE, exchange_timestamp_ms=exch_ms
            )
        )
        _wait_until(lambda: rt.get_health_payload()["engine_status"] == EngineState.LIVE, desc="LIVE")

        # Stop sending ticks past 15s TTL -> becomes STALE/DEGRADED, last price still inspectable cleanly as STALE
        trading_clock.advance(18.0, 18.0)
        scan = rt.get_scan_payload()
        self.assertEqual(scan["engine_status"], EngineState.DEGRADED)
        self.assertEqual(scan["data_status"], "STALE")
        by_sym = {x["symbol"]: x for x in scan["indices"]}
        self.assertAlmostEqual(by_sym["NIFTY 50"]["value"], 24750.0, places=2)
        self.assertEqual(by_sym["NIFTY 50"]["data_status"], "STALE")
        self.assertFalse(by_sym["NIFTY 50"]["is_live"])

    def test_14_eod_acquire_import_and_remote_owner_protection(self) -> None:
        import zipfile
        from backend.app.runtime.research_exports import ResearchExportService

        root = self.tmp_path / "persistent_research"
        svc = ResearchExportService(
            repo_root=_REPO_ROOT,
            audit_log_path=self.tmp_path / "audit.jsonl",
            environ={"TRADELENS_RESEARCH_DATA_ROOT": str(root)},
        )

        # Mocked free public NSE fetcher (Index CSV + CM ZIP succeed; F&O 404 preserved honestly)
        def _mock_nse_fetcher(url: str, dest: Path):
            if "ind_close_all_" in url:
                dest.write_text("Index Name,Closing Index Value\nNifty 50,24700.0\n", encoding="utf-8")
                return {"url": url, "file": str(dest), "status": "DOWNLOADED", "http_code": 200, "bytes": dest.stat().st_size, "sha256": "idxsha", "retrieved_at": "2026-12-16T02:00:00Z"}
            if "BhavCopy_NSE_CM_" in url:
                with zipfile.ZipFile(dest, "w") as zf:
                    zf.writestr("cm.csv", "TckrSymb,ClsPric\nRELIANCE,2900.0\n")
                return {"url": url, "file": str(dest), "status": "DOWNLOADED", "http_code": 200, "bytes": dest.stat().st_size, "sha256": "cmsha", "retrieved_at": "2026-12-16T02:00:00Z"}
            return {"url": url, "file": "", "status": "NOT_FOUND_404", "http_code": 404, "bytes": 0, "sha256": None, "retrieved_at": "2026-12-16T02:00:00Z"}

        acq = svc.acquire_nse_eod_session("2026-12-15", fetcher=_mock_nse_fetcher)
        self.assertEqual(acq["status"], "ACQUIRED")
        self.assertEqual(acq["validation_status"], "EOD_VALIDATED (No F&O)")
        self.assertFalse(acq["fo_available"])

        hist = svc.get_eod_history()
        self.assertEqual(hist["total_sessions"], 1)
        self.assertTrue(hist["sessions"][0]["artifacts"]["index_csv"]["available"])
        self.assertTrue(hist["sessions"][0]["artifacts"]["cm_zip"]["available"])
        self.assertFalse(hist["sessions"][0]["artifacts"]["fo_zip"]["available"])

        # Test local archive import with duplicate-ledger idempotency & conflict safety
        backup_src = self.tmp_path / "office_backup"
        (backup_src / "prospective" / "paper_tracking_final").mkdir(parents=True, exist_ok=True)
        rec = {"session_date": "2026-12-15", "trade_decision": "NO_TRADE", "strategy_id": "C_Baseline_Uptrend"}
        (backup_src / "prospective" / "paper_tracking_final" / "paper_signals_ledger.jsonl").write_text(
            json.dumps(rec) + "\n", encoding="utf-8"
        )
        imp1 = svc.import_local_archive(backup_src)
        self.assertEqual(imp1["files_copied"], 1)
        imp2 = svc.import_local_archive(backup_src)
        self.assertEqual(imp2["files_copied"], 0)
        self.assertEqual(imp2["skipped_existing"], 1)

        # Remote peer must be denied owner-only EOD acquire/import routes
        clock = _MockClock(datetime(2026, 12, 16, 1, 35, 0, tzinfo=timezone.utc))
        rt, _, _, _ = self._build_runtime(clock=clock)
        handler_cls = make_api_handler(rt)
        st_acq, _ = _dispatch_handler(handler_cls, "POST", "/api/admin/eod/acquire?date=2026-12-15", client_ip="100.64.0.25", body={})
        st_imp, _ = _dispatch_handler(handler_cls, "POST", "/api/admin/eod/import", client_ip="100.64.0.25", body={"source_dir": "/tmp"})
        self.assertIn(st_acq, (401, 403))
        self.assertIn(st_imp, (401, 403))


if __name__ == "__main__":
    unittest.main()
