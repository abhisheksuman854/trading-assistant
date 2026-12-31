"""Focused tests for Phase 1: Immutable Recommendation Snapshot Journal."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from backend.app.core.recommendation_journal import (
    CURRENT_SCHEMA_VERSION,
    EXPECTED_COUNT_UNAVAILABLE,
    STRATEGY_VERSION_UNAVAILABLE,
    RecommendationJournal,
    RecommendationSnapshotInput,
    adapt_equity_recommendations,
    adapt_nifty_recommendations,
    adapt_scan_veto_records,
    assess_intraday_data_availability,
    build_capture_coverage_accounting,
)


def _sample_snapshot(**overrides) -> RecommendationSnapshotInput:
    base = {
        "symbol": "HARSHA",
        "instrument_type": "EQUITY",
        "horizon": "SWING",
        "decision": "WATCH",
        "data_as_of": "2026-12-28",
        "strategy_version": None,
        "market_regime": "DOWNTREND",
        "data_source": "PUBLIC_NSE_EOD",
        "data_freshness": "HISTORICAL_EOD",
        "reference_price": 532.0,
        "entry_condition": "Wait for regime shift",
        "invalidation_condition": "Close below 20D SMA",
        "structural_levels": {"last_eod_close": 532.0, "reference_20d_sma": 448.44},
        "indicators": {"rs_vs_nifty_20d_pct": 25.8},
        "ranking": {"ranking_score": 84.5, "rank": 1},
        "progression": {"progression_state": "IMPROVING"},
        "decision_rationale": "WATCH (Counter-Trend): HARSHA confirmed 20D breakout.",
        "missing_evidence": ["FO_OI_UNAVAILABLE"],
        "original_payload": {"symbol": "HARSHA", "decision": "WATCH"},
        "generated_at": "2026-12-31T07:00:00+00:00",
    }
    base.update(overrides)
    return RecommendationSnapshotInput(**base)


class TestRecommendationJournal(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "recommendation_journal.sqlite3"
        self.journal = RecommendationJournal(self.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_schema_initialization_and_versioning(self) -> None:
        self.assertTrue(self.db_path.exists())
        self.assertEqual(self.journal.get_schema_version(), CURRENT_SCHEMA_VERSION)

    def test_02_insert_and_query_filters_and_pagination(self) -> None:
        s1 = _sample_snapshot(symbol="HARSHA", decision="WATCH", horizon="SWING", data_as_of="2026-12-28")
        s2 = _sample_snapshot(symbol="BUYTEST", decision="BUY", horizon="SWING", data_as_of="2026-12-28", reference_price=0.0)
        s3 = _sample_snapshot(symbol="NIFTY 50", instrument_type="INDEX", decision="NO_TRADE", horizon="INTRADAY", data_as_of="2026-12-31", reference_price=None)

        res = self.journal.capture_batch(source_type="COMBINED", snapshots=[s1, s2, s3])
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "COMPLETE")
        self.assertEqual(res.expected_count, 3)
        self.assertEqual(res.persisted_count, 3)
        self.assertEqual(res.deduplicated_count, 0)
        self.assertEqual(res.failed_count, 0)

        # Query by recommendation_id
        got = self.journal.get_snapshot(res.recommendation_ids[1])
        self.assertIsNotNone(got)
        self.assertEqual(got["symbol"], "BUYTEST")
        # Genuine 0.0 preserved vs None
        self.assertEqual(got["reference_price"], 0.0)
        got3 = self.journal.get_snapshot(res.recommendation_ids[2])
        self.assertIsNone(got3["reference_price"])
        self.assertIsNone(got3["strategy_version"])

        # Query by symbol, decision, horizon, date range
        q_sym = self.journal.query_snapshots(symbol="HARSHA")
        self.assertEqual(q_sym["total"], 1)
        q_dec = self.journal.query_snapshots(decision="BUY")
        self.assertEqual(q_dec["total"], 1)
        q_hz = self.journal.query_snapshots(horizon="INTRADAY")
        self.assertEqual(q_hz["total"], 1)
        q_date = self.journal.query_snapshots(date_from="2026-12-29", date_to="2026-12-31")
        self.assertEqual(q_date["total"], 1)

        # Pagination
        p1 = self.journal.query_snapshots(limit=2, offset=0)
        self.assertEqual(p1["total"], 3)
        self.assertEqual(p1["returned"], 2)
        self.assertTrue(p1["has_next"])
        p2 = self.journal.query_snapshots(limit=2, offset=2)
        self.assertEqual(p2["returned"], 1)
        self.assertFalse(p2["has_next"])

    def test_03_immutability_triggers_block_update_and_delete(self) -> None:
        res = self.journal.capture_batch(source_type="EQUITIES", snapshots=[_sample_snapshot()])
        rec_id = res.recommendation_ids[0]

        conn = sqlite3.connect(str(self.db_path))
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE recommendation_snapshots SET decision = 'BUY' WHERE recommendation_id = ?;", (rec_id,))
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("DELETE FROM recommendation_snapshots WHERE recommendation_id = ?;", (rec_id,))
        finally:
            conn.close()

    def test_04_deduplication_and_revision_history(self) -> None:
        watch_snap = _sample_snapshot(decision="WATCH", generated_at="2026-12-28T10:00:00+00:00")
        r1 = self.journal.capture_batch(source_type="EQUITIES", snapshots=[watch_snap])
        self.assertEqual(r1.persisted_count, 1)

        # Repeat identical payload -> deduplicated, same recommendation_id returned
        r2 = self.journal.capture_batch(source_type="EQUITIES", snapshots=[watch_snap])
        self.assertEqual(r2.persisted_count, 0)
        self.assertEqual(r2.deduplicated_count, 1)
        self.assertEqual(r2.recommendation_ids, r1.recommendation_ids)

        # WATCH -> BUY -> NO_TRADE retains all 3 immutable snapshots
        buy_snap = _sample_snapshot(decision="BUY", generated_at="2026-12-29T10:00:00+00:00")
        no_trade_snap = _sample_snapshot(decision="NO_TRADE", generated_at="2026-12-30T10:00:00+00:00")
        ver_snap = _sample_snapshot(decision="WATCH", strategy_version="v2_test", generated_at="2026-12-30T11:00:00+00:00")

        r3 = self.journal.capture_batch(source_type="EQUITIES", snapshots=[buy_snap, no_trade_snap, ver_snap])
        self.assertEqual(r3.persisted_count, 3)

        all_harsha = self.journal.query_snapshots(symbol="HARSHA")
        self.assertEqual(all_harsha["total"], 4)
        decisions = [s["decision"] for s in all_harsha["snapshots"]]
        self.assertIn("WATCH", decisions)
        self.assertIn("BUY", decisions)
        self.assertIn("NO_TRADE", decisions)

    def test_05_transaction_rollback_on_mid_batch_failure(self) -> None:
        good = _sample_snapshot(symbol="GOODSYM")
        bad = _sample_snapshot(symbol="BADSYM")
        fp_good = good.content_fingerprint()
        with mock.patch.object(
            RecommendationSnapshotInput,
            "content_fingerprint",
            side_effect=[fp_good, RuntimeError("boom")],
        ):
            res = self.journal.capture_batch(source_type="EQUITIES", snapshots=[good, bad])
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "FAILED")
        self.assertEqual(res.failed_count, 2)
        self.assertEqual(self.journal.query_snapshots()["total"], 0)

    def test_06_concurrent_capture_deduplicates_safely(self) -> None:
        snap = _sample_snapshot(symbol="CONC")
        results = []
        barrier = threading.Barrier(4)

        def worker() -> None:
            barrier.wait()
            results.append(self.journal.capture_batch(source_type="EQUITIES", snapshots=[snap]))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(results), 4)
        self.assertTrue(all(r.ok for r in results))
        self.assertEqual(sum(r.persisted_count for r in results), 1)
        self.assertEqual(sum(r.deduplicated_count for r in results), 3)
        self.assertEqual(self.journal.query_snapshots(symbol="CONC")["total"], 1)

    def test_07_adapters_cover_nifty_equities_and_veto(self) -> None:
        nifty_payload = {
            "generated_at": "2026-12-31T07:00:00+00:00",
            "instrument": "NIFTY 50",
            "market_regime": "DOWNTREND",
            "recommendations": [
                {
                    "horizon": "INTRADAY",
                    "decision": "NO_TRADE",
                    "data_freshness": "UNAVAILABLE",
                    "source_provenance": "PERSISTED_WS_V2",
                    "latest_timestamp": "2026-12-31T10:10:00+05:30",
                    "entry_condition": "NO_TRADE — Requires LIVE data.",
                    "invalidation_condition": "UNAVAILABLE",
                    "missing_evidence": ["NOT_LIVE_DATA"],
                    "qualification_explanation": "NO_TRADE (Intraday).",
                },
                {
                    "horizon": "SWING",
                    "decision": "WATCH",
                    "data_freshness": "HISTORICAL_EOD",
                    "source_provenance": "PUBLIC_NSE_EOD_CANDIDATE_34",
                    "latest_timestamp": "2026-12-28",
                    "entry_condition": "Wait for EMA confirmation.",
                    "invalidation_condition": "Regime flip.",
                    "qualification_explanation": "WATCH (Swing).",
                },
            ],
        }
        eq_payload = {
            "generated_at": "2026-12-31T07:00:00+00:00",
            "data_source": "PUBLIC_NSE_EOD",
            "data_freshness": "HISTORICAL_EOD",
            "session_date": "2026-12-28",
            "market_regime": "DOWNTREND",
            "buy_candidates": [{"symbol": "BUYSYM", "decision": "BUY", "last_eod_close": 100.0}],
            "watch_candidates": [{"symbol": "WATCHSYM", "decision": "WATCH", "last_eod_close": 200.0}],
            "rejected_samples": [{"symbol": "NOTRADESYM", "decision": "NO_TRADE", "last_eod_close": 300.0}],
        }
        scan_payload = {
            "data_source": "REST_SNAPSHOT",
            "data_status": "LIVE",
            "server_time": "2026-12-31T12:00:00Z",
            "avoid_or_vetoed": [
                {"symbol": "VETOSYM", "name": "Veto Corp", "veto_reasons": ["Circuit limit"]},
            ],
        }

        all_snaps = (
            adapt_nifty_recommendations(nifty_payload)
            + adapt_equity_recommendations(eq_payload)
            + adapt_scan_veto_records(scan_payload)
        )
        res = self.journal.capture_batch(source_type="COMBINED", snapshots=all_snaps)
        self.assertTrue(res.ok)
        self.assertEqual(res.persisted_count, 6)
        by_decision = {s["decision"] for s in self.journal.query_snapshots()["snapshots"]}
        self.assertEqual(by_decision, {"BUY", "WATCH", "NO_TRADE", "VETO"})

    def test_08_runtime_capture_failure_does_not_break_recommendations(self) -> None:
        from backend.app.main import TradeLensAppRuntime

        rt = TradeLensAppRuntime(state_dir=self.tmp.name)
        with mock.patch.object(
            rt.recommendation_journal,
            "capture_batch",
            side_effect=RuntimeError("disk full"),
        ):
            # Normal recommendation endpoint still works without raising
            nifty = rt.get_nifty_recommendations_payload(horizon="ALL")
            self.assertIn("recommendations", nifty)
            self.assertFalse(nifty["order_execution_enabled"])

    def test_09_real_runtime_capture_dedup_and_http_query(self) -> None:
        from urllib.error import HTTPError
        from urllib.request import urlopen
        from backend.app.main import TradeLensAppRuntime, build_api_server

        rt = TradeLensAppRuntime(state_dir=self.tmp.name)
        first = rt.capture_recommendation_snapshots(archive_source="candidate_34", include_scan_vetoes=False)
        self.assertTrue(first["ok"])
        self.assertEqual(first["status"], "COMPLETE")
        self.assertGreater(first["persisted_count"], 0)
        self.assertEqual(first["failed_count"], 0)

        rec_id = first["recommendation_ids"][0]
        snap = rt.recommendation_journal.get_snapshot(rec_id)
        self.assertIsNotNone(snap)

        # Repeating identical generation deduplicates all records
        second = rt.capture_recommendation_snapshots(archive_source="candidate_34", include_scan_vetoes=False)
        self.assertTrue(second["ok"])
        self.assertEqual(second["persisted_count"], 0)
        self.assertEqual(second["deduplicated_count"], first["expected_count"])

        # Read-only HTTP query verification
        srv, _ = build_api_server(port=0, bind_host="127.0.0.1", runtime=rt)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/recommendations/journal?recommendation_id={rec_id}", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["total"], 1)
                self.assertEqual(body["snapshots"][0]["recommendation_id"], rec_id)

            with self.assertRaises(HTTPError) as ctx:
                urlopen(f"http://127.0.0.1:{port}/api/recommendations/journal?limit=999", timeout=5)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_10_category_coverage_accounting_and_sampled_detection(self) -> None:
        cov = build_capture_coverage_accounting(
            nifty_payload={
                "recommendations": [
                    {"horizon": "INTRADAY", "decision": "NO_TRADE"},
                    {"horizon": "SWING", "decision": "WATCH"},
                ]
            },
            equity_payload={
                "status": "AVAILABLE",
                "decision_counts": {"BUY": 0, "WATCH": 73, "NO_TRADE": 97},
                "buy_candidates": [],
                "watch_candidates": [{"symbol": f"W{i}"} for i in range(50)],
                "rejected_samples": [{"symbol": f"R{i}"} for i in range(50)],
            },
            scan_payload={"market_sentiment": "UNAVAILABLE", "avoid_or_vetoed": []},
        )
        self.assertEqual(cov["NIFTY_INTRADAY"]["coverage_completeness"], "COMPLETE")
        self.assertEqual(cov["NIFTY_INTRADAY"]["strategy_version_status"], STRATEGY_VERSION_UNAVAILABLE)
        self.assertEqual(cov["EQUITY_BUY"]["coverage_completeness"], "COMPLETE")
        self.assertEqual(cov["EQUITY_WATCH"]["coverage_completeness"], "SAMPLED_COVERAGE")
        self.assertEqual(cov["EQUITY_WATCH"]["excluded_count"], 23)
        self.assertEqual(cov["EQUITY_NO_TRADE"]["coverage_completeness"], "SAMPLED_COVERAGE")
        self.assertEqual(cov["EQUITY_NO_TRADE"]["excluded_count"], 47)
        self.assertEqual(cov["GATEKEEPER_VETO"]["expected_count_status"], EXPECTED_COUNT_UNAVAILABLE)
        self.assertEqual(cov["GATEKEEPER_VETO"]["coverage_completeness"], "NOT_EMITTED")

    def test_11_zero_recommendations_batch_and_get_refresh_does_not_capture(self) -> None:
        from backend.app.main import TradeLensAppRuntime

        res = self.journal.capture_batch(source_type="COMBINED", snapshots=[])
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "NO_RECOMMENDATIONS")

        rt = TradeLensAppRuntime(state_dir=self.tmp.name)
        rt.get_nifty_recommendations_payload(horizon="ALL")
        rt.get_equity_recommendations_payload(limit=5)
        self.assertEqual(rt.recommendation_journal.query_snapshots()["total"], 0)

    def test_12_intraday_data_availability_excludes_developing_and_detects_gaps(self) -> None:
        # 1. Missing directory -> UNAVAILABLE
        self.assertEqual(assess_intraday_data_availability(Path(self.tmp.name))["status"], "UNAVAILABLE")

        chart_dir = Path(self.tmp.name) / "chart_candles"
        chart_dir.mkdir(parents=True, exist_ok=True)
        # 2. Developing-only candles -> UNAVAILABLE
        (chart_dir / "ws_intraday_1m_TCS.json").write_text(
            json.dumps([
                {
                    "timestamp": "2026-12-31T10:00:00+05:30",
                    "session_date": "2026-12-31",
                    "data_source": "WEBSOCKET_V2_LIVE",
                    "data_completeness_status": "DEVELOPING",
                    "is_closed": False,
                }
            ]),
            encoding="utf-8",
        )
        res_dev = assess_intraday_data_availability(Path(self.tmp.name))
        self.assertEqual(res_dev["status"], "UNAVAILABLE")
        self.assertEqual(res_dev["completed_bars_total"], 0)
        self.assertEqual(res_dev["developing_bars_total"], 1)

        # 3. Completed bars across 3 sessions with a gap -> PARTIALLY_AVAILABLE
        bars = []
        for s_idx, sdate in enumerate(("2026-12-28", "2026-12-29", "2026-12-30")):
            for m in range(15):
                minute = m if m < 10 else m + 5  # creates >90s gap at m=10
                bars.append(
                    {
                        "timestamp": f"{sdate}T10:{minute:02d}:00+05:30",
                        "session_date": sdate,
                        "data_source": "PERSISTED_WS_V2",
                        "data_completeness_status": "COMPLETE",
                        "is_closed": True,
                    }
                )
        (chart_dir / "ws_intraday_1m_TCS.json").write_text(json.dumps(bars), encoding="utf-8")
        res_part = assess_intraday_data_availability(Path(self.tmp.name))
        self.assertEqual(res_part["status"], "PARTIALLY_AVAILABLE")
        self.assertEqual(res_part["completed_bars_total"], 45)
        self.assertGreater(res_part["continuity_gaps_detected"], 0)

    def test_13_coverage_endpoint_and_eod_sync_hook_safety(self) -> None:
        from urllib.request import urlopen
        from backend.app.main import TradeLensAppRuntime, build_api_server
        from backend.app.runtime.eod_sync import run_eod_sync

        rt = TradeLensAppRuntime(state_dir=self.tmp.name)
        rt.capture_recommendation_snapshots(
            archive_source="candidate_34",
            include_scan_vetoes=False,
            generation_event_id="evt_test_13",
            event_source="TEST_EVENT",
        )

        srv, _ = build_api_server(port=0, bind_host="127.0.0.1", runtime=rt)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/recommendations/journal/coverage", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                cov = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(cov["has_captures"])
                self.assertEqual(cov["generation_event_id"], "evt_test_13")
                self.assertEqual(cov["strategy_version_availability"]["NIFTY_SWING"], STRATEGY_VERSION_UNAVAILABLE)
                self.assertNotIn("original_payload", cov)
        finally:
            srv.shutdown()
            srv.server_close()

        # Failed EOD sync must NOT trigger on_sync_complete
        called = []
        with mock.patch("backend.app.runtime.eod_sync.PublicNseEodService") as mock_svc_cls:
            mock_svc = mock_svc_cls.return_value
            mock_svc.get_sync_status.return_value = {"missing_sessions": ["2026-12-30"], "last_imported_session_date": "2026-12-28"}
            sync_res = run_eod_sync(
                data_root=Path(self.tmp.name),
                state_dir=Path(self.tmp.name),
                log_dir=Path(self.tmp.name),
                fetcher=lambda _u, _d: {"status": "FAILED", "error": "network down"},
                max_retries=0,
                backoff_seconds=0.0,
                on_sync_complete=lambda r: called.append(r) or {},
            )
        self.assertFalse(sync_res["ok"])
        self.assertEqual(called, [])

    def test_14_complete_equity_capture_exceeds_50_and_reconciles(self) -> None:
        from backend.app.main import TradeLensAppRuntime

        rt = TradeLensAppRuntime(state_dir=self.tmp.name)
        cap = rt.capture_recommendation_snapshots(
            archive_source="candidate_34",
            include_scan_vetoes=False,
            generation_event_id="evt_complete_eq",
            event_source="TEST_COMPLETE",
        )
        self.assertTrue(cap["ok"])
        self.assertEqual(cap["status"], "COMPLETE")
        # Real candidate_34 has > 50 WATCH and > 50 NO_TRADE records
        self.assertGreater(cap["persisted_count"], 100)

        cov = rt.recommendation_journal.get_coverage_report(state_dir=Path(self.tmp.name))
        self.assertEqual(cov["event_accounting"]["status"], "COMPLETE")
        self.assertEqual(cov["snapshot_capture"]["status"], "COMPLETE")
        self.assertTrue(cov["snapshot_capture"]["reconciles"])
        self.assertEqual(cov["category_coverage"]["EQUITY_WATCH"]["coverage_completeness"], "COMPLETE")
        self.assertEqual(cov["category_coverage"]["EQUITY_NO_TRADE"]["coverage_completeness"], "COMPLETE")

    def test_15_three_coverage_concepts_separate_correctly(self) -> None:
        # NIFTY NO_TRADE (live data unavailable) is accounted for in event_accounting,
        # but is NOT counted as an evaluable trading recommendation.
        no_trade_snap = _sample_snapshot(
            symbol="NIFTY 50",
            instrument_type="INDEX",
            horizon="INTRADAY",
            decision="NO_TRADE",
            data_freshness="UNAVAILABLE",
            reference_price=None,
        )
        cat_cov = build_capture_coverage_accounting(
            nifty_payload={"recommendations": [{"horizon": "INTRADAY", "decision": "NO_TRADE"}]},
            equity_payload=None,
            scan_payload=None,
        )
        res = self.journal.capture_batch(
            source_type="NIFTY",
            snapshots=[no_trade_snap],
            generation_event_id="evt_nifty_intraday_nt",
            event_source="TEST",
            category_coverage=cat_cov,
        )
        self.assertTrue(res.ok)
        cov = self.journal.get_coverage_report(state_dir=Path(self.tmp.name))
        self.assertEqual(cov["snapshot_capture"]["status"], "COMPLETE")
        self.assertEqual(cov["evaluation_eligibility"]["evaluable_trade_candidates"], 0)
        self.assertEqual(cov["evaluation_eligibility"]["non_evaluable_no_trade_or_unavailable"], 1)
        self.assertEqual(cov["evaluation_eligibility"]["status"], "NOT_APPLICABLE")

    def test_16_standalone_eod_cli_exit_codes_and_post_sync_capture(self) -> None:
        from backend.app.runtime import eod_sync

        # 1. Successful sync + successful capture -> exit 0
        with mock.patch.object(
            eod_sync,
            "run_eod_sync",
            return_value={"ok": True, "journal_capture": {"ok": True, "status": "COMPLETE"}},
        ):
            self.assertEqual(eod_sync.main(["run"]), 0)

        # 2. Successful sync + failed capture -> exit 1 (never silently ignored)
        with mock.patch.object(
            eod_sync,
            "run_eod_sync",
            return_value={"ok": True, "journal_capture": {"ok": False, "status": "FAILED"}},
        ):
            self.assertEqual(eod_sync.main(["run"]), 1)

        # 3. Failed sync -> exit 1
        with mock.patch.object(
            eod_sync,
            "run_eod_sync",
            return_value={"ok": False, "sync_state": "SYNC FAILED"},
        ):
            self.assertEqual(eod_sync.main(["run"]), 1)

        # 4. _run_standalone_post_sync_capture instantiates runtime safely in temp state_dir
        cap = eod_sync._run_standalone_post_sync_capture(
            {"archive_source": "candidate_34", "last_validated_session_date": "2026-12-28"},
            state_dir=Path(self.tmp.name),
        )
        self.assertTrue(cap["ok"])
        self.assertEqual(cap["event_source"], "SCHEDULED_EOD_SYNC")
        self.assertEqual(cap["generation_event_id"], "eod:candidate_34:2026-12-28")
