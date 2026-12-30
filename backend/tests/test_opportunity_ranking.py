"""Deterministic unit, causal-validation, API, and frontend tests for Opportunity Ranking."""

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
from urllib.request import urlopen

from backend.app.config.paths import resolve_research_data_root
from backend.app.core.opportunity_ranking import (
    PRIORITY_GROUPS,
    rank_opportunity_assessments,
    score_opportunity,
    validate_historical_ranking,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler


def _make_item(
    symbol: str,
    *,
    isin: str = "INE000A01018",
    lifecycle_state: str = "DEVELOPING",
    decision_state: str = "WAIT",
    progression_state: str = "IMPROVING",
    freshness: str = "HISTORICAL_EOD",
    regime: str = "DOWNTREND",
    rs_20d: float = 5.0,
    vol_ratio: float = 1.4,
    rsi_14: float = 58.0,
    risk_flags: list = (),
) -> dict:
    return {
        "symbol": symbol,
        "isin": isin,
        "lifecycle_state": lifecycle_state,
        "data_freshness": freshness,
        "data_source": "PUBLIC_NSE_EOD",
        "breakout_status": "APPROACHING_BREAKOUT",
        "market_regime": regime,
        "risk_flags": list(risk_flags),
        "missing_evidence": [],
        "structural_levels": {"last_eod_close": 105.0, "reference_20d_sma": 100.0},
        "indicator_evidence": {
            "rs_vs_nifty_20d_pct": rs_20d,
            "volume_ratio_vs_20d": vol_ratio,
            "rsi_14": rsi_14,
            "turnover_cr": 20.0,
        },
        "decision_timing": {"primary_decision_state": decision_state, "swing": {"decision_state": decision_state}},
        "setup_progression": {"progression_state": progression_state},
    }


class TestOpportunityRanking(unittest.TestCase):
    def test_01_priority_groups_and_separation_from_entry_readiness(self) -> None:
        top = _make_item("TOPCO", lifecycle_state="CONFIRMED", decision_state="ENTRY CONDITIONS MET", regime="UPTREND")
        dev_wait = _make_item("DEVWAIT", lifecycle_state="DEVELOPING", decision_state="WAIT", progression_state="IMPROVING")
        weak = _make_item("WEAKCO", lifecycle_state="WEAKENING", decision_state="THESIS WEAKENING", progression_state="DETERIORATING")
        inv = _make_item("INVCO", lifecycle_state="INVALIDATED", decision_state="THESIS INVALIDATED", progression_state="INVALIDATED")
        ins = _make_item("INSCO", lifecycle_state="INSUFFICIENT_DATA", decision_state="INSUFFICIENT DATA", freshness="UNAVAILABLE")

        ranked, summary = rank_opportunity_assessments([ins, inv, weak, dev_wait, top], market_regime="UPTREND")
        self.assertEqual([x["symbol"] for x in ranked], ["TOPCO", "DEVWAIT", "WEAKCO", "INVCO", "INSCO"])
        self.assertEqual(ranked[0]["opportunity_ranking"]["priority_group"], "Top Opportunities")
        self.assertEqual(ranked[1]["opportunity_ranking"]["priority_group"], "Developing Opportunities")
        # High rank never overrides WAIT
        self.assertEqual(ranked[1]["opportunity_ranking"]["entry_readiness"], "WAIT")
        self.assertEqual(ranked[2]["opportunity_ranking"]["priority_group"], "Watch Carefully")
        self.assertEqual(ranked[3]["opportunity_ranking"]["priority_group"], "Avoid / Invalidated")
        self.assertEqual(ranked[4]["opportunity_ranking"]["priority_group"], "Insufficient Data")
        self.assertEqual(summary["suitable_opportunities_count"], 1)

        for x in ranked:
            r = x["opportunity_ranking"]
            self.assertIn(r["priority_group"], PRIORITY_GROUPS)
            self.assertIsNone(r["calibrated_probability"])
            self.assertIsNone(r["stop_loss_reference"])
            self.assertIsNone(r["target_reference"])
            self.assertFalse(r["order_execution_enabled"])

    def test_02_deterministic_tie_breaking_and_missing_evidence(self) -> None:
        b = _make_item("BETA", isin="INE0002", rs_20d=None, vol_ratio=None, rsi_14=None)
        a = _make_item("ALPHA", isin="INE0001", rs_20d=None, vol_ratio=None, rsi_14=None)
        ranked, _ = rank_opportunity_assessments([b, a], market_regime="DOWNTREND")
        self.assertEqual([x["symbol"] for x in ranked], ["ALPHA", "BETA"])
        self.assertEqual(ranked[0]["opportunity_ranking"]["factor_breakdown"]["relative_strength"], 0.0)
        self.assertEqual(ranked[0]["opportunity_ranking"]["factor_breakdown"]["volume_participation"], 0.0)

    def test_03_no_suitable_opportunities_banner(self) -> None:
        dev = _make_item("DEVCO", lifecycle_state="DEVELOPING", decision_state="SETUP DEVELOPING")
        _, summary = rank_opportunity_assessments([dev], market_regime="DOWNTREND")
        self.assertEqual(summary["suitable_opportunities_count"], 0)
        self.assertFalse(summary["has_suitable_opportunities"])
        self.assertIn("NO SUITABLE OPPORTUNITIES CURRENTLY", summary["suitability_banner"])

    def test_04_historical_ranking_validation_insufficient_and_real_archive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res_empty = validate_historical_ranking(Path(td))
            self.assertEqual(res_empty["status"], "INSUFFICIENT_HISTORY")

        data_root = resolve_research_data_root()
        if not (data_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 local archive not present")
        res_real = validate_historical_ranking(data_root, holding_sessions=5, max_symbols_per_session=15)
        self.assertEqual(res_real["status"], "AVAILABLE")
        self.assertFalse(res_real["order_execution_enabled"])
        self.assertIn("by_market_regime", res_real)

    def test_05_api_pagination_consistency_and_frontend_syntax(self) -> None:
        data_root = resolve_research_data_root()
        if not (data_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 local archive not present")
        rt = TradeLensAppRuntime()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_api_handler(rt))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?limit=25&offset=0", timeout=20) as r:
                p1 = json.loads(r.read().decode("utf-8"))
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?limit=25&offset=25", timeout=20) as r:
                p2 = json.loads(r.read().decode("utf-8"))
            self.assertEqual(p1["ranking_summary"]["suitable_opportunities_count"], 0)
            self.assertIn("NO SUITABLE OPPORTUNITIES CURRENTLY", p1["ranking_summary"]["suitability_banner"])
            ranks_1 = [a["opportunity_ranking"]["rank"] for a in p1["assessments"]]
            ranks_2 = [a["opportunity_ranking"]["rank"] for a in p2["assessments"]]
            self.assertEqual(ranks_1, list(range(1, 26)))
            self.assertEqual(ranks_2, list(range(26, 51)))

            with urlopen(f"http://127.0.0.1:{port}/api/recommendations/equities?limit=5", timeout=20) as r:
                eq = json.loads(r.read().decode("utf-8"))
                self.assertIn("ranking_summary", eq)
                self.assertFalse(eq["ranking_summary"]["order_execution_enabled"])
        finally:
            srv.shutdown()
            srv.server_close()

        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        for tok in ("opportunity_ranking", "Priority Groups", "ranking_explanation"):
            self.assertIn(tok, html)
        scripts = re.findall(r"<script(?![^>]*src=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
        env = dict(os.environ)
        env["PATH"] = f"/opt/homebrew/bin:{env.get('PATH', '')}"
        with tempfile.TemporaryDirectory() as tmp:
            for idx, scr in enumerate(scripts):
                jf = Path(tmp) / f"inline_{idx}.js"
                jf.write_text(scr, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(jf)], capture_output=True, text=True, env=env, check=False)
                self.assertEqual(chk.returncode, 0, f"JS syntax error in script {idx}: {chk.stderr}")
