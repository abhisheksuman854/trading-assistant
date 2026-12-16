import copy
import json
import unittest
import urllib.error
from typing import Any, Dict
from unittest.mock import patch

from backend.app.workflows.daily_eod_briefing import run_daily_eod_briefing
from backend.app.workflows.evidence_validator import validate_structured_evidence
from backend.app.workflows.local_narrator import LocalResearchNarrator, STRUCTURED_SCHEMA_VERSION
from backend.app.workflows.narration_evaluator import evaluate_narration

FROZEN_HASH = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


def _synthetic_briefing() -> Dict[str, Any]:
    return {
        "session_date": "2026-12-99-SYNTHETIC",
        "workflow_status": "VALIDATED_BRIEFING",
        "eod_validation_status": "EOD_VALIDATED_NO_FO",
        "source_values": {
            "nifty_regime": "SIDEWAYS",
            "market_decision": "NO TRADE",
            "accepted_signals_count": 0,
            "rejected_signals_count": 5,
            "report_strategy_hash": FROZEN_HASH,
            "expected_strategy_hash": FROZEN_HASH,
        },
        "provenance_status": "VERIFIED",
        "missing_fields": [
            "provenance.nse_fo_bhavcopy (UNAVAILABLE — HTTP 404)",
            "options_iv: UNAVAILABLE",
        ],
        "rendered_text": "SYNTHETIC_DETERMINISTIC_BRIEFING",
    }


def _valid_structured_payload() -> Dict[str, Any]:
    return {
        "schema_version": STRUCTURED_SCHEMA_VERSION,
        "facts": [
            {"source_key": "nifty_regime", "value": "SIDEWAYS", "explanation": "NIFTY causal regime is SIDEWAYS."},
            {"source_key": "market_decision", "value": "NO TRADE", "explanation": "Decision is NO TRADE."},
            {"source_key": "accepted_signals_count", "value": 0, "explanation": "0 signals accepted."},
            {"source_key": "rejected_signals_count", "value": 5, "explanation": "5 signals rejected."},
        ],
        "interpretations": [
            {
                "statement": "Because nifty_regime is SIDEWAYS, 0 signals were accepted and 5 were rejected under NO TRADE.",
                "evidence_keys": ["nifty_regime", "market_decision", "accepted_signals_count", "rejected_signals_count"],
                "interpretation_type": "REGIME_CONTEXT",
            }
        ],
        "limitations": [
            {
                "statement": "NSE F&O BhavCopy (HTTP 404) and options_iv remain UNAVAILABLE.",
                "evidence_keys": ["missing_fields", "eod_validation_status"],
            }
        ],
        "overall_summary": "SIDEWAYS regime led to NO TRADE (0 accepted, 5 rejected); F&O data is UNAVAILABLE.",
    }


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
    def __init__(self, status: Dict[str, Any], report: Dict[str, Any]) -> None:
        self._status = status
        self._report = report

    def get_research_status(self) -> Dict[str, Any]:
        return copy.deepcopy(self._status)

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
        return copy.deepcopy(self._report)


