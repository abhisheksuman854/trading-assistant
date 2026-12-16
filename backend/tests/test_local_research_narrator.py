import copy
import json
import unittest
import urllib.error
from typing import Any, Dict
from unittest.mock import patch

from backend.app.workflows.daily_eod_briefing import run_daily_eod_briefing
from backend.app.workflows.local_narrator import LocalResearchNarrator

FROZEN_HASH = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


class _FakeHTTPResp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class _StubService:
    def __init__(self, status: Dict[str, Any], report: Dict[str, Any] | None = None) -> None:
        self._status = status
        self._report = report

    def get_research_status(self) -> Dict[str, Any]:
        return copy.deepcopy(self._status)

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
        if self._report is None:
            raise FileNotFoundError(f"Missing report for {date_str}")
        return copy.deepcopy(self._report)


def _valid_report(*, validation_status: str = "EOD_VALIDATED_NO_FO", strategy_hash: str = FROZEN_HASH) -> Dict[str, Any]:
    return {
        "identification": {
            "report_id": "TRADELENS-DAILY-2026-12-15",
            "session_date": "2026-12-15",
            "validation_status": validation_status,
            "strategy_hash": strategy_hash,
        },
        "market_overview": {
            "regime": "SIDEWAYS",
            "decision": "NO TRADE",
            "explanation": "Nifty 50 causal k=2 regime is SIDEWAYS; strategy requires UPTREND.",
        },
        "signal_analysis": {
            "accepted": [],
            "rejected": [{"symbol": "LT"}, {"symbol": "SUNPHARMA"}],
        },
        "provenance": {
            "nse_index_csv": {"status": "AVAILABLE, subject to validation"},
            "nse_cm_bhavcopy": {"status": "AVAILABLE, subject to validation"},
            "nse_fo_bhavcopy": {"status": "UNAVAILABLE — HTTP 404"},
        },
    }


