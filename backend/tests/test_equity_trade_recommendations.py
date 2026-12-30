"""Offline tests for Lesson 11.6.58 NSE Equity Discovery & Recommendation Engine."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.core.equity_recommendations import (
    classify_equity_candidate,
    evaluate_nse_equity_recommendations,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api


def _fixture_candidate(
    *,
    symbol: str = "FIXTURE_EQ",
    last_price: float | None = 500.0,
    breakout_status: str = "CONFIRMED_20D_HIGH_BREAKOUT",
    rs_20d: float = 8.5,
    vol_ratio: float | None = 2.1,
    deliv_pct: float | None = 58.0,
    turnover_cr: float = 25.0,
    risk_flags: list[str] | None = None,
    missing_flags: list[str] | None = None,
    rej_reasons: list[str] | None = None,
    category: str = "CONFIRMED_BREAKOUT",
) -> dict:
    return {
        "symbol": symbol,
        "isin": f"INE000{symbol[:4]}01",
        "exchange": "NSE",
        "sector": "FIXTURE_SECTOR",
        "observation_date": "2026-12-23",
        "data_source": "FIXTURE_EOD",
        "last_price": last_price,
        "daily_change_pct": 3.2,
        "turnover_cr": turnover_cr,
        "sma_20": 470.0,
        "above_20_sma": True,
        "breakout_status": breakout_status,
        "prior_20d_closing_high": 490.0,
        "relative_strength": {"vs_nifty_20d_pct": rs_20d, "vs_nifty_5d_pct": 3.5},
        "volume_confirmation": {"volume_ratio_20d": vol_ratio} if vol_ratio is not None else {},
        "delivery_participation": {"delivery_pct": deliv_pct} if deliv_pct is not None else {},
        "risk_flags": risk_flags or [],
        "missing_data_flags": missing_flags or [],
        "qualification_reasons": ["Fixture breakout"],
        "rejection_reasons": rej_reasons or [],
        "component_scores": {
            "trend_breakout_score": 88.0,
            "candle_quality_score": 82.0,
            "relative_strength_score": 85.0,
            "volume_confirmation_score": 80.0 if vol_ratio is not None else None,
            "delivery_participation_score": 70.0 if deliv_pct is not None else None,
        },
        "risk_penalty": 0.0,
        "evidence_completeness_pct": 90.0,
        "category": category,
    }


class TestEquityTradeRecommendations(unittest.TestCase):
    def test_01_buy_watch_no_trade_insufficient_and_unavailable_decisions(self) -> None:
        # BUY in UPTREND
        buy_res = classify_equity_candidate(_fixture_candidate(symbol="ALPHA"), market_regime="UPTREND")
        self.assertEqual(buy_res["decision"], "BUY")
        self.assertIsNone(buy_res["stop_loss_reference"])
        self.assertIsNone(buy_res["target_reference"])
        self.assertIsNone(buy_res["ranking"]["calibrated_probability"])
        self.assertEqual(buy_res["structural_levels"]["level_semantics"], "HISTORICAL_EOD_REFERENCE_ONLY_NOT_ORDER_PRICES")

        # WATCH in DOWNTREND (never forces BUY)
        watch_res = classify_equity_candidate(_fixture_candidate(symbol="ALPHA"), market_regime="DOWNTREND")
        self.assertEqual(watch_res["decision"], "WATCH")

        # WATCH when approaching breakout
        app_res = classify_equity_candidate(
            _fixture_candidate(symbol="BETA", breakout_status="APPROACHING_BREAKOUT", category="EARLY_STRENGTH"),
            market_regime="UPTREND",
        )
        self.assertEqual(app_res["decision"], "WATCH")

        # NO_TRADE on low liquidity / rejection
        rej_res = classify_equity_candidate(
            _fixture_candidate(symbol="ILLIQ", risk_flags=["LOW_LIQUIDITY"], rej_reasons=["Low turnover"], category="REJECTED"),
            market_regime="UPTREND",
        )
        self.assertEqual(rej_res["decision"], "NO_TRADE")

        # INSUFFICIENT_HISTORY
        insuff_res = classify_equity_candidate(
            _fixture_candidate(symbol="NEWIPO", missing_flags=["INSUFFICIENT_20D_HISTORY"], category="REJECTED"),
            market_regime="UPTREND",
        )
        self.assertEqual(insuff_res["decision"], "INSUFFICIENT_HISTORY")

        # UNAVAILABLE on missing price
        unavail_res = classify_equity_candidate(
            _fixture_candidate(symbol="NOPX", last_price=None),
            market_regime="UPTREND",
        )
        self.assertEqual(unavail_res["decision"], "UNAVAILABLE")

    def test_02_unavailable_volume_is_not_fabricated_as_zero(self) -> None:
        res = classify_equity_candidate(
            _fixture_candidate(symbol="NOVOL", vol_ratio=None, deliv_pct=None),
            market_regime="UPTREND",
        )
        self.assertIsNone(res["ranking"]["volume_participation"])
        self.assertEqual(res["ranking"]["volume_participation_status"], "UNAVAILABLE")
        self.assertIsNone(res["indicator_evidence"]["volume_ratio_vs_20d"])

    def test_03_empty_or_unavailable_archive_returns_safe_empty_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = evaluate_nse_equity_recommendations(Path(td), archive_source="candidate_34")
            self.assertEqual(res["status"], "UNAVAILABLE")
            self.assertEqual(res["buy_candidates"], [])
            self.assertFalse(res["order_execution_enabled"])
            self.assertIsNotNone(res["no_actionable_reason"])

    def test_04_api_endpoint_zero_network_redaction_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = TradeLensAppRuntime(
                state_dir=Path(td) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(td) / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": td,
                    "ANGEL_ONE_API_KEY": "TOP_SECRET_EQUITY_KEY",
                },
            )
            handler_cls = make_api_handler(rt)
            with patch("urllib.request.urlopen") as mock_open:
                st, data = _dispatch_api(handler_cls, "GET", "/api/recommendations/equities?limit=5")
                self.assertEqual(st, 200)
                self.assertFalse(data["order_execution_enabled"])
                self.assertTrue(data["research_only"])
                self.assertNotIn("TOP_SECRET_EQUITY_KEY", json.dumps(data))

                st_bad, _ = _dispatch_api(handler_cls, "GET", "/api/recommendations/equities?limit=999")
                self.assertEqual(st_bad, 400)
                mock_open.assert_not_called()

    def test_05_frontend_equity_panel_and_all_inline_js_syntax(self) -> None:
        html = Path("frontend/index.html").read_text(encoding="utf-8")
        for tok in (
            "equityRecommendationPanel",
            "equityRecFreshnessBadge",
            "equityRecRegimeBadge",
            "equityRecCoverageBadge",
            "equityRecSummaryBanner",
            "equityRecCards",
            "equityRecValidationBar",
            "loadEquityRecommendations",
            "renderEquityRecommendations",
            "/api/recommendations/equities",
        ):
            self.assertIn(tok, html)

        scripts = re.findall(r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
        self.assertGreaterEqual(len(scripts), 2)
        for i, s in enumerate(scripts):
            with tempfile.TemporaryDirectory() as td:
                jf = Path(td) / f"eq_{i}.mjs"
                jf.write_text(s, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(jf)], capture_output=True, text=True, check=False)
                self.assertEqual(chk.returncode, 0, f"Frontend inline script[{i}] syntax error:\n{chk.stderr}")

    def test_06_include_walkforward_flag_and_dataset_wiring(self) -> None:
        fake_scan = {
            "status": "AVAILABLE",
            "freshness_status": "HISTORICAL_EOD",
            "session_date": "2026-12-23",
            "market_overview": {"regime": {"regime": "DOWNTREND"}, "coverage": {"session_count": 34}},
            "summary_counts": {"total_instruments": 1, "eligible_evaluated": 1},
            "candidates": [_fixture_candidate(symbol="ALPHA")],
            "early_strength_candidates": [],
            "failure_risk_candidates": [],
            "weak_or_deteriorating_candidates": [],
            "rejected_candidates": [],
        }
        fake_ds = {
            "session_dates": ["2026-11-04", "2026-12-23"],
            "bars_by_isin_date": {"INE0001": {}},
            "indices_by_name_date": {"Nifty 50": {}},
            "delivery_records": [{"symbol": "ALPHA"}],
        }
        fake_wf = {
            "status": "AVAILABLE",
            "holding_sessions": 5,
            "round_trip_cost_bps": 20.0,
            "total_signals": 10,
            "resolved_trades": 8,
        }

        with tempfile.TemporaryDirectory() as td:
            rt = TradeLensAppRuntime(
                state_dir=Path(td) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(td) / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": td,
                },
            )
            handler_cls = make_api_handler(rt)

            # 1. include_walkforward=0 must not call run_scanner_walkforward_evaluation
            with patch("backend.app.core.equity_recommendations.scan_public_nse_eod", return_value=fake_scan), patch(
                "backend.app.core.equity_recommendations.run_scanner_walkforward_evaluation"
            ) as mock_wf:
                st0, d0 = _dispatch_api(handler_cls, "GET", "/api/recommendations/equities?limit=5&include_walkforward=0")
                self.assertEqual(st0, 200)
                mock_wf.assert_not_called()
                self.assertEqual(d0["historical_validation"]["status"], "AVAILABLE_ON_REQUEST")

            # 2. include_walkforward=1 must load dataset and pass exact kwargs
            with patch("backend.app.core.equity_recommendations.scan_public_nse_eod", return_value=fake_scan), patch(
                "backend.app.core.equity_recommendations._load_nse_eod_dataset", return_value=fake_ds
            ) as mock_ds, patch(
                "backend.app.core.equity_recommendations.run_scanner_walkforward_evaluation", return_value=fake_wf
            ) as mock_wf:
                st1, d1 = _dispatch_api(handler_cls, "GET", "/api/recommendations/equities?limit=5&include_walkforward=1")
                self.assertEqual(st1, 200)
                mock_ds.assert_called_once()
                mock_wf.assert_called_once_with(
                    session_dates=fake_ds["session_dates"],
                    bars_by_isin_date=fake_ds["bars_by_isin_date"],
                    indices_by_name_date=fake_ds["indices_by_name_date"],
                    delivery_records=fake_ds["delivery_records"],
                    holding_sessions=5,
                    round_trip_cost_bps=20.0,
                    min_turnover_cr=1.0,
                )
                self.assertEqual(d1["historical_validation"]["status"], "AVAILABLE")
                self.assertEqual(d1["historical_validation"]["resolved_trades"], 8)


if __name__ == "__main__":
    unittest.main()
