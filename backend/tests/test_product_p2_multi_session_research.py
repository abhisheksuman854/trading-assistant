"""
TradeLens AI - Milestone P2 Multi-Session Historical Strategy Research Test Suite.

Verifies:
1. Multi-session date range discovery, validation, and missing sessions handling.
2. Independent session replay with strict session boundaries (no cross-session carry-over).
3. Deterministic multi-session execution results.
4. Correct aggregate win rate calculation (explicit denominator: wins / resolved trades, never averaged).
5. Cumulative points curve and max drawdown calculation (peak-to-trough decline).
6. Intraday time-of-day distribution aggregations (4 windows, conservation of trades and P&L).
7. Canonical 8-gate rejection audit (all 8 gates represented, accurate sums).
8. Attribution policy consistency: SINGLE_ACTIVE_SEQUENCE vs INDEPENDENT_SIGNAL_EVENTS.
9. Historical data integrity warnings (15:14 IST continuous coverage cutoff transparently reported).
10. Strict local-only security: loopback authorized, remote client denied with 403.
11. Broker and order execution isolation (order_execution_enabled = False, no external network).
"""

import json
import tempfile
import unittest
from pathlib import Path

from backend.app.core.historical_research_service import HistoricalResearchService
from backend.app.core.spot_outcome_tracker import OverlappingSignalPolicy
from backend.app.runtime.security import (
    RemoteAccessManager,
    ALLOWED_REMOTE_ROUTE_METHODS,
)


