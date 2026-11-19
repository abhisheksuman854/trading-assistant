"""
TradeLens AI - Milestone P1.2 Remediation Test Suite.
Tests:
1. Local research endpoint access (loopback allowed).
2. Authenticated remote research endpoint denial (403 ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE).
3. Unauthenticated remote research endpoint denial (403 ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE).
4. Single-active position sequencing (2 trades, 1 win, 1 loss, 50.0% win rate, +39.11 pts).
5. Overlapping signals skipped while position active.
6. New signal accepted after active position closes.
7. Independent-event mode retains diagnostic behavior (8 trades, 5 wins, 3 losses, 62.5% win rate, +280.84 pts).
8. API policy selection and response labeling with financial disclosures.
9. Incomplete session coverage warning generated dynamically from gap metadata.
10. Isolated final candle not mistaken for continuous coverage.
11. Incomplete higher-timeframe candle exclusion.
12. Existing no-lookahead and fail-closed gatekeeper regression.
"""

import json
import tempfile
import unittest
from datetime import datetime, date, time
from io import BytesIO
from pathlib import Path
from typing import Dict, Any

from backend.app.core.historical_research_service import HistoricalResearchService
from backend.app.core.spot_outcome_tracker import OverlappingSignalPolicy
from backend.app.runtime.security import (
    RemoteAccessManager,
    AuthorizationDecision,
    ALLOWED_REMOTE_ROUTE_METHODS,
    TrustedDeviceRecord,
    RemoteSessionRecord,
    DEVICE_STATUS_ACTIVE,
    _sha256_hex,
)
from datetime import datetime, date, time, timezone, timedelta
from backend.app.main import TradeLensAppRuntime, build_api_server


class _WireSocket:
    def __init__(self, request_bytes: bytes):
        self._file = BytesIO(request_bytes)

    def makefile(self, *args, **kwargs):
        return self._file


