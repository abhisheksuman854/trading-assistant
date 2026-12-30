"""Offline tests for Lesson 11.6.60 historical strategy failure attribution."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.app.core.market_scanner import (
    OBS_UNAVAILABLE,
    _load_nse_eod_dataset,
    run_scanner_walkforward_evaluation,
)
from backend.app.core.walkforward_attribution import analyze_walkforward_failure_attribution
from backend.tests.test_market_scanner import _seed_scanner_eod_archive


class TestWalkforwardAttribution(unittest.TestCase):
    def test_01_cohorts_reconcile_without_double_counting_and_match_walkforward(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_scanner_eod_archive(root, num_sessions=60)
            loaded = _load_nse_eod_dataset(root)
            kw = dict(
                session_dates=loaded["session_dates"],
                bars_by_isin_date=loaded["bars_by_isin_date"],
                indices_by_name_date=loaded["indices_by_name_date"],
                delivery_records=loaded["delivery_records"],
                holding_sessions=5,
                round_trip_cost_bps=20.0,
            )
            wf = run_scanner_walkforward_evaluation(**kw)
            att = analyze_walkforward_failure_attribution(**kw)

            self.assertEqual(att["status"], wf["status"])
            self.assertEqual(att["total_signals"], wf["total_signals"])
            self.assertEqual(att["resolved_trades"], wf["resolved_trades"])
            self.assertEqual(att["unresolved_or_excluded"], wf["unresolved_or_excluded"])

            if wf["status"] == "AVAILABLE":
                self.assertEqual(att["overall"]["profit_factor"], wf["overall_descriptive"]["profit_factor"])
                self.assertEqual(att["overall"]["max_drawdown_pct"], wf["overall_descriptive"]["max_drawdown_pct"])
                self.assertAlmostEqual(
                    att["overall"]["avg_gross_return_pct"] - att["overall"]["avg_net_return_pct"],
                    0.20,
                    places=3,
                )

            # Every dimension's cohort totals must sum to total_signals, resolved_trades, unresolved_or_excluded
            for dim_name, dim_map in att["cohorts"].items():
                self.assertEqual(
                    sum(c["signal_count"] for c in dim_map.values()),
                    att["total_signals"],
                    f"Double count or missing signal in {dim_name}",
                )
                self.assertEqual(
                    sum(c["resolved_count"] for c in dim_map.values()),
                    att["resolved_trades"],
                    f"Resolved mismatch in {dim_name}",
                )
                self.assertEqual(
                    sum(c["excluded_count"] for c in dim_map.values()),
                    att["unresolved_or_excluded"],
                    f"Excluded mismatch in {dim_name}",
                )

            # Short history fails closed
            short_att = analyze_walkforward_failure_attribution(
                session_dates=dates[:12],
                bars_by_isin_date=loaded["bars_by_isin_date"],
                indices_by_name_date=loaded["indices_by_name_date"],
            )
            self.assertEqual(short_att["status"], OBS_UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
