from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.core.equity_recommendations import evaluate_nse_equity_recommendations
from backend.app.main import TradeLensAppRuntime


def _make_raw_candidate(
    symbol: str,
    isin: str,
    *,
    breakout_status: str = "REJECTED",
    data_status: str = "AVAILABLE",
    rs_20d: float = -10.0,
    vol_ratio: float = 1.5,
    delivery_pct: float = 45.0,
    turnover_cr: float = 15.0,
    close: float = 100.0,
) -> dict:
    is_avail = data_status == "AVAILABLE"
    return {
        "symbol": symbol,
        "isin": isin,
        "series": "EQ",
        "exchange": "NSE",
        "data_status": data_status,
        "category": "STRONG_CANDIDATE" if breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT" else "WEAK_OR_DETERIORATING",
        "observation_date": "2027-01-01",
        "last_price": close if is_avail else None,
        "daily_change_pct": -1.0,
        "turnover_cr": turnover_cr,
        "breakout_status": breakout_status,
        "qualification_reasons": ["TEST_QUAL"] if breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT" else [],
        "rejection_reasons": [] if breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT" else (["TEST_REJECTED"] if is_avail else ["INSUFFICIENT_HISTORY"]),
        "risk_flags": [] if is_avail else ["INSUFFICIENT_HISTORY"],
        "missing_data_flags": [] if is_avail else ["INSUFFICIENT_20D_HISTORY"],
        "relative_strength": {
            "rs_vs_nifty_20d_pct": rs_20d,
            "rs_vs_nifty_5d_pct": rs_20d / 2.0,
        },
        "volume_confirmation": {
            "ratio_vs_20d": vol_ratio,
        },
        "delivery_participation": {
            "delivery_pct": delivery_pct,
        },
        "indicators": {
            "close": close,
            "sma_20": close * (0.95 if breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT" else 1.05),
            "above_20_sma": breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT",
            "avg_turnover_cr_20d": turnover_cr,
        },
        "ranking": {
            "composite_rank_score": 50.0 + rs_20d,
        },
        "history_sessions": 38 if is_avail else 5,
    }


def _make_mock_scan() -> dict:
    watch = [
        _make_raw_candidate(
            f"WATCH{i:02d}",
            f"INE000W{i:04d}",
            breakout_status="CONFIRMED_20D_HIGH_BREAKOUT",
            rs_20d=25.0 - i * 0.2,
            close=500.0 + i,
        )
        for i in range(25)
    ]
    rejected = [
        _make_raw_candidate(
            f"REJ{i:02d}",
            f"INE000R{i:04d}",
            breakout_status="REJECTED",
            rs_20d=-1.0 - i * 0.5,
            vol_ratio=2.5,
            delivery_pct=60.0,
            turnover_cr=30.0,
            close=200.0 + i,
        )
        for i in range(24)
    ]
    # Put AONESTEELS with lower turnover/delivery/RS so it is strictly outside limit=20.
    rejected.append(
        _make_raw_candidate(
            "AONESTEELS",
            "INE012A01025",
            breakout_status="REJECTED",
            rs_20d=-37.88,
            vol_ratio=1.1,
            delivery_pct=20.0,
            turnover_cr=2.0,
            close=322.45,
        )
    )
    rejected.append(
        _make_raw_candidate(
            "LOWHIST",
            "INE999L01011",
            breakout_status="INSUFFICIENT_HISTORY",
            data_status="INSUFFICIENT_HISTORY",
            close=110.0,
        )
    )
    return {
        "status": "AVAILABLE",
        "session_date": "2027-01-01",
        "freshness_status": "HISTORICAL_EOD",
        "market_overview": {
            "regime": {"regime": "DOWNTREND"},
            "coverage": {
                "earliest_session": "2026-11-08",
                "latest_session": "2027-01-01",
                "session_count": 38,
            },
        },
        "summary_counts": {
            "total_instruments": len(watch) + len(rejected),
            "eligible_evaluated": len(watch) + len(rejected),
            "confirmed_breakouts": len(watch),
            "approaching_breakouts": 0,
            "rejected_or_insufficient": len(rejected),
        },
        "candidates": watch,
        "early_strength_candidates": [],
        "failure_risk_candidates": [],
        "weak_or_deteriorating_candidates": rejected,
        "rejected_candidates": [],
    }


class TestEquityFullUniverseSearch(unittest.TestCase):
    def test_search_finds_stock_outside_initial_limit_and_preserves_counts(self) -> None:
        scan = _make_mock_scan()
        with patch("backend.app.core.equity_recommendations.scan_public_nse_eod", return_value=scan):
            base = evaluate_nse_equity_recommendations(Path("/tmp"), limit=20)
            searched = evaluate_nse_equity_recommendations(Path("/tmp"), limit=20, search="  aonesteels  ")

        # Confirm AONESTEELS is absent from the initial 20 rejected_samples slice.
        initial_symbols = {c["symbol"] for c in base["rejected_samples"]}
        self.assertNotIn("AONESTEELS", initial_symbols)

        # Confirm full-universe search finds AONESTEELS with normalized query.
        self.assertEqual(searched["search_query"], "AONESTEELS")
        self.assertEqual(searched["search_status"], "FOUND")
        self.assertEqual(searched["search_match_count"], 1)
        self.assertEqual(searched["search_results"][0]["symbol"], "AONESTEELS")
        self.assertIn("multi_horizon", searched["search_results"][0])
        self.assertIn("opportunity_ranking", searched["search_results"][0])

        # Existing counts, slices, and ranking remain identical.
        self.assertEqual(searched["decision_counts"], base["decision_counts"])
        self.assertEqual(searched["buy_readiness_funnel"], base["buy_readiness_funnel"])
        self.assertEqual(searched["market_scenario"], base["market_scenario"])
        self.assertEqual(
            [c["symbol"] for c in searched["watch_candidates"]],
            [c["symbol"] for c in base["watch_candidates"]],
        )
        self.assertEqual(
            [c["symbol"] for c in searched["rejected_samples"]],
            [c["symbol"] for c in base["rejected_samples"]],
        )

    def test_search_partial_match_exact_first_and_empty_query(self) -> None:
        scan = _make_mock_scan()
        with patch("backend.app.core.equity_recommendations.scan_public_nse_eod", return_value=scan):
            partial = evaluate_nse_equity_recommendations(Path("/tmp"), limit=5, search="STEEL")
            empty = evaluate_nse_equity_recommendations(Path("/tmp"), limit=5, search="   ")

        self.assertEqual(partial["search_status"], "FOUND")
        self.assertEqual(partial["search_match_count"], 1)
        self.assertEqual(partial["search_results"][0]["symbol"], "AONESTEELS")

        self.assertIsNone(empty["search_query"])
        self.assertIsNone(empty["search_status"])
        self.assertEqual(empty["search_match_count"], 0)
        self.assertEqual(empty["search_results"], [])

    def test_search_not_in_universe_and_data_unavailable_states(self) -> None:
        scan = _make_mock_scan()
        with patch("backend.app.core.equity_recommendations.scan_public_nse_eod", return_value=scan):
            missing = evaluate_nse_equity_recommendations(Path("/tmp"), limit=20, search="ZZZZUNKNOWN")
            unavail = evaluate_nse_equity_recommendations(Path("/tmp"), limit=20, search="LOWHIST")

        self.assertEqual(missing["search_status"], "NOT_IN_EVALUATED_UNIVERSE")
        self.assertEqual(missing["search_match_count"], 0)
        self.assertEqual(missing["search_results"], [])

        self.assertEqual(unavail["search_status"], "DATA_UNAVAILABLE")
        self.assertEqual(unavail["search_match_count"], 1)
        self.assertEqual(unavail["search_results"][0]["symbol"], "LOWHIST")

    def test_runtime_rejects_overly_long_search_query(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            state_dir.mkdir()
            runtime = TradeLensAppRuntime(
                state_dir=state_dir,
                environ=dict(os.environ),
            )
            with self.assertRaises(ValueError):
                runtime.get_equity_recommendations_payload(search="A" * 65)


if __name__ == "__main__":
    unittest.main()