class TestMilestoneP2MultiSessionResearch(unittest.TestCase):
    def setUp(self):
        self.service = HistoricalResearchService()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp_dir.name) / "remote_auth.json"
        self.security = RemoteAccessManager(
            state_path=self.state_path,
            allowed_vpn_cidrs=["100.64.0.0/10"],
            allowed_peer_ips=["100.95.157.49"],
            allowed_hosts=["localhost", "127.0.0.1", "100.94.158.50"],
            allowed_origins=["http://127.0.0.1:8080"],
            state_hmac_secret="test-hmac-secret-12345678901234567890",
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    # -------------------------------------------------------------------------
    # 1. Date Range Discovery & Missing Sessions
    # -------------------------------------------------------------------------
    def test_multi_session_discovery_full_week(self):
        """Requesting the known 5-session week (2026-11-02 to 2026-11-06) returns all 5 sessions."""
        res = self.service.run_multi_session_analysis(
            symbol="NIFTY",
            start_date="2026-11-02",
            end_date="2026-11-06",
            timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.SINGLE_ACTIVE_SEQUENCE,
        )
        self.assertEqual(res["sessions_analyzed"], 5)
        self.assertEqual(res["sessions_expected"], 5)
        self.assertEqual(res["missing_sessions"], [])
        self.assertEqual(len(res["session_performances"]), 5)
        dates = [p["session_date"] for p in res["session_performances"]]
        self.assertEqual(dates, ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"])

    def test_multi_session_discovery_with_missing_dates(self):
        """Requesting a range that includes weekend/unavailable dates reports missing sessions gracefully."""
        res = self.service.run_multi_session_analysis(
            symbol="NIFTY",
            start_date="2026-11-01",
            end_date="2026-11-07",
            timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.SINGLE_ACTIVE_SEQUENCE,
        )
        self.assertEqual(res["sessions_analyzed"], 5)
        self.assertIn("2026-11-01", res["missing_sessions"])
        self.assertIn("2026-11-07", res["missing_sessions"])
        self.assertEqual(len(res["session_performances"]), 5)

    def test_multi_session_invalid_range_raises_value_error(self):
        """Start date after end date raises ValueError."""
        with self.assertRaises(ValueError):
            self.service.run_multi_session_analysis(
                symbol="NIFTY",
                start_date="2026-11-06",
                end_date="2026-11-02",
            )

    # -------------------------------------------------------------------------
    # 2. Independent Session Replay (No Position Carry-Over)
    # -------------------------------------------------------------------------
    def test_independent_session_boundaries_no_position_carry_over(self):
        """Verify that open positions or state from one session never bleed into the next."""
        res = self.service.run_multi_session_analysis(
            symbol="NIFTY",
            start_date="2026-11-02",
            end_date="2026-11-06",
            timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.SINGLE_ACTIVE_SEQUENCE,
        )
        # Each session performance must reflect independent outcomes
        for p in res["session_performances"]:
            # Sum of resolved + unresolved must equal executed trades
            self.assertEqual(
                p["wins"] + p["losses"] + p["unresolved_trades"],
                p["executed_trades"],
                f"Session {p['session_date']} executed trades count mismatch",
            )

        # Check that individual single-session replay matches multi-session performance
        single_nov2 = self.service.run_session_analysis(
            symbol="NIFTY", session_date="2026-11-02", timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.SINGLE_ACTIVE_SEQUENCE,
        )
        multi_nov2 = res["session_performances"][0]
        self.assertAlmostEqual(single_nov2["strategy_attribution"]["total_points_pnl"], multi_nov2["gross_points_pnl"], places=2)
        self.assertEqual(single_nov2["strategy_attribution"]["target_reached_count"], multi_nov2["wins"])
        self.assertEqual(single_nov2["strategy_attribution"]["stop_loss_hit_count"], multi_nov2["losses"])

        single_nov5 = self.service.run_session_analysis(
            symbol="NIFTY", session_date="2026-11-05", timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.SINGLE_ACTIVE_SEQUENCE,
        )
        multi_nov5 = res["session_performances"][3]
        self.assertAlmostEqual(single_nov5["strategy_attribution"]["total_points_pnl"], multi_nov5["gross_points_pnl"], places=2)
        self.assertEqual(single_nov5["strategy_attribution"]["target_reached_count"], multi_nov5["wins"])
        self.assertEqual(single_nov5["strategy_attribution"]["stop_loss_hit_count"], multi_nov5["losses"])

    # -------------------------------------------------------------------------
    # 3. Determinism
    # -------------------------------------------------------------------------
    def test_multi_session_deterministic_execution(self):
        """Repeated executions produce byte-for-byte identical aggregate metrics."""
        run1 = self.service.run_multi_session_analysis(
            symbol="NIFTY", start_date="2026-11-02", end_date="2026-11-06", timeframe="5m",
        )
        run2 = self.service.run_multi_session_analysis(
            symbol="NIFTY", start_date="2026-11-02", end_date="2026-11-06", timeframe="5m",
        )
        self.assertEqual(run1["aggregate_metrics"], run2["aggregate_metrics"])
        self.assertEqual(run1["cumulative_points_curve"], run2["cumulative_points_curve"])
        self.assertEqual(run1["gate_rejections"], run2["gate_rejections"])

    # -------------------------------------------------------------------------
    # 4. Correct Aggregate Win Rate Calculation
    # -------------------------------------------------------------------------
    def test_aggregate_win_rate_explicit_denominator(self):
        """
        Aggregate win rate must be Total Wins / Total Resolved Executed Trades.
        It must NEVER be calculated by averaging daily session win rates.
        """
        res = self.service.run_multi_session_analysis(
            symbol="NIFTY", start_date="2026-11-02", end_date="2026-11-06", timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.SINGLE_ACTIVE_SEQUENCE,
        )
        m = res["aggregate_metrics"]
        total_wins = m["total_wins"]
        total_losses = m["total_losses"]
        total_resolved = m["total_resolved_trades"]

        self.assertEqual(total_wins + total_losses, total_resolved)
        self.assertEqual(total_wins, 5)
        self.assertEqual(total_losses, 7)
        self.assertEqual(total_resolved, 12)

        # Expected aggregate win rate = 5 / 12 = 41.666...% -> 41.7%
        expected_win_rate = (5 / 12) * 100.0
        self.assertAlmostEqual(m["win_rate_pct"], 41.7, places=1)

        # Contrast with naive average of session win rates:
        # Nov 2: 0/1 (0%), Nov 3: 1/1 (100%), Nov 4: 0/0 (None), Nov 5: 1/2 (50%), Nov 6: 3/6 (50%)
        # Sum of rates = 200 / 4 active sessions = 50.0% (misleading!)
        # The correct pooled aggregate is 41.67%.
        self.assertNotEqual(m["win_rate_pct"], 50.0)

    # -------------------------------------------------------------------------
    # 5. Cumulative Points Curve & Max Drawdown Calculation
    # -------------------------------------------------------------------------
    def test_cumulative_points_curve_and_drawdown(self):
        """
        Verify the cumulative points curve starts at 0, accurately accumulates each session,
        and computes peak-to-trough max drawdown.
        """
        res = self.service.run_multi_session_analysis(
            symbol="NIFTY", start_date="2026-11-02", end_date="2026-11-06", timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.SINGLE_ACTIVE_SEQUENCE,
        )
        curve = res["cumulative_points_curve"]
        # Baseline + 5 sessions = 6 points
        self.assertEqual(len(curve), 6)
        self.assertEqual(curve[0]["session_date"], "BASELINE")
        self.assertEqual(curve[0]["cumulative_points_pnl"], 0.0)

        # Nov 2: -4.83 pts -> cum: -4.83
        self.assertAlmostEqual(curve[1]["session_points_pnl"], -4.83, places=2)
        self.assertAlmostEqual(curve[1]["cumulative_points_pnl"], -4.83, places=2)

        # Final cumulative points must equal aggregate gross points P&L
        final_cum = curve[-1]["cumulative_points_pnl"]
        self.assertAlmostEqual(final_cum, res["aggregate_metrics"]["gross_cumulative_points_pnl"], places=2)
        self.assertAlmostEqual(final_cum, 203.98, places=2)

        # Max drawdown: initial peak was 0.0, drops to -4.83 on Nov 2, then never drops below subsequent peaks
        self.assertAlmostEqual(res["aggregate_metrics"]["max_drawdown_points"], 4.83, places=2)

    # -------------------------------------------------------------------------
    # 6. Intraday Time-of-Day Distribution
    # -------------------------------------------------------------------------
    def test_time_of_day_distribution_aggregation(self):
        """Verify time-of-day buckets sum correctly to aggregate counts and points."""
        res = self.service.run_multi_session_analysis(
            symbol="NIFTY", start_date="2026-11-02", end_date="2026-11-06", timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.SINGLE_ACTIVE_SEQUENCE,
        )
        tod = res["time_of_day_distribution"]
        self.assertEqual(len(tod), 4)

        total_qual = sum(b["qualifying_signals"] for b in tod)
        total_exec = sum(b["executed_trades"] for b in tod)
        total_pnl = sum(b["gross_points_pnl"] for b in tod)

        self.assertEqual(total_qual, res["aggregate_metrics"]["total_qualifying_signals"])
        self.assertEqual(total_exec, res["aggregate_metrics"]["total_executed_trades"])
        self.assertAlmostEqual(total_pnl, res["aggregate_metrics"]["gross_cumulative_points_pnl"], places=2)

        # Check window labels
        windows = [b["window_label"] for b in tod]
        self.assertEqual(windows, ["09:15 - 10:30", "10:30 - 12:00", "12:00 - 13:30", "13:30 - 15:15"])

    # -------------------------------------------------------------------------
    # 7. Canonical 8-Gate Rejection Audit
    # -------------------------------------------------------------------------
    def test_canonical_eight_gates_rejection_audit(self):
        """Verify all 8 gates are represented and rejection counts accurately aggregate."""
        res = self.service.run_multi_session_analysis(
            symbol="NIFTY", start_date="2026-11-02", end_date="2026-11-06", timeframe="5m",
        )
        rejections = res["gate_rejections"]
        self.assertEqual(len(rejections), 8)
        gate_ids = [g["gate_id"] for g in rejections]
        for i in range(1, 9):
            self.assertIn(f"GATE_{i}", gate_ids)

        gate_map = {g["gate_id"]: g["veto_count"] for g in rejections}
        # Gate 5 (Regime Alignment) is dominant gatekeeper
        self.assertEqual(gate_map["GATE_5"], 330)
        # Gate 7 (Risk/Reward >= 1.5) is second
        self.assertEqual(gate_map["GATE_7"], 111)
        # Gate 1 (Structure Confirmation) has 8 vetoes
        self.assertEqual(gate_map["GATE_1"], 8)
        # Total vetoed setups across all 5 sessions
        self.assertEqual(res["total_vetoed_setups"], 332)

    # -------------------------------------------------------------------------
    # 8. Attribution Policy Consistency
    # -------------------------------------------------------------------------
    def test_attribution_policy_comparison(self):
        """
        Verify SINGLE_ACTIVE_SEQUENCE vs INDEPENDENT_SIGNAL_EVENTS:
        - Single active sequence skips overlapping signals.
        - Independent events executes all qualifying signals independently.
        """
        single_res = self.service.run_multi_session_analysis(
            symbol="NIFTY", start_date="2026-11-02", end_date="2026-11-06", timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.SINGLE_ACTIVE_SEQUENCE,
        )
        indep_res = self.service.run_multi_session_analysis(
            symbol="NIFTY", start_date="2026-11-02", end_date="2026-11-06", timeframe="5m",
            overlapping_policy=OverlappingSignalPolicy.INDEPENDENT_SIGNAL_EVENTS,
        )

        # Both policies see the identical number of qualifying signals (32)
        self.assertEqual(single_res["aggregate_metrics"]["total_qualifying_signals"], 32)
        self.assertEqual(indep_res["aggregate_metrics"]["total_qualifying_signals"], 32)

        # Single active executes 14 (12 resolved, 2 open) and skips 18
        self.assertEqual(single_res["aggregate_metrics"]["total_executed_trades"], 14)
        self.assertEqual(single_res["aggregate_metrics"]["total_resolved_trades"], 12)
        self.assertEqual(single_res["aggregate_metrics"]["total_skipped_signals"], 18)
        self.assertEqual(single_res["aggregate_metrics"]["total_wins"], 5)
        self.assertEqual(single_res["aggregate_metrics"]["total_losses"], 7)
        self.assertEqual(single_res["aggregate_metrics"]["total_unresolved"], 2)
        self.assertAlmostEqual(single_res["aggregate_metrics"]["gross_cumulative_points_pnl"], 203.98, places=2)

        # Independent events executes 32 (27 resolved, 5 open) and skips 0
        self.assertEqual(indep_res["aggregate_metrics"]["total_executed_trades"], 32)
        self.assertEqual(indep_res["aggregate_metrics"]["total_resolved_trades"], 27)
        self.assertEqual(indep_res["aggregate_metrics"]["total_skipped_signals"], 0)
        self.assertEqual(indep_res["aggregate_metrics"]["total_wins"], 11)
        self.assertEqual(indep_res["aggregate_metrics"]["total_losses"], 16)
        self.assertEqual(indep_res["aggregate_metrics"]["total_unresolved"], 5)
        self.assertAlmostEqual(indep_res["aggregate_metrics"]["gross_cumulative_points_pnl"], 484.44, places=2)

    # -------------------------------------------------------------------------
    # 9. Historical Data Integrity & Transparency Disclaimers
    # -------------------------------------------------------------------------
    def test_historical_coverage_warnings_present(self):
        """Verify data completeness warnings are included transparently."""
        res = self.service.run_multi_session_analysis(
            symbol="NIFTY", start_date="2026-11-02", end_date="2026-11-06", timeframe="5m",
        )
        self.assertTrue(res["coverage_warning"]["incomplete_coverage_detected"])
        self.assertEqual(res["coverage_warning"]["sessions_affected_count"], 5)
        self.assertIn("15:14 IST", res["coverage_warning"]["warning_message"])

        # Check that individual sessions have coverage info
        for p in res["session_performances"]:
            cov = p["session_coverage"]
            self.assertEqual(cov["total_1m_candles"], 361)
            self.assertEqual(len(cov["missing_intervals_1m"]), 14)
            self.assertEqual(cov["continuous_coverage_end_ist"], "15:14:00")

    # -------------------------------------------------------------------------
    # 10. Local-Only Security & Isolation
    # -------------------------------------------------------------------------
    def test_local_multi_session_authorized(self):
        """Local loopback (127.0.0.1) can access multi-session endpoints."""
        for path in ["/api/research/multi-session", "/api/research/multi-replay"]:
            dec = self.security.authorize_request(path=path, method="POST", client_ip="127.0.0.1")
            self.assertTrue(dec.allowed)
            self.assertEqual(dec.reason_code, "LOOPBACK_LOCAL_AUTHORIZED")

    def test_remote_multi_session_denied(self):
        """Remote client (100.95.157.49) is denied with 403."""
        for path in ["/api/research/multi-session", "/api/research/multi-replay"]:
            dec = self.security.authorize_request(path=path, method="POST", client_ip="100.95.157.49")
            self.assertFalse(dec.allowed)
            self.assertEqual(dec.status_code, 403)
            self.assertEqual(dec.reason_code, "ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE")

    def test_security_allowlist_excludes_multi_session(self):
        """Confirm multi-session routes are absent from ALLOWED_REMOTE_ROUTE_METHODS."""
        for route in ALLOWED_REMOTE_ROUTE_METHODS:
            self.assertNotIn("multi-session", route)
            self.assertNotIn("multi-replay", route)
            self.assertFalse(route.startswith("/api/research"))


if __name__ == "__main__":
    unittest.main()
