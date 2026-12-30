"""Deterministic unit, archive, API, and frontend tests for Trade Opportunity Lifecycle Intelligence."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from backend.app.config.paths import resolve_research_data_root
from backend.app.core.opportunity_lifecycle import (
    LIFECYCLE_STATES,
    assess_opportunity_lifecycle,
    evaluate_opportunity_lifecycle,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler


def _base_cand(**overrides) -> dict:
    base = {
        "symbol": "TESTCO",
        "isin": "INE000A01018",
        "exchange": "NSE",
        "observation_date": "2026-12-28",
        "data_source": "PUBLIC_NSE_EOD",
        "last_price": 105.0,
        "sma_20": 100.0,
        "prior_20d_closing_high": 103.0,
        "daily_change_pct": 2.4,
        "turnover_cr": 25.0,
        "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
        "category": "QUALIFIED",
        "risk_flags": [],
        "missing_data_flags": [],
        "qualification_reasons": ["Closed above 20D high"],
        "rejection_reasons": [],
        "relative_strength": {"vs_nifty_20d_pct": 6.5, "vs_nifty_5d_pct": 2.1},
        "volume_confirmation": {"volume_ratio_20d": 1.6},
        "delivery_participation": {"delivery_pct": 52.0},
    }
    base.update(overrides)
    return base


class TestOpportunityLifecycle(unittest.TestCase):
    def test_01_confirmed_requires_all_gates(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={"bar_count": 25, "rsi_14": 60.0, "ema_20": 101.0, "consecutive_closes_below_sma20": 0},
            multi_tf_aligned=True,
        )
        self.assertEqual(res["lifecycle_state"], "CONFIRMED")
        self.assertIn("CONFIRMED_20D_BREAKOUT", res["reason_codes"])
        self.assertIsNone(res["stop_loss_reference"])
        self.assertIsNone(res["target_reference"])
        self.assertIsNone(res["calibrated_probability"])
        self.assertFalse(res["order_execution_enabled"])

    def test_02_watch_or_downtrend_breakout_is_developing_never_confirmed(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(),
            market_regime="DOWNTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={"bar_count": 25, "rsi_14": 60.0, "ema_20": 101.0},
            multi_tf_aligned=True,
        )
        self.assertEqual(res["lifecycle_state"], "DEVELOPING")
        self.assertIn("BREAKOUT_PRESENT_AWAITING_FULL_CONFIRMATION", res["reason_codes"])
        self.assertTrue(any("UPTREND" in s for s in res["strengthening_conditions"]))

        approaching = assess_opportunity_lifecycle(
            _base_cand(breakout_status="APPROACHING_BREAKOUT", last_price=102.0),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={"bar_count": 25, "rsi_14": 55.0, "ema_20": 100.5},
        )
        self.assertEqual(approaching["lifecycle_state"], "DEVELOPING")

    def test_03_single_weak_candle_is_weakening_not_invalidated(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(last_price=99.2, breakout_status="NONE"),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={
                "bar_count": 25,
                "rsi_14": 49.0,
                "consecutive_closes_below_sma20": 1,
                "return_5d_pct": -1.5,
            },
        )
        self.assertEqual(res["lifecycle_state"], "WEAKENING")
        self.assertIn("ISOLATED_DIP_BELOW_20D_SMA", res["reason_codes"])

    def test_04_explicit_thesis_failure_is_invalidated(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(
                last_price=93.0,
                breakout_status="NONE",
                relative_strength={"vs_nifty_20d_pct": -6.8, "vs_nifty_5d_pct": -4.2},
            ),
            market_regime="DOWNTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={
                "bar_count": 25,
                "rsi_14": 36.0,
                "consecutive_closes_below_sma20": 3,
                "recent_high_above_prior_20d": True,
                "consecutive_closes_below_prior_high": 3,
                "return_5d_pct": -6.2,
            },
        )
        self.assertEqual(res["lifecycle_state"], "INVALIDATED")
        self.assertIn("MULTI_DAY_BELOW_20D_SMA", res["reason_codes"])
        self.assertIn("NEGATIVE_RELATIVE_STRENGTH_THESIS_FAILURE", res["reason_codes"])

    def test_05_insufficient_history(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(missing_data_flags=["INSUFFICIENT_20D_HISTORY"], risk_flags=["INSUFFICIENT_HISTORY"]),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={"bar_count": 12},
        )
        self.assertEqual(res["lifecycle_state"], "INSUFFICIENT_DATA")
        self.assertIn("INSUFFICIENT_20D_HISTORY", res["reason_codes"])

    def test_06_stale_market_data_is_unavailable(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(),
            market_regime="UPTREND",
            freshness_status="STALE",
        )
        self.assertEqual(res["lifecycle_state"], "UNAVAILABLE")
        self.assertIn("STALE_MARKET_DATA", res["reason_codes"])

    def test_07_missing_ohlcv_fields_is_unavailable(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={"bar_count": 25, "ohlcv_error": "MISSING_OHLCV_FIELDS"},
        )
        self.assertEqual(res["lifecycle_state"], "UNAVAILABLE")
        self.assertIn("MISSING_OHLCV_FIELDS", res["reason_codes"])

    def test_08_corporate_action_discontinuity_is_unavailable(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={
                "bar_count": 25,
                "has_ca_discontinuity": True,
                "ca_discontinuity_dates": ["2026-12-22"],
            },
        )
        self.assertEqual(res["lifecycle_state"], "UNAVAILABLE")
        self.assertIn("CORPORATE_ACTION_DISCONTINUITY", res["reason_codes"])

    def test_09_conflicting_timeframes_cannot_confirm(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={"bar_count": 25, "rsi_14": 60.0, "ema_20": 101.0},
            multi_tf_aligned=False,
        )
        self.assertEqual(res["lifecycle_state"], "WEAKENING")
        self.assertIn("TIMEFRAME_CONFLICT", res["reason_codes"])

    def test_10_missing_volume_or_rs_blocks_confirmation(self) -> None:
        res = assess_opportunity_lifecycle(
            _base_cand(volume_confirmation={}, relative_strength={}),
            market_regime="UPTREND",
            freshness_status="HISTORICAL_EOD",
            trailing_context={"bar_count": 25, "rsi_14": 60.0, "ema_20": 101.0},
            multi_tf_aligned=True,
        )
        self.assertEqual(res["lifecycle_state"], "DEVELOPING")
        self.assertIn("VOLUME_PARTICIPATION_UNAVAILABLE", res["missing_evidence"])
        self.assertIn("RELATIVE_STRENGTH_UNAVAILABLE", res["missing_evidence"])

    def test_11_real_local_archive_assessment(self) -> None:
        data_root = resolve_research_data_root()
        if not (data_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 local archive not present")
        payload = evaluate_opportunity_lifecycle(data_root, archive_source="candidate_34", limit=25)
        self.assertEqual(payload["status"], "AVAILABLE")
        self.assertEqual(payload["data_freshness"], "HISTORICAL_EOD")
        self.assertEqual(payload["data_source"], "PUBLIC_NSE_EOD")
        self.assertFalse(payload["order_execution_enabled"])
        self.assertGreater(payload["total_assessed"], 0)
        self.assertEqual(sum(payload["state_counts"].values()), payload["total_assessed"])
        first = payload["assessments"][0]
        for key in (
            "symbol",
            "exchange",
            "lifecycle_state",
            "assessed_at",
            "data_source",
            "session_date",
            "supporting_evidence",
            "warning_conditions",
            "missing_evidence",
            "strengthening_conditions",
            "invalidation_conditions",
            "explanation",
        ):
            self.assertIn(key, first)
        self.assertIn(first["lifecycle_state"], LIFECYCLE_STATES)
        self.assertIsNone(first["stop_loss_reference"])
        self.assertIsNone(first["target_reference"])
        self.assertIsNone(first["calibrated_probability"])

    def test_12_api_lifecycle_endpoint_and_validation(self) -> None:
        rt = TradeLensAppRuntime()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_api_handler(rt))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?limit=10", timeout=15) as r:
                self.assertEqual(r.status, 200)
                body = json.loads(r.read().decode("utf-8"))
                self.assertFalse(body["order_execution_enabled"])
                self.assertIn("state_counts", body)
                self.assertIn("assessments", body)

            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?symbol=ZZZZNOTREAL", timeout=15) as r:
                self.assertEqual(r.status, 200)
                missing_sym = json.loads(r.read().decode("utf-8"))
                self.assertEqual(missing_sym["assessments"][0]["lifecycle_state"], "UNAVAILABLE")
                self.assertIn("SYMBOL_NOT_FOUND_IN_ARCHIVE", missing_sym["assessments"][0]["reason_codes"])

            with self.assertRaises(HTTPError) as ctx1:
                urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?limit=999", timeout=10)
            self.assertEqual(ctx1.exception.code, 400)

            with self.assertRaises(HTTPError) as ctx2:
                urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?symbol=BAD$SYM", timeout=10)
            self.assertEqual(ctx2.exception.code, 400)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_13_frontend_lifecycle_panel_and_js_syntax(self) -> None:
        html_path = Path(__file__).resolve().parents[2] / "frontend" / "index.html"
        html = html_path.read_text(encoding="utf-8")
        for token in (
            "opportunityLifecycleSection",
            "lifecycleSummaryBar",
            "lifecycleCards",
            "renderOpportunityLifecycle",
            "loadOpportunityLifecycle",
            "/api/opportunities/lifecycle",
        ):
            self.assertIn(token, html)
        scripts = re.findall(r"<script(?![^>]*src=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
        self.assertGreaterEqual(len(scripts), 1)
        env = dict(os.environ)
        env["PATH"] = f"/opt/homebrew/bin:{env.get('PATH', '')}"
        with tempfile.TemporaryDirectory() as tmp:
            for idx, scr in enumerate(scripts):
                jf = Path(tmp) / f"inline_{idx}.js"
                jf.write_text(scr, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(jf)], capture_output=True, text=True, env=env, check=False)
                self.assertEqual(chk.returncode, 0, f"JS syntax error in script {idx}: {chk.stderr}")
        self.assertIn("state=${encodeURIComponent(lifecycleActiveFilter", html)

    def test_14_server_side_state_filtering_and_validation(self) -> None:
        data_root = resolve_research_data_root()
        if not (data_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 local archive not present")
        rt = TradeLensAppRuntime()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_api_handler(rt))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?state=ALL&limit=10", timeout=15) as r:
                self.assertEqual(r.status, 200)
                all_body = json.loads(r.read().decode("utf-8"))
                self.assertEqual(all_body["selected_state"], "ALL")
                self.assertEqual(all_body["returned_count"], 10)
                self.assertEqual(all_body["matched_count"], all_body["total_assessed"])
                global_counts = all_body["state_counts"]

            for st_name in ("DEVELOPING", "WEAKENING", "INVALIDATED"):
                with urlopen(
                    f"http://127.0.0.1:{port}/api/opportunities/lifecycle?state={st_name}&limit=5",
                    timeout=15,
                ) as r:
                    self.assertEqual(r.status, 200)
                    b = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(b["selected_state"], st_name)
                    self.assertEqual(b["state_counts"], global_counts)
                    self.assertEqual(b["matched_count"], global_counts[st_name])
                    self.assertEqual(b["returned_count"], min(5, global_counts[st_name]))
                    self.assertGreater(len(b["assessments"]), 0)
                    self.assertTrue(all(a["lifecycle_state"] == st_name for a in b["assessments"]))

            # CONFIRMED has 0 in candidate_34 downtrend, must return 200 with empty assessments and global counts intact
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?state=CONFIRMED&limit=10", timeout=15) as r:
                self.assertEqual(r.status, 200)
                conf_body = json.loads(r.read().decode("utf-8"))
                self.assertEqual(conf_body["selected_state"], "CONFIRMED")
                self.assertEqual(conf_body["matched_count"], 0)
                self.assertEqual(conf_body["returned_count"], 0)
                self.assertEqual(conf_body["assessments"], [])
                self.assertEqual(conf_body["state_counts"], global_counts)

            # Combined state + symbol filter
            with urlopen(
                f"http://127.0.0.1:{port}/api/opportunities/lifecycle?state=DEVELOPING&symbol=3BBLACKBIO",
                timeout=15,
            ) as r:
                self.assertEqual(r.status, 200)
                sym_dev = json.loads(r.read().decode("utf-8"))
                self.assertEqual(sym_dev["matched_count"], 1)
                self.assertEqual(sym_dev["assessments"][0]["symbol"], "3BBLACKBIO")

            with urlopen(
                f"http://127.0.0.1:{port}/api/opportunities/lifecycle?state=INVALIDATED&symbol=3BBLACKBIO",
                timeout=15,
            ) as r:
                self.assertEqual(r.status, 200)
                sym_inv = json.loads(r.read().decode("utf-8"))
                self.assertEqual(sym_inv["matched_count"], 0)
                self.assertEqual(sym_inv["assessments"], [])

            # Invalid state returns HTTP 400
            with self.assertRaises(HTTPError) as ctx:
                urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?state=BOGUS", timeout=10)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_15_pagination_across_pages_and_boundaries(self) -> None:
        data_root = resolve_research_data_root()
        if not (data_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 local archive not present")

        html_path = Path(__file__).resolve().parents[2] / "frontend" / "index.html"
        html = html_path.read_text(encoding="utf-8")
        for tok in (
            "lifecyclePaginationBar",
            "lifecyclePageSizeSelect",
            "lifecyclePageInfo",
            "lifecyclePrevBtn",
            "lifecycleNextBtn",
            "lifecyclePageOffset = 0",
            "&offset=${encodeURIComponent",
        ):
            self.assertIn(tok, html)

        rt = TradeLensAppRuntime()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_api_handler(rt))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            # First, middle, and final pages for INVALIDATED (61 matches -> 25 + 25 + 11)
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?state=INVALIDATED&limit=25&offset=0", timeout=15) as r:
                p1 = json.loads(r.read().decode("utf-8"))
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?state=INVALIDATED&limit=25&offset=25", timeout=15) as r:
                p2 = json.loads(r.read().decode("utf-8"))
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?state=INVALIDATED&limit=25&offset=50", timeout=15) as r:
                p3 = json.loads(r.read().decode("utf-8"))

            self.assertEqual(p1["matched_count"], 61)
            self.assertEqual(p1["returned_count"], 25)
            self.assertFalse(p1["has_prev"])
            self.assertTrue(p1["has_next"])
            self.assertEqual(p1["pagination"]["page"], 1)
            self.assertEqual(p1["pagination"]["total_pages"], 3)

            self.assertEqual(p2["returned_count"], 25)
            self.assertTrue(p2["has_prev"])
            self.assertTrue(p2["has_next"])
            self.assertEqual(p2["pagination"]["page"], 2)

            self.assertEqual(p3["returned_count"], 11)
            self.assertTrue(p3["has_prev"])
            self.assertFalse(p3["has_next"])
            self.assertEqual(p3["pagination"]["page"], 3)

            # Global counts unchanged across pages
            self.assertEqual(p1["state_counts"], p2["state_counts"])
            self.assertEqual(p2["state_counts"], p3["state_counts"])

            # No duplicates or missing records across all 61
            all_syms = [a["symbol"] for a in p1["assessments"] + p2["assessments"] + p3["assessments"]]
            self.assertEqual(len(all_syms), 61)
            self.assertEqual(len(set(all_syms)), 61)

            # Symbol inspection with offset=0 vs offset=5
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?symbol=3BBLACKBIO&offset=0", timeout=15) as r:
                s0 = json.loads(r.read().decode("utf-8"))
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?symbol=3BBLACKBIO&offset=5", timeout=15) as r:
                s5 = json.loads(r.read().decode("utf-8"))
            self.assertEqual(s0["returned_count"], 1)
            self.assertEqual(s5["matched_count"], 1)
            self.assertEqual(s5["returned_count"], 0)
            self.assertEqual(s5["assessments"], [])
            self.assertTrue(s5["has_prev"])
            self.assertFalse(s5["has_next"])

            # Negative offset returns HTTP 400
            with self.assertRaises(HTTPError) as ctx:
                urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?offset=-1", timeout=10)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            srv.shutdown()
            srv.server_close()
