import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from backend.app.core.personal_watchlist import (
    BROKER_DISCONNECTED,
    BROKER_SYNC_UNSUPPORTED,
    EOD_AVAILABLE,
    EOD_UNAVAILABLE,
    LIVE_AVAILABLE,
    LIVE_UNAVAILABLE,
    STATUS_NOT_SAVED,
    STATUS_SAVED,
    PersonalWatchlistStore,
)
from backend.app.main import TradeLensAppRuntime, ThreadingTradeLensServer, make_api_handler
from backend.tests.test_market_intelligence import _seed_synthetic_archive


class TestPersonalWatchlist(unittest.TestCase):
    def test_01_add_duplicate_remove_and_restart_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            store = PersonalWatchlistStore(state_dir=state_dir)
            self.assertEqual(store.list_raw_items(), [])

            # Add first stock
            res1 = store.add_item(symbol="reltd", isin="ine206n01018", source_archive="original_10")
            self.assertEqual(res1["status"], STATUS_SAVED)
            self.assertFalse(res1["already_saved"])
            self.assertEqual(res1["item"]["symbol"], "RELTD")
            self.assertEqual(res1["item"]["isin"], "INE206N01018")

            # Duplicate prevention by ISIN or symbol
            dup1 = store.add_item(symbol="RELTD", isin="INE206N01018")
            self.assertTrue(dup1["already_saved"])
            self.assertEqual(dup1["count"], 1)

            dup2 = store.add_item(symbol="RELTD")
            self.assertTrue(dup2["already_saved"])
            self.assertEqual(dup2["count"], 1)

            # Persistence across restart (new store instance)
            store_restarted = PersonalWatchlistStore(state_dir=state_dir)
            items = store_restarted.list_raw_items()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["symbol"], "RELTD")

            # Remove and verify persistence
            rm = store_restarted.remove_item(symbol="RELTD")
            self.assertEqual(rm["status"], STATUS_NOT_SAVED)
            self.assertTrue(rm["removed"])
            self.assertEqual(rm["count"], 0)

            store_after_rm = PersonalWatchlistStore(state_dir=state_dir)
            self.assertEqual(store_after_rm.list_raw_items(), [])

    def test_02_invalid_inputs_and_corrupted_file_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            store = PersonalWatchlistStore(state_dir=state_dir)

            for bad_sym in ("", "   ", "BAD SYMBOL!", "A" * 40):
                with self.assertRaises(ValueError):
                    store.add_item(symbol=bad_sym)

            for bad_isin in ("INVALID", "US1234567890", "INE123"):
                with self.assertRaises(ValueError):
                    store.add_item(symbol="RELIANCE", isin=bad_isin)

            # Corrupted persisted file is preserved, not silently deleted
            corrupt_path = state_dir / PersonalWatchlistStore.FILENAME
            corrupt_path.write_text("{corrupt json", encoding="utf-8")
            corrupt_store = PersonalWatchlistStore(state_dir=state_dir)
            self.assertEqual(corrupt_store.list_raw_items(), [])
            self.assertTrue(corrupt_path.exists())
            view = corrupt_store.build_enriched_view()
            self.assertEqual(view["persistence_status"], "CORRUPTED_PRESERVED")
            self.assertIsNotNone(view["persistence_warning"])

            # Adding a new item backs up the corrupt file instead of destroying it
            corrupt_store.add_item(symbol="TCS")
            backups = list(state_dir.glob("personal_watchlist.corrupt.*.json"))
            self.assertEqual(len(backups), 1)

    def test_03_eod_missing_vs_available_and_live_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            store = PersonalWatchlistStore(state_dir=state_dir)
            store.add_item(symbol="ALPHA", isin="INE001A01001")
            store.add_item(symbol="MISSINGCO", isin="INE999Z99999")

            fake_report = {
                "status": "AVAILABLE",
                "archive_source": "candidate_32",
                "session_date": "2026-12-21",
                "data_freshness": "HISTORICAL_EOD",
                "available_dates": ["2026-12-17", "2026-12-21"],
                "opportunity_shortlist": [
                    {
                        "symbol": "ALPHA",
                        "isin": "INE001A01001",
                        "session_date": "2026-12-21",
                        "close": 125.5,
                        "daily_change_pct": 2.4,
                        "delivery_pct": 61.2,
                        "delivery_evidence_state": "MEASURED",
                        "total_score": 82.5,
                        "caution_status": "NORMAL",
                        "risk_flags": [],
                        "instrument_type": "OPERATING_EQUITY",
                    }
                ],
            }

            # Disconnected broker: EOD available for ALPHA, UNAVAILABLE for MISSINGCO, LIVE UNAVAILABLE
            view_disc = store.build_enriched_view(
                archive_source="candidate_32",
                eod_lookup_fn=lambda _s, _d: fake_report,
                live_snapshot={"data_status": "UNAVAILABLE", "signals": {"broker_auth_status": "EXPLICIT_AUTH_REQUIRED"}},
                live_quotes_by_symbol={"ALPHA": {"cmp": 999.0}},
            )
            self.assertEqual(view_disc["broker_connection_status"], BROKER_DISCONNECTED)
            self.assertEqual(view_disc["broker_sync_status"], BROKER_SYNC_UNSUPPORTED)
            self.assertFalse(view_disc["order_execution_enabled"])

            alpha_d = next(i for i in view_disc["items"] if i["symbol"] == "ALPHA")
            self.assertEqual(alpha_d["eod"]["status"], EOD_AVAILABLE)
            self.assertEqual(alpha_d["eod"]["close"], 125.5)
            self.assertEqual(alpha_d["eod"]["opportunity_score"], 82.5)
            self.assertEqual(alpha_d["live"]["status"], LIVE_UNAVAILABLE)
            self.assertIsNone(alpha_d["live"]["cmp"])

            miss_d = next(i for i in view_disc["items"] if i["symbol"] == "MISSINGCO")
            self.assertEqual(miss_d["eod"]["status"], EOD_UNAVAILABLE)
            self.assertIsNone(miss_d["eod"]["close"])
            self.assertIsNone(miss_d["eod"]["opportunity_score"])

            # Authenticated & LIVE: ALPHA gets live quote; MISSINGCO remains LIVE_UNAVAILABLE
            view_live = store.build_enriched_view(
                archive_source="candidate_32",
                eod_lookup_fn=lambda _s, _d: fake_report,
                live_snapshot={"data_status": "LIVE", "signals": {"broker_auth_status": "AUTHENTICATED"}},
                live_quotes_by_symbol={"ALPHA": {"cmp": 127.0, "change_pct": 1.2, "exchange_time": "2026-12-23T12:00:00+05:30"}},
            )
            self.assertEqual(view_live["broker_connection_status"], "AUTHENTICATED")
            alpha_l = next(i for i in view_live["items"] if i["symbol"] == "ALPHA")
            self.assertEqual(alpha_l["live"]["status"], LIVE_AVAILABLE)
            self.assertEqual(alpha_l["live"]["cmp"], 127.0)

    def test_04_http_endpoints_and_multiple_archives(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            research = root / "research"
            dates10 = _seed_synthetic_archive(research, num_sessions=10)
            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            runtime = TradeLensAppRuntime(
                state_dir=state_dir,
                environ={
                    "TRADELENS_RESEARCH_DATA_ROOT": str(research),
                    "TRADELENS_REMOTE_MODE": "0",
                    "TRADELENS_REQUIRE_LOCAL_AUTH": "0",
                },
                allow_sample_fallback=False,
            )
            self.assertFalse(runtime.order_execution_enabled)
            server = ThreadingTradeLensServer(("127.0.0.1", 0), make_api_handler(runtime))
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

                # Invalid archive source -> 400
                conn.request("GET", "/api/personal-watchlist?source=invalid_src", headers={"Host": "localhost:8000"})
                r_bad = conn.getresponse()
                r_bad.read()
                self.assertEqual(r_bad.status, 400)

                # Add ALPHA without broker auth
                body = json.dumps({"symbol": "ALPHA", "source_archive": "original_10"})
                conn.request(
                    "POST",
                    "/api/personal-watchlist/add",
                    body=body,
                    headers={"Host": "localhost:8000", "Content-Type": "application/json"},
                )
                r_add = conn.getresponse()
                d_add = json.loads(r_add.read().decode("utf-8"))
                self.assertEqual(r_add.status, 200)
                self.assertEqual(d_add["status"], STATUS_SAVED)

                # GET enriched view
                conn.request(
                    "GET",
                    f"/api/personal-watchlist?source=original_10&date={dates10[-1]}",
                    headers={"Host": "localhost:8000"},
                )
                r_get = conn.getresponse()
                d_get = json.loads(r_get.read().decode("utf-8"))
                self.assertEqual(r_get.status, 200)
                self.assertFalse(d_get["order_execution_enabled"])
                self.assertEqual(d_get["broker_connection_status"], BROKER_DISCONNECTED)
                self.assertEqual(d_get["broker_sync_status"], BROKER_SYNC_UNSUPPORTED)
                self.assertEqual(d_get["count"], 1)
                self.assertEqual(d_get["items"][0]["symbol"], "ALPHA")
                self.assertEqual(d_get["items"][0]["eod"]["status"], EOD_AVAILABLE)

                # Remove ALPHA
                conn.request(
                    "POST",
                    "/api/personal-watchlist/remove",
                    body=json.dumps({"symbol": "ALPHA"}),
                    headers={"Host": "localhost:8000", "Content-Type": "application/json"},
                )
                r_rm = conn.getresponse()
                d_rm = json.loads(r_rm.read().decode("utf-8"))
                self.assertEqual(r_rm.status, 200)
                self.assertTrue(d_rm["removed"])
                self.assertEqual(d_rm["count"], 0)
            finally:
                server.shutdown()
                server.server_close()

        # Verify frontend markers
        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        for token in (
            'id="personalWatchlistSection"',
            'id="personalWatchlistBody"',
            'id="pwSymbolInput"',
            'id="pwAddBtn"',
            'id="miSaveWatchlistBtn"',
            'id="publicEodArchiveSelect"',
            'BROKER SYNC NOT AVAILABLE / NOT VERIFIED',
        ):
            self.assertIn(token, html)

    def test_05_archive_parity_public_eod_and_no_fallback(self) -> None:
        import shutil
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            research = root / "research"
            dates32 = _seed_synthetic_archive(research, num_sessions=12)
            norm_dir = research / "prospective" / "archive" / "normalized"
            c32_dir = research / "prospective" / "archive" / "normalized_candidate_32"
            shutil.copytree(norm_dir, c32_dir)
            shutil.rmtree(norm_dir)
            dates10 = _seed_synthetic_archive(research, num_sessions=10)
            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            runtime = TradeLensAppRuntime(
                state_dir=state_dir,
                environ={
                    "TRADELENS_RESEARCH_DATA_ROOT": str(research),
                    "TRADELENS_REMOTE_MODE": "0",
                    "TRADELENS_REQUIRE_LOCAL_AUTH": "0",
                },
                allow_sample_fallback=False,
            )
            server = ThreadingTradeLensServer(("127.0.0.1", 0), make_api_handler(runtime))
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

                # Invalid source -> 400
                conn.request("GET", "/api/public-eod/watchlist?source=bad_src", headers={"Host": "localhost:8000"})
                r_bad = conn.getresponse()
                r_bad.read()
                self.assertEqual(r_bad.status, 400)

                # candidate_32 watchlist & chart return candidate_32 latest date (not original_10)
                conn.request("GET", "/api/public-eod/watchlist?source=candidate_32&search=ALPHA", headers={"Host": "localhost:8000"})
                d32 = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertEqual(d32["status"], "AVAILABLE")
                self.assertEqual(d32["archive_source"], "candidate_32")
                self.assertEqual(d32["session_date"], dates32[-1])
                self.assertNotEqual(dates32[-1], dates10[-1])

                conn.request("GET", "/api/public-eod/chart?source=candidate_32&symbol=Nifty%2050", headers={"Host": "localhost:8000"})
                c32 = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertEqual(c32["archive_source"], "candidate_32")
                self.assertEqual(c32["latest_available_session"], dates32[-1])

                # candidate_30 missing -> UNAVAILABLE, NO silent fallback to original_10
                conn.request("GET", "/api/public-eod/watchlist?source=candidate_30", headers={"Host": "localhost:8000"})
                d30 = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertEqual(d30["status"], "UNAVAILABLE")
                self.assertEqual(d30["archive_source"], "candidate_30")

                # Personal Watchlist distinguishes ARCHIVE_UNAVAILABLE vs ABSENT_FROM_ARCHIVE and avoids duplicates
                conn.request(
                    "POST",
                    "/api/personal-watchlist/add",
                    body=json.dumps({"symbol": "NOTINARCH", "source_archive": "candidate_32", "observation_date": dates32[-1]}),
                    headers={"Host": "localhost:8000", "Content-Type": "application/json"},
                )
                r1 = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertEqual(r1["item"]["observation_date"], dates32[-1])

                conn.request(
                    "POST",
                    "/api/personal-watchlist/add",
                    body=json.dumps({"symbol": "NOTINARCH", "source_archive": "original_10"}),
                    headers={"Host": "localhost:8000", "Content-Type": "application/json"},
                )
                r2 = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertTrue(r2["already_saved"])
                self.assertEqual(r2["count"], 1)

                conn.request("GET", "/api/personal-watchlist?source=candidate_32", headers={"Host": "localhost:8000"})
                pw_abs = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertEqual(pw_abs["items"][0]["eod"]["availability_detail"], "ABSENT_FROM_ARCHIVE")

                conn.request("GET", "/api/personal-watchlist?source=candidate_30", headers={"Host": "localhost:8000"})
                pw_unav = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertEqual(pw_unav["items"][0]["eod"]["availability_detail"], "ARCHIVE_UNAVAILABLE")
            finally:
                server.shutdown()
                server.server_close()

    def test_06_timestamps_legacy_compat_and_frontend_sorting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            # Legacy v0/v1 entry missing observation_date and last_refreshed_at_utc
            legacy_payload = {
                "schema_version": 1,
                "items": [{"symbol": "LEGACYCO", "isin": "INE111A01011"}],
            }
            (state_dir / PersonalWatchlistStore.FILENAME).write_text(
                json.dumps(legacy_payload), encoding="utf-8"
            )
            store = PersonalWatchlistStore(state_dir=state_dir)
            self.assertEqual(len(store.list_raw_items()), 1)

            fake_report = {
                "status": "AVAILABLE",
                "archive_source": "candidate_32",
                "session_date": "2026-12-21",
                "data_freshness": "HISTORICAL_EOD",
                "opportunity_shortlist": [
                    {
                        "symbol": "LEGACYCO",
                        "isin": "INE111A01011",
                        "session_date": "2026-12-21",
                        "close": 250.0,
                        "daily_change_pct": 1.5,
                        "delivery_pct": 55.0,
                        "delivery_evidence_state": "MEASURED",
                        "total_score": 78.0,
                    }
                ],
            }
            # Disconnected: EOD enriched timestamp present; live timestamps must be None
            v_disc = store.build_enriched_view(
                archive_source="candidate_32",
                eod_lookup_fn=lambda _s, _d: fake_report,
                live_snapshot={"data_status": "UNAVAILABLE", "signals": {"broker_auth_status": "EXPLICIT_AUTH_REQUIRED"}},
            )
            ts_disc = v_disc["items"][0]["timestamps"]
            self.assertIsNotNone(ts_disc["last_eod_enriched_at_utc"])
            self.assertIsNone(ts_disc["last_live_updated_at_utc"])
            self.assertIsNone(ts_disc["live_exchange_time"])
            self.assertEqual(ts_disc["eod_session_date"], "2026-12-21")

            # Failed EOD lookup: last_eod_enriched_at_utc must be None
            v_fail = store.build_enriched_view(
                archive_source="candidate_32",
                eod_lookup_fn=lambda _s, _d: {"status": "UNAVAILABLE", "reason": "NO_DATA"},
                live_snapshot={"data_status": "UNAVAILABLE", "signals": {"broker_auth_status": "EXPLICIT_AUTH_REQUIRED"}},
            )
            self.assertIsNone(v_fail["items"][0]["timestamps"]["last_eod_enriched_at_utc"])

            # Live eligible: live timestamps populated separately from EOD
            v_live = store.build_enriched_view(
                archive_source="candidate_32",
                eod_lookup_fn=lambda _s, _d: fake_report,
                live_snapshot={"data_status": "LIVE", "signals": {"broker_auth_status": "AUTHENTICATED"}},
                live_quotes_by_symbol={"LEGACYCO": {"cmp": 252.0, "change_pct": 0.8, "exchange_time": "2026-12-23T15:15:00+05:30"}},
            )
            ts_live = v_live["items"][0]["timestamps"]
            self.assertIsNotNone(ts_live["last_live_updated_at_utc"])
            self.assertEqual(ts_live["live_exchange_time"], "2026-12-23T15:15:00+05:30")

        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        for token in (
            'id="pwSortField"',
            'id="pwSortDirBtn"',
            'id="pwLastRefreshedSummary"',
            'sortPersonalWatchlistItems',
            'formatShortTs',
            'value="symbol"',
            'value="score"',
            'value="close"',
            'value="delivery"',
            'value="updated"',
        ):
            self.assertIn(token, html)


if __name__ == "__main__":
    unittest.main()
