"""Deterministic unit, causal-validation, API, and frontend tests for Setup Progression."""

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
from backend.app.core.setup_progression import (
    PROGRESSION_STATES,
    _compute_prior_session_snapshot,
    evaluate_setup_progression,
    validate_historical_setup_progression,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler


def _base_lc(**overrides) -> dict:
    base = {
        "symbol": "PROGCO",
        "lifecycle_state": "DEVELOPING",
        "data_freshness": "HISTORICAL_EOD",
        "session_date": "2026-12-28",
        "breakout_status": "APPROACHING_BREAKOUT",
        "market_regime": "DOWNTREND",
        "risk_flags": [],
        "supporting_evidence": ["Holding above 20D SMA"],
        "strengthening_conditions": ["Close above 20D high"],
        "invalidation_conditions": ["Multi-day break below 20D SMA"],
    }
    base.update(overrides)
    return base


class TestSetupProgression(unittest.TestCase):
    def test_01_improving_requires_multiple_dimensions_never_single_indicator(self) -> None:
        # Single improving indicator -> UNCHANGED
        single = evaluate_setup_progression(
            symbol="PROGCO",
            lifecycle_assessment=_base_lc(),
            prior_snapshot={
                "curr_above_sma20": True,
                "prev_above_sma20": True,
                "curr_dist_20d_high_pct": -1.0,
                "prev_dist_20d_high_pct": -2.5,  # improved
                "curr_rsi_14": 54.0,
                "prev_rsi_14": 53.5,  # < +2.0
                "curr_vol_ratio": 1.0,
                "prev_vol_ratio": 1.0,
            },
        )
        self.assertEqual(single["progression_state"], "UNCHANGED")
        self.assertIn("SINGLE_INDICATOR_INSUFFICIENT_FOR_PROMOTION", single["reason_codes"])

        # Multiple improving indicators -> IMPROVING
        multi = evaluate_setup_progression(
            symbol="PROGCO",
            lifecycle_assessment=_base_lc(),
            prior_snapshot={
                "curr_above_sma20": True,
                "prev_above_sma20": False,  # reclaimed SMA20
                "curr_dist_20d_high_pct": -0.5,
                "prev_dist_20d_high_pct": -3.0,  # moved closer
                "curr_rsi_14": 57.0,
                "prev_rsi_14": 52.0,  # strengthened
                "curr_vol_ratio": 1.5,
                "prev_vol_ratio": 1.1,  # expanded
            },
        )
        self.assertEqual(multi["progression_state"], "IMPROVING")
        self.assertIsNone(multi["stop_loss_reference"])
        self.assertIsNone(multi["target_reference"])
        self.assertIsNone(multi["calibrated_probability"])
        self.assertFalse(multi["order_execution_enabled"])

    def test_02_deteriorating_invalidated_and_insufficient_evidence(self) -> None:
        det = evaluate_setup_progression(
            symbol="PROGCO",
            lifecycle_assessment=_base_lc(lifecycle_state="WEAKENING"),
            prior_snapshot={
                "curr_above_sma20": True,
                "prev_above_sma20": True,
                "curr_dist_20d_high_pct": -4.0,
                "prev_dist_20d_high_pct": -1.5,
                "curr_rsi_14": 46.0,
                "prev_rsi_14": 51.0,
                "curr_vol_ratio": 0.7,
                "prev_vol_ratio": 1.3,
            },
        )
        self.assertEqual(det["progression_state"], "DETERIORATING")

        inv = evaluate_setup_progression(
            symbol="PROGCO",
            lifecycle_assessment=_base_lc(lifecycle_state="INVALIDATED"),
            prior_snapshot={"curr_above_sma20": False, "prev_above_sma20": False},
        )
        self.assertEqual(inv["progression_state"], "INVALIDATED")

        ins_hist = evaluate_setup_progression(
            symbol="PROGCO",
            lifecycle_assessment=_base_lc(lifecycle_state="INSUFFICIENT_DATA"),
            prior_snapshot=None,
        )
        self.assertEqual(ins_hist["progression_state"], "INSUFFICIENT_EVIDENCE")

        stale = evaluate_setup_progression(
            symbol="PROGCO",
            lifecycle_assessment=_base_lc(data_freshness="STALE"),
            prior_snapshot={"curr_above_sma20": True},
        )
        self.assertEqual(stale["progression_state"], "INSUFFICIENT_EVIDENCE")

    def test_03_no_lookahead_leakage_in_prior_snapshot(self) -> None:
        bars = {}
        for i in range(1, 25):
            d = f"2026-11-{i:02d}"
            bars[d] = {"date": d, "open": 100 + i, "high": 102 + i, "low": 99 + i, "close": 101 + i, "volume": 10000}
        snap_before = _compute_prior_session_snapshot(bars, "2026-11-22")
        # Add extreme future bars after 2026-11-22
        bars["2026-11-23"]["close"] = 99999.0
        bars["2026-11-24"]["close"] = 1.0
        snap_after = _compute_prior_session_snapshot(bars, "2026-11-22")
        self.assertEqual(snap_before, snap_after)

        # Insufficient history (< 21 bars) returns None
        short_bars = {k: v for k, v in list(bars.items())[:15]}
        self.assertIsNone(_compute_prior_session_snapshot(short_bars, "2026-11-15"))

    def test_04_historical_progression_validation_insufficient_and_real_archive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res_empty = validate_historical_setup_progression(Path(td))
            self.assertEqual(res_empty["status"], "INSUFFICIENT_HISTORY")

        data_root = resolve_research_data_root()
        if not (data_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 local archive not present")
        res_real = validate_historical_setup_progression(data_root, lookahead_sessions=5, max_symbols_per_session=20)
        self.assertEqual(res_real["status"], "AVAILABLE")
        self.assertGreater(res_real["total_evaluated"], 0)
        self.assertFalse(res_real["order_execution_enabled"])
        self.assertIn("Insufficient", res_real["sample_size_warning"].replace("insufficient", "Insufficient"))

    def test_05_api_and_frontend_progression_integration(self) -> None:
        data_root = resolve_research_data_root()
        if not (data_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 local archive not present")
        rt = TradeLensAppRuntime()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_api_handler(rt))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/opportunities/lifecycle?limit=10", timeout=20) as r:
                body = json.loads(r.read().decode("utf-8"))
                self.assertFalse(body["order_execution_enabled"])
                for a in body["assessments"]:
                    sp = a["setup_progression"]
                    self.assertIn(sp["progression_state"], PROGRESSION_STATES)
                    self.assertIsNone(sp["stop_loss_reference"])
                    self.assertIsNone(sp["target_reference"])
                    self.assertIsNone(sp["calibrated_probability"])
                    self.assertFalse(sp["order_execution_enabled"])
        finally:
            srv.shutdown()
            srv.server_close()

        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        for tok in ("setup_progression", "Setup progression:", "Improving signals (completed sessions):"):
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