class TestEvidenceGroundedNarrator(unittest.TestCase):
    def test_01_correct_structured_response_passes(self) -> None:
        ev = validate_structured_evidence(_synthetic_briefing(), _valid_structured_payload())
        self.assertEqual(ev["schema_validation_status"], "PASS")
        self.assertEqual(ev["evidence_validation_status"], "PASS")
        self.assertEqual(ev["evaluation_status"], "PASS")
        self.assertFalse(ev["review_required"])
        self.assertEqual(ev["invalid_source_keys"], [])
        self.assertEqual(ev["missing_evidence"], [])

    def test_02_invalid_json_fails(self) -> None:
        ev = validate_structured_evidence(_synthetic_briefing(), "{not valid json")
        self.assertEqual(ev["schema_validation_status"], "FAIL")
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(ev["review_required"])

    def test_03_unknown_source_key_fails(self) -> None:
        bad = _valid_structured_payload()
        bad["facts"].append({"source_key": "invented_alpha_score", "value": 99, "explanation": "Fake key."})
        ev = validate_structured_evidence(_synthetic_briefing(), bad)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertIn("invented_alpha_score", ev["invalid_source_keys"])

    def test_04_incorrect_fact_value_fails(self) -> None:
        bad = _valid_structured_payload()
        bad["facts"][0]["value"] = "UPTREND"
        ev = validate_structured_evidence(_synthetic_briefing(), bad)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("nifty_regime" in c for c in ev["contradictions"]))

    def test_05_interpretation_without_evidence_requires_review(self) -> None:
        bad = _valid_structured_payload()
        bad["interpretations"][0]["evidence_keys"] = []
        ev = validate_structured_evidence(_synthetic_briefing(), bad)
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(ev["review_required"])
        self.assertTrue(ev["missing_evidence"])

    def test_06_missing_data_described_as_available_fails(self) -> None:
        bad = _valid_structured_payload()
        bad["limitations"] = [{"statement": "F&O BhavCopy is available for analysis.", "evidence_keys": ["missing_fields"]}]
        bad["overall_summary"] = "SIDEWAYS regime, NO TRADE, 0 accepted, 5 rejected, F&O data is available."
        ev = validate_structured_evidence(_synthetic_briefing(), bad)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(ev["contradictions"])

    def test_07_unsupported_numerical_assertion_flagged(self) -> None:
        bad = _valid_structured_payload()
        bad["overall_summary"] = "SIDEWAYS regime, 3 accepted and 5 rejected signals with 82% win rate."
        ev = validate_structured_evidence(_synthetic_briefing(), bad)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertEqual(ev["numeric_consistency"]["status"], "FAIL")
        self.assertIn("82%", ev["numeric_consistency"]["unexpected_numbers"])

    def test_08_malformed_schema_fails(self) -> None:
        bad = {"schema_version": "0.1.0", "facts": "not-a-list"}
        ev = validate_structured_evidence(_synthetic_briefing(), bad)
        self.assertEqual(ev["schema_validation_status"], "FAIL")
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(ev["evaluation_errors"])

    def test_09_ollama_failure_and_briefing_invariance_in_workflow(self) -> None:
        report = {
            "identification": {
                "report_id": "TRADELENS-DAILY-2026-12-15",
                "session_date": "2026-12-15",
                "validation_status": "EOD_VALIDATED_NO_FO",
                "strategy_hash": FROZEN_HASH,
            },
            "market_overview": {"regime": "SIDEWAYS", "decision": "NO TRADE", "explanation": "SIDEWAYS"},
            "signal_analysis": {"accepted": [], "rejected": [{"symbol": "LT"}] * 5},
            "provenance": {
                "nse_index_csv": {"status": "AVAILABLE, subject to validation"},
                "nse_cm_bhavcopy": {"status": "AVAILABLE, subject to validation"},
                "nse_fo_bhavcopy": {"status": "UNAVAILABLE — HTTP 404"},
            },
        }
        svc = _StubService(
            status={"latest_research_date": "2026-12-15", "eod_status": "EOD_VALIDATED", "strategy_hash": FROZEN_HASH},
            report=report,
        )
        baseline = run_daily_eod_briefing(svc, narrator=LocalResearchNarrator(enabled=False))  # type: ignore[arg-type]

        # Ollama unavailable does not alter briefing or fail workflow
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")):
            failed_narr = run_daily_eod_briefing(
                svc,  # type: ignore[arg-type]
                narrator=LocalResearchNarrator(enabled=True),
                structured_narration=True,
            )
        self.assertEqual(baseline["briefing"], failed_narr["briefing"])
        self.assertEqual(failed_narr["workflow_status"], "VALIDATED_BRIEFING")
        self.assertEqual(failed_narr["narration_status"], "UNAVAILABLE")

        # Successful structured narration evaluated cleanly without altering briefing
        payload_json = json.dumps(_valid_structured_payload())
        fake_resp = _FakeHTTPResp(json.dumps({"message": {"content": payload_json}}).encode("utf-8"))
        with patch("urllib.request.urlopen", return_value=fake_resp):
            ok_narr = run_daily_eod_briefing(
                svc,  # type: ignore[arg-type]
                narrator=LocalResearchNarrator(enabled=True),
                structured_narration=True,
            )
        self.assertEqual(baseline["briefing"], ok_narr["briefing"])
        self.assertEqual(ok_narr["narration_status"], "GENERATED")
        self.assertEqual(ok_narr["narration_evaluation"]["evaluation_status"], "PASS")
        self.assertEqual(ok_narr["narration_evaluation"]["schema_validation_status"], "PASS")

        # Unified evaluate_narration wrapper works for structured_output too
        unified = evaluate_narration(_synthetic_briefing(), None, structured_output=_valid_structured_payload())
        self.assertEqual(unified["evaluation_status"], "PASS")


if __name__ == "__main__":
    unittest.main()
