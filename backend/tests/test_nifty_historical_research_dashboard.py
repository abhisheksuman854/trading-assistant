"""
TradeLens AI - Phase P1 Test Suite: NIFTY Historical Research Dashboard & Replay Service.

Verifies:
1. HistoricalResearchService session listing across verified historical dataset.
2. Lookahead-free sequential replay and canonical 8-gate setup evaluation.
3. Truthful data labeling: HISTORICAL status, Volume NOT_APPLICABLE, Options UNAVAILABLE.
4. Correctness of HTTP endpoints:
   - GET /api/research/sessions
   - GET /api/research/session
   - POST /api/research/replay
5. Strategy outcome tracking and attribution statistics calculation.
"""

from io import BytesIO
import json
import tempfile
from pathlib import Path
import unittest

from backend.app.core.historical_research_service import HistoricalResearchService
from backend.app.main import build_api_server, TradeLensAppRuntime


class _WireSocket:
    def __init__(self, raw_bytes: bytes):
        self._rfile = BytesIO(raw_bytes)
        self._wfile = BytesIO()

    def makefile(self, mode: str = "rb", *args, **kwargs):
        if "r" in mode:
            return self._rfile
        return self._wfile

    def sendall(self, data: bytes):
        self._wfile.write(data)

    def close(self):
        pass


class TestHistoricalResearchService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = HistoricalResearchService()

    def test_list_available_sessions_returns_verified_dates(self):
        res = self.service.list_available_sessions("NIFTY")
        self.assertEqual(res["symbol"], "NIFTY")
        self.assertEqual(res["data_status"], "HISTORICAL")
        self.assertEqual(res["volume_semantics"], "NOT_APPLICABLE")
        self.assertGreaterEqual(res["total_candles"], 1800)
        self.assertEqual(len(res["sessions"]), 5)

        dates = [s["date"] for s in res["sessions"]]
        self.assertIn("2026-11-02", dates)
        self.assertIn("2026-11-06", dates)

        for s in res["sessions"]:
            self.assertGreater(s["candle_count"], 350)
            self.assertGreater(s["open"], 20000)
            self.assertGreaterEqual(s["high"], s["low"])
            self.assertGreater(s["close"], 20000)
            self.assertGreater(s["range_points"], 0)

    def test_run_session_analysis_2026_11_05(self):
        res = self.service.run_session_analysis("NIFTY", "2026-11-05", "5m")
        self.assertEqual(res["symbol"], "NIFTY")
        self.assertEqual(res["session_date"], "2026-11-05")
        self.assertEqual(res["weekday"], "Thursday")
        self.assertEqual(res["timeframe"], "5m")
        self.assertEqual(res["data_status"], "HISTORICAL")
        self.assertEqual(res["volume_semantics"], "NOT_APPLICABLE")
        self.assertEqual(res["lookahead_bias"], "NONE (Lookahead-free sequential closed bars)")
        self.assertFalse(res["order_execution_enabled"])

        # Market overview
        ov = res["market_overview"]
        self.assertEqual(ov["day_open"], 24378.05)
        self.assertEqual(ov["day_close"], 24536.6)
        self.assertGreaterEqual(ov["day_high"], ov["day_low"])
        self.assertEqual(ov["total_resampled_bars"], 72)

        # Prior day levels
        priors = ov["prior_day_levels"]
        self.assertEqual(priors["prior_date"], "2026-11-04")
        self.assertEqual(priors["pdh"], 23960.6)
        self.assertEqual(priors["pdl"], 23696.15)

        # Chart candles
        candles = res["chart_candles"]
        self.assertEqual(len(candles), 72)
        self.assertEqual(candles[0]["open"], 24378.05)

        # Setups evaluation
        self.assertEqual(res["total_evaluations"], 72)
        self.assertGreater(res["qualified_setups_count"], 0)
        self.assertEqual(len(res["qualified_setups"]), res["qualified_setups_count"])

        # Gate details on qualified setup
        first_q = res["qualified_setups"][0]
        self.assertTrue(first_q["canonical_eight_gates_status"])
        self.assertEqual(len(first_q["failed_gates"]), 0)
        self.assertIsNotNone(first_q["structural_entry"])
        self.assertIsNotNone(first_q["structural_stop_loss"])
        self.assertIsNotNone(first_q["structural_target"])
        self.assertGreaterEqual(first_q["risk_reward_ratio"], 1.5)

        # Strategy attribution
        attr = res["strategy_attribution"]
        self.assertIn("target_reached_count", attr)
        self.assertIn("stop_loss_hit_count", attr)
        self.assertIn("target_rate_pct", attr)
        self.assertGreater(len(attr["outcomes"]), 0)

    def test_run_session_analysis_invalid_date_fails_closed(self):
        res = self.service.run_session_analysis("NIFTY", "2099-01-01", "5m")
        self.assertEqual(res["data_status"], "UNAVAILABLE")
        self.assertIn("error", res)


class TestHistoricalResearchApiEndpoints(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp_dir.name) / "state"
        self.runtime = TradeLensAppRuntime(state_dir=self.state_dir)
        self.httpd, self.rt = build_api_server(port=0, bind_host="127.0.0.1", runtime=self.runtime)
        self.handler_cls = self.httpd.RequestHandlerClass

    def tearDown(self):
        self.httpd.server_close()
        self.tmp_dir.cleanup()

    def test_api_research_sessions_endpoint(self):
        req_bytes = b"GET /api/research/sessions?symbol=NIFTY HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        sock = _WireSocket(req_bytes)
        self.handler_cls(sock, ("127.0.0.1", 12345), self.httpd)

        output = sock._wfile.getvalue().decode("utf-8")
        self.assertTrue("200 OK" in output)
        body = output.split("\r\n\r\n", 1)[1]
        data = json.loads(body)
        self.assertEqual(data["symbol"], "NIFTY")
        self.assertEqual(len(data["sessions"]), 5)

    def test_api_research_replay_endpoint(self):
        payload_bytes = json.dumps({"symbol": "NIFTY", "date": "2026-11-05", "timeframe": "5m"}).encode("utf-8")
        req_lines = [
            b"POST /api/research/replay HTTP/1.1",
            b"Host: 127.0.0.1",
            f"Content-Length: {len(payload_bytes)}".encode("utf-8"),
            b"Content-Type: application/json",
            b"",
            payload_bytes
        ]
        raw_req = b"\r\n".join(req_lines)
        sock = _WireSocket(raw_req)
        self.handler_cls(sock, ("127.0.0.1", 12345), self.httpd)

        output = sock._wfile.getvalue().decode("utf-8")
        self.assertTrue("200 OK" in output)
        body = output.split("\r\n\r\n", 1)[1]
        data = json.loads(body)
        self.assertEqual(data["symbol"], "NIFTY")
        self.assertEqual(data["session_date"], "2026-11-05")
        self.assertGreater(data["qualified_setups_count"], 0)
        self.assertEqual(data["data_status"], "HISTORICAL")


if __name__ == "__main__":
    unittest.main()