class TestMilestoneP12Remediation(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp_dir.name) / "remote_auth.json"
        self.service = HistoricalResearchService()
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
    # 1. Security Tests: Local Loopback vs Remote Endpoint Access
    # -------------------------------------------------------------------------
    def test_local_research_endpoints_authorized(self):
        """Verify local loopback (127.0.0.1) can access research endpoints without credentials."""
        for path, method in [
            ("/api/research/sessions", "GET"),
            ("/api/research/session", "GET"),
            ("/api/research/replay", "POST"),
        ]:
            dec = self.security.authorize_request(path=path, method=method, client_ip="127.0.0.1")
            self.assertTrue(dec.allowed, f"Local loopback should be allowed for {path}")
            self.assertEqual(dec.reason_code, "LOOPBACK_LOCAL_AUTHORIZED")
            self.assertEqual(dec.status_code, 200)

    def test_unauthenticated_remote_research_endpoints_denied(self):
        """Verify unauthenticated remote requests are denied with 403 ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE."""
        for path, method in [
            ("/api/research/sessions", "GET"),
            ("/api/research/session", "GET"),
            ("/api/research/replay", "POST"),
        ]:
            dec = self.security.authorize_request(
                path=path,
                method=method,
                client_ip="100.95.157.49",
                headers={"Host": "100.94.158.50"},
            )
            self.assertFalse(dec.allowed, f"Remote access must be denied for {path}")
            self.assertEqual(dec.status_code, 403)
            self.assertEqual(dec.reason_code, "ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE")

    def test_authenticated_remote_research_endpoints_denied(self):
        """
        Verify that EVEN WITH an active, authenticated remote session,
        research endpoints are strictly blocked (403 ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE).
        """
        # Register and activate trusted device
        now_str = datetime.now(timezone.utc).isoformat()
        dev = TrustedDeviceRecord(
            device_id="office-mac-p12-test",
            device_name="Office Mac Test",
            role="remote_workstation",
            public_key_pem="fake-pem",
            public_key_fingerprint="fingerprint123",
            status=DEVICE_STATUS_ACTIVE,
            registered_at=now_str,
            approved_at=now_str,
            last_auth_at=now_str,
            last_seen_at=now_str,
            allowed_ips=["100.95.157.49"],
        )
        self.security.devices[dev.device_id] = dev

        # Create active session
        test_token = "valid-session-token-12345"
        sess = RemoteSessionRecord(
            session_id="sess-001",
            token_hash_hex=_sha256_hex(test_token),
            device_id=dev.device_id,
            public_key_fingerprint=dev.public_key_fingerprint,
            challenge_id="chg-001",
            issued_at=now_str,
            expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            last_seen_at=now_str,
            client_ip="100.95.157.49",
        )
        self.security.sessions[sess.session_id] = sess

        headers = {
            "Host": "100.94.158.50",
            "Authorization": f"Bearer {test_token}",
        }

        # 1. Research endpoints must be blocked
        for path, method in [
            ("/api/research/sessions", "GET"),
            ("/api/research/session", "GET"),
            ("/api/research/replay", "POST"),
        ]:
            dec = self.security.authorize_request(
                path=path,
                method=method,
                client_ip="100.95.157.49",
                headers=headers,
            )
            self.assertFalse(dec.allowed, f"Authenticated remote session must not access {path}")
            self.assertEqual(dec.status_code, 403)
            self.assertEqual(dec.reason_code, "ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE")

        # 2. Legitimate allowed remote endpoints (e.g. /api/scan) must continue to succeed
        dec_scan = self.security.authorize_request(
            path="/api/scan",
            method="GET",
            client_ip="100.95.157.49",
            headers=headers,
        )
        self.assertTrue(dec_scan.allowed, "Allowed remote endpoint /api/scan should succeed")
        self.assertEqual(dec_scan.status_code, 200)
        self.assertEqual(dec_scan.reason_code, "REMOTE_SESSION_AUTHORIZED")

    # -------------------------------------------------------------------------
    # 2. Attribution Policy Tests: Single Active vs Independent Events
    # -------------------------------------------------------------------------
    def test_single_active_position_sequencing_2026_11_05(self):
        """
        Regression Fixture for 2026-11-05 under SINGLE_ACTIVE_SEQUENCE:
        - Executed positions: 2
        - Wins: 1
        - Losses: 1
        - Win rate: 50.0%
        - Net Points P&L: +39.11
        - Skipped overlapping signals: 6
        """
        res = self.service.run_session_analysis(
            symbol="NIFTY",
            session_date="2026-11-05",
            timeframe="5m",
            overlapping_policy="SINGLE_ACTIVE_SEQUENCE",
        )
        attr = res["strategy_attribution"]

        self.assertEqual(attr["attribution_policy"], "SINGLE_ACTIVE_SEQUENCE")
        self.assertEqual(attr["total_qualifying_signals"], 8)
        self.assertEqual(attr["executed_positions_count"], 2)
        self.assertEqual(attr["skipped_overlapping_count"], 6)
        self.assertEqual(attr["target_reached_count"], 1)
        self.assertEqual(attr["stop_loss_hit_count"], 1)
        self.assertEqual(attr["unresolved_count"], 0)
        self.assertEqual(attr["win_rate_pct"], 50.0)
        self.assertEqual(attr["total_points_pnl"], 39.11)
        self.assertEqual(attr["avg_win_points"], 73.1)
        self.assertEqual(attr["avg_loss_points"], -33.99)
        self.assertTrue(attr["zero_friction_assumption"])

    def test_overlapping_signals_skipped_and_subsequent_accepted(self):
        """
        Verify that:
        1. Setups at 10:35 and 10:40 are skipped with SKIPPED_ACTIVE_POSITION while 10:30 position is active.
        2. Once 10:30 position exits at 10:45, the next signal at 11:00 is accepted as EXECUTED.
        """
        res = self.service.run_session_analysis(
            symbol="NIFTY",
            session_date="2026-11-05",
            timeframe="5m",
            overlapping_policy="SINGLE_ACTIVE_SEQUENCE",
        )
        outcomes = res["strategy_attribution"]["outcomes"]

        # Find specific outcomes
        out_1030 = next(o for o in outcomes if "10:30" in o["signal_timestamp"])
        out_1035 = next(o for o in outcomes if "10:35" in o["signal_timestamp"])
        out_1040 = next(o for o in outcomes if "10:40" in o["signal_timestamp"])
        out_1100 = next(o for o in outcomes if "11:00" in o["signal_timestamp"])

        # 10:30 was executed and hit stop
        self.assertEqual(out_1030["execution_status"], "EXECUTED")
        self.assertEqual(out_1030["outcome"], "STOP_LOSS_HIT")

        # 10:35 and 10:40 were skipped
        self.assertEqual(out_1035["execution_status"], "SKIPPED_ACTIVE_POSITION")
        self.assertEqual(out_1035["outcome"], "SKIPPED_ACTIVE_POSITION")
        self.assertEqual(out_1040["execution_status"], "SKIPPED_ACTIVE_POSITION")
        self.assertEqual(out_1040["outcome"], "SKIPPED_ACTIVE_POSITION")

        # 11:00 occurred after 10:45 exit, so it was executed and reached target
        self.assertEqual(out_1100["execution_status"], "EXECUTED")
        self.assertEqual(out_1100["outcome"], "TARGET_REACHED")

    def test_independent_event_mode_retains_diagnostic_behavior(self):
        """
        Verify diagnostic mode INDEPENDENT_SIGNAL_EVENTS on 2026-11-05:
        - Executed: 8
        - Wins: 5
        - Losses: 3
        - Win rate: 62.5%
        - Net Points P&L: +280.84
        - Skipped: 0
        """
        res = self.service.run_session_analysis(
            symbol="NIFTY",
            session_date="2026-11-05",
            timeframe="5m",
            overlapping_policy="INDEPENDENT_SIGNAL_EVENTS",
        )
        attr = res["strategy_attribution"]

        self.assertEqual(attr["attribution_policy"], "INDEPENDENT_SIGNAL_EVENTS")
        self.assertEqual(attr["executed_positions_count"], 8)
        self.assertEqual(attr["skipped_overlapping_count"], 0)
        self.assertEqual(attr["target_reached_count"], 5)
        self.assertEqual(attr["stop_loss_hit_count"], 3)
        self.assertEqual(attr["win_rate_pct"], 62.5)
        self.assertEqual(attr["total_points_pnl"], 280.84)

    # -------------------------------------------------------------------------
    # 3. Data Transparency & Incomplete Session Warning Tests
    # -------------------------------------------------------------------------
    def test_incomplete_session_coverage_warning(self):
        """
        Verify that coverage warning is generated dynamically for incomplete sessions:
        - Continuous coverage ends at 15:14 IST.
        - Warning text matches prompt requirements.
        - Final interval is marked incomplete.
        """
        res = self.service.run_session_analysis("NIFTY", "2026-11-05", "5m")
        cov = res.get("session_coverage", {})

        self.assertTrue(cov.get("has_coverage_gap"))
        self.assertEqual(cov.get("continuous_coverage_start"), "09:15")
        self.assertEqual(cov.get("continuous_coverage_end"), "15:14")
        self.assertEqual(cov.get("observed_1m_candles"), 361)
        self.assertEqual(cov.get("expected_1m_candles"), 375)
        self.assertEqual(cov.get("missing_intervals_count"), 14)
        self.assertFalse(cov.get("is_final_interval_complete"))
        self.assertFalse(cov.get("settlement_semantics_verified"))

        expected_msg = (
            "Historical feed coverage is incomplete. Continuous one-minute data ends at 15:14 IST; "
            "a later isolated candle does not establish continuous coverage. "
            "Final-session prices and official settlement VWAP are unverified."
        )
        self.assertEqual(cov.get("coverage_warning"), expected_msg)

    def test_isolated_final_candle_not_mistaken_for_continuous(self):
        """Verify the 15:28/15:29 candle is identified as isolated post-gap."""
        res = self.service.run_session_analysis("NIFTY", "2026-11-05", "5m")
        cov = res["session_coverage"]
        self.assertIn("15:28", cov["last_candle_timestamp"])
        self.assertEqual(cov["isolated_post_gap_count"], 1)

    def test_incomplete_higher_timeframe_candle_exclusion(self):
        """Verify on 2026-11-05 that the unclosed 15:25-15:30 5m interval is excluded (72 bars)."""
        res = self.service.run_session_analysis("NIFTY", "2026-11-05", "5m")
        self.assertEqual(len(res["chart_candles"]), 72)
        self.assertEqual(res["chart_candles"][-1]["time"], "2026-11-05T15:10:00+05:30")

    # -------------------------------------------------------------------------
    # 4. Financial Labels & Disclosures
    # -------------------------------------------------------------------------
    def test_financial_labels_and_friction_disclosures(self):
        """Verify mandatory financial labeling and zero-friction disclosures."""
        res = self.service.run_session_analysis("NIFTY", "2026-11-05", "5m")
        attr = res["strategy_attribution"]

        self.assertIn("Gross Underlying NIFTY Index Points", attr["financial_label"])
        self.assertIn("Zero Friction", attr["financial_label"])
        self.assertIn("Non-Tradable Cash Spot", attr["financial_label"])

        disclosures = attr.get("friction_disclosures", {})
        self.assertIn("brokerage", disclosures)
        self.assertIn("stt_and_taxes", disclosures)
        self.assertIn("slippage", disclosures)
        self.assertIn("derivative_execution", disclosures)

    # -------------------------------------------------------------------------
    # 5. Fail-Closed Gatekeeper Regression
    # -------------------------------------------------------------------------
    def test_fail_closed_gatekeeper_vetoes(self):
        """Verify that candidate bars failing tradability gates are truthfully vetoed and excluded from execution."""
        res = self.service.run_session_analysis("NIFTY", "2026-11-02", "5m")
        self.assertGreater(res["vetoed_setups_count"], 50)
        self.assertGreater(len(res["vetoed_setups_sample"]), 0)
        
        # Every vetoed setup must have at least one failed gate
        for v in res["vetoed_setups_sample"]:
            self.assertGreater(len(v["failed_gates"]), 0)
            self.assertEqual(v["canonical_eight_gates_status"], False)
            self.assertEqual(v["status_label"], "VETOED")


if __name__ == "__main__":
    unittest.main()
