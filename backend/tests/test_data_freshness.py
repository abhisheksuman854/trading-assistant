"""Deterministic tests for Data-Freshness, Price-Provenance, and Reconciliation."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

from backend.app.config.paths import resolve_research_data_root
from backend.app.core.data_freshness import (
    FRESHNESS_STATES,
    classify_price_freshness,
    reconcile_price_observations,
)
from backend.app.core.opportunity_lifecycle import evaluate_opportunity_lifecycle


class TestDataFreshness(unittest.TestCase):
    def test_01_freshness_states_and_never_fabricating_timestamp(self) -> None:
        eod = classify_price_freshness(
            price=373.65,
            source="PUBLIC_NSE_EOD",
            session_date="2026-12-28",
            observation_timestamp=None,
            declared_freshness="HISTORICAL_EOD",
            reference_date=date(2026, 12, 30),
        )
        self.assertEqual(eod["data_freshness"], "HISTORICAL_EOD")
        self.assertIsNone(eod["observation_timestamp"])
        self.assertFalse(eod["is_live_current"])
        self.assertTrue(eod["is_historical_eod"])
        self.assertIn("2026-12-28", eod["staleness_warning"])
        self.assertFalse(eod["order_execution_enabled"])

        # EOD requested as live -> STALE
        eod_as_live = classify_price_freshness(
            price=373.65,
            source="PUBLIC_NSE_EOD",
            session_date="2026-12-28",
            declared_freshness="HISTORICAL_EOD",
            require_live=True,
        )
        self.assertEqual(eod_as_live["data_freshness"], "STALE")
        self.assertFalse(eod_as_live["is_live_current"])

        # LIVE without timestamp -> UNAVAILABLE
        live_no_ts = classify_price_freshness(
            price=294.75,
            source="ANGEL_ONE_WEBSOCKET_V2",
            session_date="2026-12-30",
            observation_timestamp=None,
            declared_freshness="LIVE",
        )
        self.assertEqual(live_no_ts["data_freshness"], "UNAVAILABLE")

        # LIVE with fresh timestamp -> LIVE
        live_ok = classify_price_freshness(
            price=294.75,
            source="ANGEL_ONE_WEBSOCKET_V2",
            session_date="2026-12-30",
            observation_timestamp="2026-12-30T14:48:00+05:30",
            declared_freshness="LIVE",
            age_seconds=2.0,
        )
        self.assertEqual(live_ok["data_freshness"], "LIVE")
        self.assertTrue(live_ok["is_live_current"])

        # Stale live observation
        live_stale = classify_price_freshness(
            price=294.75,
            source="ANGEL_ONE_WEBSOCKET_V2",
            session_date="2026-12-30",
            observation_timestamp="2026-12-30T14:40:00+05:30",
            declared_freshness="LIVE",
            age_seconds=120.0,
        )
        self.assertEqual(live_stale["data_freshness"], "STALE")

        for st in (eod, eod_as_live, live_no_ts, live_ok, live_stale):
            self.assertIn(st["data_freshness"], FRESHNESS_STATES)

    def test_02_conflicting_price_observations_reconciliation(self) -> None:
        eod_cupid = classify_price_freshness(
            price=373.65,
            source="PUBLIC_NSE_EOD",
            session_date="2026-12-28",
            declared_freshness="HISTORICAL_EOD",
        )
        live_cupid = classify_price_freshness(
            price=294.75,
            source="ANGEL_ONE_WEBSOCKET_V2",
            session_date="2026-12-30",
            observation_timestamp="2026-12-30T14:48:00+05:30",
            declared_freshness="LIVE",
        )
        rec = reconcile_price_observations(eod_cupid, live_cupid)
        self.assertFalse(rec["reconciled"])
        self.assertTrue(rec["conflict_detected"])
        self.assertEqual(rec["data_freshness"], "UNAVAILABLE")
        self.assertIn("PRICE_DIVERGENCE_", rec["conflict_reason"])

    def test_03_cupid_real_archive_provenance(self) -> None:
        data_root = resolve_research_data_root()
        if not (data_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 local archive not present")
        res = evaluate_opportunity_lifecycle(data_root, archive_source="candidate_34", symbol="CUPID")
        self.assertEqual(res["status"], "AVAILABLE")
        item = res["assessments"][0]
        prov = item["price_provenance"]
        self.assertEqual(prov["price"], 373.65)
        self.assertEqual(prov["source"], "PUBLIC_NSE_EOD")
        self.assertEqual(prov["exchange_session_date"], "2026-12-28")
        self.assertEqual(prov["data_freshness"], "HISTORICAL_EOD")
        self.assertIsNone(prov["observation_timestamp"])
        self.assertFalse(prov["is_live_current"])
        self.assertFalse(item["order_execution_enabled"])

    def test_04_frontend_provenance_and_js_syntax(self) -> None:
        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn("price_provenance", html)
        self.assertIn("staleness_warning", html)
        scripts = re.findall(r"<script(?![^>]*src=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
        env = dict(os.environ)
        env["PATH"] = f"/opt/homebrew/bin:{env.get('PATH', '')}"
        with tempfile.TemporaryDirectory() as tmp:
            for idx, scr in enumerate(scripts):
                jf = Path(tmp) / f"inline_{idx}.js"
                jf.write_text(scr, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(jf)], capture_output=True, text=True, env=env, check=False)
                self.assertEqual(chk.returncode, 0, f"JS syntax error in script {idx}: {chk.stderr}")