class TestLocalResearchNarrator(unittest.TestCase):
    def _sample_briefing(self) -> Dict[str, Any]:
        return {
            "session_date": "2026-12-15",
            "workflow_status": "VALIDATED_BRIEFING",
            "eod_validation_status": "EOD_VALIDATED_NO_FO",
            "source_values": {
                "nifty_regime": "SIDEWAYS",
                "market_decision": "NO TRADE",
                "accepted_signals_count": 0,
                "rejected_signals_count": 2,
                "report_strategy_hash": FROZEN_HASH,
                "expected_strategy_hash": FROZEN_HASH,
            },
            "provenance_status": "VERIFIED",
            "missing_fields": ["provenance.nse_fo_bhavcopy (UNAVAILABLE — HTTP 404)"],
            "rendered_text": "DETERMINISTIC_TEXT",
        }

    def test_01_successful_narration(self) -> None:
        narrator = LocalResearchNarrator(enabled=True)
        fake_resp = _FakeHTTPResp(json.dumps({"message": {"content": "NIFTY regime is SIDEWAYS; NO TRADE."}}).encode("utf-8"))
        with patch("urllib.request.urlopen", return_value=fake_resp) as m_open:
            res = narrator.narrate(self._sample_briefing())
        self.assertEqual(res["narration_status"], "GENERATED")
        self.assertEqual(res["narrative"], "NIFTY regime is SIDEWAYS; NO TRADE.")
        self.assertIsNone(res["error"])
        self.assertEqual(m_open.call_count, 1)

    def test_02_ollama_unavailable(self) -> None:
        narrator = LocalResearchNarrator(enabled=True)
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("Connection refused")):
            res = narrator.narrate(self._sample_briefing())
        self.assertEqual(res["narration_status"], "UNAVAILABLE")
        self.assertIsNone(res["narrative"])
        self.assertIn("Connection refused", str(res["error"]))

    def test_03_request_timeout(self) -> None:
        narrator = LocalResearchNarrator(enabled=True, timeout_sec=5.0)
        with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            res = narrator.narrate(self._sample_briefing())
        self.assertEqual(res["narration_status"], "TIMEOUT")
        self.assertIsNone(res["narrative"])
        self.assertIn("timed out", str(res["error"]))

    def test_04_invalid_json_response(self) -> None:
        narrator = LocalResearchNarrator(enabled=True)
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResp(b"not-json-{")):
            res = narrator.narrate(self._sample_briefing())
        self.assertEqual(res["narration_status"], "INVALID_RESPONSE")
        self.assertIsNone(res["narrative"])

    def test_05_empty_or_malformed_model_response(self) -> None:
        narrator = LocalResearchNarrator(enabled=True)
        for bad_body in (b'{"message": {"content": "   "}}', b'["not-an-object"]', b'{}'):
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResp(bad_body)):
                res = narrator.narrate(self._sample_briefing())
            self.assertEqual(res["narration_status"], "INVALID_RESPONSE")
            self.assertIsNone(res["narrative"])

    def test_06_incomplete_report_does_not_invoke_ollama(self) -> None:
        svc = _StubService(
            status={"latest_research_date": "2026-12-15", "eod_status": "EOD_INCOMPLETE_OR_UNAVAILABLE", "strategy_hash": FROZEN_HASH},
            report=_valid_report(validation_status="EOD_INCOMPLETE_OR_UNAVAILABLE"),
        )
        narrator = LocalResearchNarrator(enabled=True)
        with patch("urllib.request.urlopen") as m_open:
            state = run_daily_eod_briefing(svc, narrator=narrator)  # type: ignore[arg-type]
        self.assertEqual(state["workflow_status"], "INCOMPLETE_OR_UNAVAILABLE")
        self.assertEqual(state["narration_status"], "SKIPPED_UNVALIDATED")
        self.assertEqual(m_open.call_count, 0)

    def test_07_provenance_invalid_report_does_not_invoke_ollama(self) -> None:
        svc = _StubService(
            status={"latest_research_date": "2026-12-15", "eod_status": "EOD_VALIDATED", "strategy_hash": FROZEN_HASH},
            report=_valid_report(strategy_hash="0" * 64),
        )
        narrator = LocalResearchNarrator(enabled=True)
        with patch("urllib.request.urlopen") as m_open:
            state = run_daily_eod_briefing(svc, narrator=narrator)  # type: ignore[arg-type]
        self.assertEqual(state["workflow_status"], "PROVENANCE_INVALID")
        self.assertEqual(state["narration_status"], "SKIPPED_UNVALIDATED")
        self.assertEqual(m_open.call_count, 0)

    def test_08_narration_disabled(self) -> None:
        narrator = LocalResearchNarrator(enabled=False)
        with patch("urllib.request.urlopen") as m_open:
            res = narrator.narrate(self._sample_briefing())
        self.assertEqual(res["narration_status"], "DISABLED")
        self.assertIsNone(res["narrative"])
        self.assertEqual(m_open.call_count, 0)

    def test_09_deterministic_briefing_unchanged_after_narration(self) -> None:
        svc = _StubService(
            status={"latest_research_date": "2026-12-15", "eod_status": "EOD_VALIDATED", "strategy_hash": FROZEN_HASH},
            report=_valid_report(),
        )
        baseline = run_daily_eod_briefing(svc, narrator=LocalResearchNarrator(enabled=False))  # type: ignore[arg-type]

        fake_resp = _FakeHTTPResp(json.dumps({"message": {"content": "Model narrative commentary."}}).encode("utf-8"))
        with patch("urllib.request.urlopen", return_value=fake_resp):
            narrated = run_daily_eod_briefing(svc, narrator=LocalResearchNarrator(enabled=True))  # type: ignore[arg-type]

        self.assertEqual(baseline["briefing"], narrated["briefing"])
        self.assertEqual(narrated["workflow_status"], "VALIDATED_BRIEFING")
        self.assertEqual(narrated["narration_status"], "GENERATED")
        self.assertEqual(narrated["llm_narrative"], "Model narrative commentary.")

    def test_10_remote_endpoint_configuration_rejected(self) -> None:
        for remote_url in ("http://example.com:11434", "https://100.94.158.50:11434", "ftp://127.0.0.1:11434"):
            narrator = LocalResearchNarrator(enabled=True, base_url=remote_url)
            with patch("urllib.request.urlopen") as m_open:
                res = narrator.narrate(self._sample_briefing())
            self.assertEqual(res["narration_status"], "REJECTED_CONFIG")
            self.assertIsNone(res["narrative"])
            self.assertIn("Non-loopback", str(res["error"]))
            self.assertEqual(m_open.call_count, 0)


if __name__ == "__main__":
    unittest.main()
