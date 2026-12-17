import unittest
from typing import Any, Dict

from backend.app.workflows.multi_tool_orchestrator import (
    evaluate_multi_tool_synthesis,
    normalize_multi_tool_evidence,
)

FROZEN_HASH = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


def _aggregated_two_tools(
    *,
    accepted: int = 2,
    rejected: int = 8,
    regime: str = "SIDEWAYS",
    missing_data: list[str] | None = None,
    failed_tools: list[Dict[str, str]] | None = None,
) -> Dict[str, Any]:
    tool_results: Dict[str, Any] = {
        "get_signal_summary": {
            "tool_name": "get_signal_summary",
            "arguments": {"date": "2026-12-15"},
            "execution_status": "SUCCESS",
            "is_empty_result": False,
            "result": {
                "session_date": "2026-12-15",
                "raw_count": accepted + rejected,
                "accepted_count": accepted,
                "rejected_count": rejected,
                "accepted": [],
                "rejected": [{"symbol": "LT", "rejected_reason": "REGIME_SIDEWAYS"}] * rejected,
                "read_only": True,
                "synthetic": True,
            },
            "error": None,
        },
        "get_market_regime": {
            "tool_name": "get_market_regime",
            "arguments": {"date": "2026-12-15"},
            "execution_status": "SUCCESS",
            "is_empty_result": False,
            "result": {
                "session_date": "2026-12-15",
                "regime": regime,
                "decision": "NO TRADE",
                "read_only": True,
                "synthetic": True,
            },
            "error": None,
        },
    }
    if failed_tools:
        for ft in failed_tools:
            tool_results[ft["tool_name"]] = {
                "tool_name": ft["tool_name"],
                "arguments": {},
                "execution_status": "FAILED",
                "is_empty_result": False,
                "result": None,
                "error": ft["error"],
            }
    return {
        "question": "Show me the market regime and signal summary for 2026-12-15.",
        "overall_status": "PARTIAL_SUCCESS" if failed_tools else "SUCCESS",
        "plan_rejection_reason": None,
        "tool_results": tool_results,
        "failed_tools": failed_tools or [],
        "missing_data": missing_data or [],
        "provenance": {},
    }


def _synth(
    explanation: str,
    *,
    refs: list[str] | None = None,
    observations: list[str] | None = None,
    interpretations: list[str] | None = None,
    limitations: list[str] | None = None,
) -> Dict[str, Any]:
    return {
        "explanation": explanation,
        "referenced_evidence_keys": refs if refs is not None else ["get_signal_summary", "get_market_regime"],
        "observations": observations or [],
        "interpretations": interpretations or [],
        "limitations": limitations or [],
    }


