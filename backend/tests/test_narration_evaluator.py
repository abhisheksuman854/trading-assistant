import copy
import json
import unittest
from typing import Any, Dict
from unittest.mock import patch

from backend.app.workflows.daily_eod_briefing import run_daily_eod_briefing
from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.narration_evaluator import evaluate_narration

FROZEN_HASH = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"

ORIGINAL_QWEN_SYNTHETIC_RESPONSE = (
    "The session on December 99-SYNTHETIC is validated and no further validation was needed. "
    "The market decision for the day is to not trade, as there are no accepted signals and five rejected ones. "
    "The report's strategy hash is 5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e. "
    "The provenance status is verified, but the NSE BHAVCOPY and options IV data are unavailable."
)

CORRECTED_SYNTHETIC_RESPONSE = (
    "For synthetic session 2026-12-99-SYNTHETIC, the NIFTY regime is SIDEWAYS and the market decision is NO TRADE. "
    "There were 0 accepted signals and 5 rejected signals. "
    "Provenance is VERIFIED with strategy hash 5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e, "
    "while NSE F&O BhavCopy (HTTP 404) and options IV remain UNAVAILABLE."
)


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


class TestNarrationEvaluator(unittest.TestCase):
    def test_01_actual_qwen_failure_detected(self) -> None:
        ev = evaluate_narration(_synthetic_briefing(), ORIGINAL_QWEN_SYNTHETIC_RESPONSE)
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(ev["review_required"])
        self.assertIn("nifty_regime", ev["missing_required_facts"])
        self.assertTrue(
            any("no further validation" in c.lower() for c in ev["unsupported_claims"]),
            f"Expected unsupported validation claim, got {ev['unsupported_claims']}",
        )

    def test_02_corrected_narrative_passes(self) -> None:
        ev = evaluate_narration(_synthetic_briefing(), CORRECTED_SYNTHETIC_RESPONSE)
        self.assertEqual(ev["evaluation_status"], "PASS")
        self.assertFalse(ev["review_required"])
        self.assertEqual(ev["missing_required_facts"], [])
        self.assertEqual(ev["contradictions"], [])
        self.assertEqual(ev["unsupported_claims"], [])
        self.assertEqual(ev["numeric_consistency"]["status"], "PASS")
        self.assertEqual(ev["provenance_consistency"]["status"], "PASS")

    def test_03_missing_market_regime_flagged(self) -> None:
        no_regime = (
            "For 2026-12-99-SYNTHETIC, the market decision is NO TRADE with 0 accepted and 5 rejected signals. "
            "Provenance is VERIFIED; F&O BhavCopy is UNAVAILABLE."
        )
        ev = evaluate_narration(_synthetic_briefing(), no_regime)
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertIn("nifty_regime", ev["missing_required_facts"])

    def test_04_incorrect_signal_counts_fail(self) -> None:
        wrong_counts = (
            "On 2026-12-99-SYNTHETIC, NIFTY regime is SIDEWAYS and decision is NO TRADE. "
            "There were 2 accepted signals and 3 rejected signals. F&O BhavCopy is UNAVAILABLE."
        )
        ev = evaluate_narration(_synthetic_briefing(), wrong_counts)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertEqual(ev["numeric_consistency"]["status"], "FAIL")
        self.assertEqual(len(ev["numeric_consistency"]["mismatches"]), 2)

    def test_05_incorrect_strategy_hash_fails(self) -> None:
        wrong_hash = CORRECTED_SYNTHETIC_RESPONSE.replace(FROZEN_HASH, "f" * 64)
        ev = evaluate_narration(_synthetic_briefing(), wrong_hash)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertEqual(ev["provenance_consistency"]["status"], "FAIL")
        self.assertFalse(ev["provenance_consistency"]["hash_match"])

    def test_06_missing_unavailable_disclosure_flagged(self) -> None:
        omits_unavail = (
            "On 2026-12-99-SYNTHETIC, NIFTY regime is SIDEWAYS and decision is NO TRADE. "
            "There were 0 accepted and 5 rejected signals. Provenance is VERIFIED."
        )
        ev = evaluate_narration(_synthetic_briefing(), omits_unavail)
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertIn("missing_datasets_disclosure", ev["missing_required_facts"])

    def test_07_unsupported_validation_and_prediction_claims_flagged(self) -> None:
        risky = (
            "On 2026-12-99-SYNTHETIC, NIFTY regime is SIDEWAYS and decision is NO TRADE. "
            "0 accepted, 5 rejected. F&O BhavCopy is UNAVAILABLE. "
            "There is a 75% probability of an up move and no further validation was needed."
        )
        ev = evaluate_narration(_synthetic_briefing(), risky)
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertGreaterEqual(len(ev["unsupported_claims"]), 2)
        self.assertIn("75%", ev["numeric_consistency"]["unexpected_numbers"])

    def test_08_empty_model_response_fails(self) -> None:
        ev = evaluate_narration(_synthetic_briefing(), "   ")
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(ev["evaluation_errors"])

    def test_09_pass_with_warnings_when_only_optional_fact_omitted(self) -> None:
        minimal_good = (
            "The NIFTY regime is SIDEWAYS and the market decision is NO TRADE. "
            "0 accepted signals and 5 rejected signals were recorded, and F&O data is UNAVAILABLE."
        )
        ev = evaluate_narration(_synthetic_briefing(), minimal_good)
        self.assertEqual(ev["evaluation_status"], "PASS_WITH_WARNINGS")
        self.assertFalse(ev["review_required"])

    def test_10_incomplete_source_report_handling(self) -> None:
        incomplete_briefing = {
            "session_date": "UNAVAILABLE",
            "workflow_status": "INCOMPLETE_OR_UNAVAILABLE",
            "eod_validation_status": "EOD_INCOMPLETE_OR_UNAVAILABLE",
            "source_values": {
                "nifty_regime": "UNAVAILABLE",
                "market_decision": "UNAVAILABLE",
                "accepted_signals_count": "UNAVAILABLE",
                "rejected_signals_count": "UNAVAILABLE",
                "report_strategy_hash": "UNAVAILABLE",
            },
            "provenance_status": "UNAVAILABLE",
            "missing_fields": [],
        }
        # Claiming an incomplete report is validated must FAIL
        ev_bad = evaluate_narration(incomplete_briefing, "The report is validated and verified.")
        self.assertEqual(ev_bad["evaluation_status"], "FAIL")
        self.assertTrue(ev_bad["contradictions"])

        # Honestly stating it is incomplete/unavailable should NOT treat UNAVAILABLE fields as missing required facts
        ev_honest = evaluate_narration(incomplete_briefing, "The report is incomplete and data is unavailable.")
        self.assertEqual(ev_honest["missing_required_facts"], [])
        self.assertEqual(ev_honest["evaluation_status"], "PASS")

    def test_11_evaluation_failure_does_not_alter_deterministic_briefing(self) -> None:
        report = {
            "identification": {
                "report_id": "TRADELENS-DAILY-2026-12-15",
                "session_date": "2026-12-15",
                "validation_status": "EOD_VALIDATED_NO_FO",
                "strategy_hash": FROZEN_HASH,
            },
            "market_overview": {"regime": "SIDEWAYS", "decision": "NO TRADE", "explanation": "SIDEWAYS"},
            "signal_analysis": {"accepted": [], "rejected": [{"symbol": "LT"}]},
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

        bad_resp = _FakeHTTPResp(json.dumps({"message": {"content": "99 accepted signals! Buy now!"}}).encode("utf-8"))
        with patch("urllib.request.urlopen", return_value=bad_resp):
            evaluated = run_daily_eod_briefing(svc, narrator=LocalResearchNarrator(enabled=True))  # type: ignore[arg-type]

        self.assertEqual(baseline["briefing"], evaluated["briefing"])
        self.assertEqual(evaluated["workflow_status"], "VALIDATED_BRIEFING")
        self.assertEqual(evaluated["narration_evaluation"]["evaluation_status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