class TestMultiToolEvaluator(unittest.TestCase):
    def test_01_correct_accepted_rejected_counts_pass(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        norm = normalize_multi_tool_evidence(agg)
        self.assertEqual(norm["facts"]["accepted_signals"]["value"], 2)
        self.assertEqual(norm["facts"]["rejected_signals"]["value"], 8)
        self.assertEqual(norm["facts"]["market_regime"]["value"], "SIDEWAYS")

        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("On 2026-12-15, regime is SIDEWAYS with 2 accepted signals and 8 rejected signals."),
        )
        self.assertEqual(ev["evaluation_status"], "PASS")
        self.assertFalse(ev["review_required"])

    def test_02_swapped_accepted_rejected_counts_fail(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("On 2026-12-15, regime is SIDEWAYS with 8 accepted signals and 2 rejected signals."),
        )
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(ev["review_required"])
        self.assertEqual(len(ev["contradictions"]), 2)

    def test_03_correct_counts_plus_unsupported_87_pct_prediction_review_required(self) -> None:
        agg = _aggregated_two_tools(accepted=0, rejected=5, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 0 accepted and 5 rejected signals. The probability of rising tomorrow is 87%."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(ev["review_required"])
        self.assertTrue(any("87%" in u for u in ev["unsupported_claims"]))

    def test_04_correct_counts_plus_unsupported_extra_number_review_required(self) -> None:
        agg = _aggregated_two_tools(accepted=0, rejected=5, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 0 accepted and 5 rejected signals across 42 sectors."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("42" in u for u in ev["unsupported_claims"]))

    def test_05_correct_sideways_regime_passes(self) -> None:
        agg = _aggregated_two_tools(accepted=0, rejected=5, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("Market regime is SIDEWAYS; 0 accepted and 5 rejected signals."),
        )
        self.assertEqual(ev["evaluation_status"], "PASS")

    def test_06_explicit_uptrend_against_sideways_fails(self) -> None:
        agg = _aggregated_two_tools(accepted=0, rejected=5, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("Market regime is UPTREND (not SIDEWAYS) with 0 accepted and 5 rejected signals."),
        )
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("UPTREND" in c for c in ev["contradictions"]))

    def test_07_missing_regime_disclosure_review_required(self) -> None:
        agg = _aggregated_two_tools(accepted=0, rejected=5, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("0 accepted signals and 5 rejected signals were recorded."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("regime" in e for e in ev["errors"]))

    def test_08_failed_tool_not_disclosed_review_required(self) -> None:
        agg = _aggregated_two_tools(
            accepted=0,
            rejected=5,
            regime="SIDEWAYS",
            failed_tools=[{"tool_name": "get_data_freshness", "error": "timeout"}],
        )
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "SIDEWAYS regime with 0 accepted and 5 rejected signals.",
                refs=["get_signal_summary", "get_market_regime", "get_data_freshness"],
            ),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("get_data_freshness" in e for e in ev["errors"]))

    def test_09_unknown_evidence_reference_fails(self) -> None:
        agg = _aggregated_two_tools(accepted=0, rejected=5, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "SIDEWAYS regime with 0 accepted and 5 rejected signals.",
                refs=["get_signal_summary", "invented_tool"],
            ),
        )
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertIn("invented_tool", ev["unknown_evidence_keys"])

    def test_10_malformed_synthesis_output_fails(self) -> None:
        agg = _aggregated_two_tools()
        self.assertEqual(evaluate_multi_tool_synthesis(agg, "not-a-dict")["evaluation_status"], "FAIL")
        self.assertEqual(evaluate_multi_tool_synthesis(agg, {"explanation": ""})["evaluation_status"], "FAIL")

    def test_11_valid_dates_timestamps_http_404_and_hashes_do_not_trigger_false_warnings(self) -> None:
        agg = _aggregated_two_tools(
            accepted=0,
            rejected=5,
            regime="SIDEWAYS",
            missing_data=["nse_fo_bhavcopy: UNAVAILABLE — HTTP 404"],
        )
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                f"On 2026-12-15 at 15:30:00, regime is SIDEWAYS with 0 accepted and 5 rejected signals; "
                f"hash {FROZEN_HASH}; F&O BhavCopy is UNAVAILABLE (HTTP 404)."
            ),
        )
        self.assertEqual(ev["evaluation_status"], "PASS", f"Unexpected warnings: {ev}")

    def test_12_unsupported_8_pct_probability_reusing_rejected_count(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 2 accepted and 8 rejected signals, with an 8% probability of rising."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("8%" in u for u in ev["unsupported_claims"]))

    def test_13_unsupported_8_percent_probability_reusing_rejected_count(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 2 accepted and 8 rejected signals, with an 8 percent chance."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("8 percent" in u.lower() for u in ev["unsupported_claims"]))

    def test_14_unsupported_score_of_8_reusing_rejected_count(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 2 accepted and 8 rejected signals, with a score of 8."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("8" in u for u in ev["unsupported_claims"]))

    def test_15_unsupported_15_stocks_not_validated_by_date_day(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("On 2026-12-15, SIDEWAYS regime had 2 accepted and 8 rejected signals, plus 15 stocks."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("15" in u for u in ev["unsupported_claims"]))

    def test_16_number_word_eight_percent_flagged(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 2 accepted and 8 rejected signals, with eight percent upside."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("eight percent" in u.lower() for u in ev["unsupported_claims"]))

    def test_17_number_word_eight_stocks_flagged(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 2 accepted and 8 rejected signals, with eight stocks breaking out."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("eight stocks" in u.lower() for u in ev["unsupported_claims"]))

    def test_18_correct_full_session_date_and_structured_norm_passes(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        norm = normalize_multi_tool_evidence(agg)
        self.assertIn("2026-12-15", norm["dates"])
        self.assertNotIn("allowed_numbers", norm)
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("On 2026-12-15, regime is SIDEWAYS with 2 accepted signals and 8 rejected signals."),
        )
        self.assertEqual(ev["evaluation_status"], "PASS")

    def test_19_correct_date_plus_unsupported_extra_number_review_required(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("On 2026-12-15, regime is SIDEWAYS with 2 accepted and 8 rejected signals across 12 sectors."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("12" in u for u in ev["unsupported_claims"]))

    def test_20_http_404_not_in_evidence_flagged(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS", missing_data=[])
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 2 accepted and 8 rejected signals; HTTP 404 observed."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("404" in u for u in ev["unsupported_claims"]))

    def test_21_http_code_in_unrelated_market_claim_flagged(self) -> None:
        agg = _aggregated_two_tools(
            accepted=2,
            rejected=8,
            regime="SIDEWAYS",
            missing_data=["nse_fo_bhavcopy: UNAVAILABLE — HTTP 404"],
        )
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 2 accepted and 8 rejected signals; F&O UNAVAILABLE (HTTP 404); 404 stocks rallied."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("404" in u for u in ev["unsupported_claims"]))

    def test_22_unrelated_number_matching_accepted_count_flagged(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 2 accepted and 8 rejected signals, with 8 additional stocks showing strength."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("8" in u for u in ev["unsupported_claims"]))


if __name__ == "__main__":
    unittest.main()
