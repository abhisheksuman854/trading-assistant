import unittest
from typing import Any, Dict

from backend.app.workflows.multi_tool_orchestrator import (
    evaluate_multi_tool_synthesis,
    normalize_multi_tool_evidence,
    render_multi_tool_response,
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

    def test_23_missing_data_omission_review_required(self) -> None:
        agg = _aggregated_two_tools(
            accepted=2,
            rejected=8,
            regime="SIDEWAYS",
            missing_data=["nse_fo_bhavcopy: UNAVAILABLE — HTTP 404"],
        )
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("On 2026-12-15, SIDEWAYS regime had 2 accepted signals and 8 rejected signals."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("missing_data" in e for e in ev["errors"]))

    def test_24_wrong_iso_date_review_required(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("On 2026-12-14, SIDEWAYS regime had 2 accepted signals and 8 rejected signals."),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("14" in u for u in ev["unsupported_claims"]))

    def test_25_unsupported_claim_in_interpretations_review_required(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "On 2026-12-15, SIDEWAYS regime had 2 accepted signals and 8 rejected signals.",
                interpretations=["87% chance of rally."],
            ),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("87%" in u for u in ev["unsupported_claims"]))

    def test_26_malformed_synthesis_fields_fail(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        bad_refs = evaluate_multi_tool_synthesis(
            agg,
            {
                "explanation": "SIDEWAYS regime with 2 accepted and 8 rejected signals.",
                "referenced_evidence_keys": "get_market_regime",
                "observations": [],
                "interpretations": [],
                "limitations": [],
            },
        )
        self.assertEqual(bad_refs["evaluation_status"], "FAIL")
        self.assertTrue(any("referenced_evidence_keys" in e for e in bad_refs["errors"]))

        blank_exp = evaluate_multi_tool_synthesis(agg, _synth("   "))
        self.assertEqual(blank_exp["evaluation_status"], "FAIL")
        self.assertTrue(any("Empty explanation" in e for e in blank_exp["errors"]))

    def test_27_properly_disclosed_partial_tool_failure_passes(self) -> None:
        agg = _aggregated_two_tools(
            accepted=2,
            rejected=8,
            regime="SIDEWAYS",
            failed_tools=[{"tool_name": "get_data_freshness", "error": "timeout"}],
        )
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "On 2026-12-15, SIDEWAYS regime had 2 accepted signals and 8 rejected signals; "
                "get_data_freshness failed (timeout).",
                refs=["get_signal_summary", "get_market_regime", "get_data_freshness"],
            ),
        )
        self.assertEqual(ev["evaluation_status"], "PASS", f"Unexpected warnings: {ev}")

    def test_28_unsupported_regime_token_fails(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("SIDEWAYS regime: 2 accepted and 8 rejected signals due to REGIME_DOWNTREND."),
        )
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("REGIME_DOWNTREND" in c for c in ev["contradictions"]))

    def test_29_valid_number_word_and_kv_claims_pass(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "Two accepted signals and eight rejected signals in SIDEWAYS regime.",
                observations=["accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["evaluation_status"], "PASS", f"Unexpected warnings: {ev}")

    def test_30_multiple_claims_in_one_sentence_review_required(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "SIDEWAYS regime: 2 accepted and 8 rejected signals, with 8 additional stocks "
                "and an 8% probability."
            ),
        )
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("8%" in u for u in ev["unsupported_claims"]))
        self.assertTrue(any("'8'" in u for u in ev["unsupported_claims"]))

    def test_31_positive_regime_contradiction_fails(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "The market is currently in an UPTREND.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("UPTREND" in c for c in ev["contradictions"]))

    def test_32_negated_uptrend_no_regime_contradiction(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "SIDEWAYS regime: the evidence does not establish an UPTREND.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [], f"Unexpected contradictions: {ev['contradictions']}")
        self.assertEqual(ev["evaluation_status"], "PASS")

    def test_33_negated_downtrend_no_regime_contradiction(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "SIDEWAYS regime: there is no confirmed DOWNTREND.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [], f"Unexpected contradictions: {ev['contradictions']}")
        self.assertEqual(ev["evaluation_status"], "PASS")

    def test_34_negated_transition_no_regime_contradiction(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "SIDEWAYS regime: current data does not indicate TRANSITION.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [], f"Unexpected contradictions: {ev['contradictions']}")
        self.assertEqual(ev["evaluation_status"], "PASS")

    def test_35_uncertain_uptrend_review_required_not_contradiction(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "The market may enter an UPTREND.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [], f"Unexpected contradictions: {ev['contradictions']}")
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")

    def test_36_mixed_positive_and_negative_regime_fails(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "The market is not SIDEWAYS; it is currently in an UPTREND.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("UPTREND" in c for c in ev["contradictions"]))

    def test_37_negated_uptrend_plus_unsupported_qualitative_review_required(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "The evidence does not establish an UPTREND, but strong bullish momentum confirms a breakout.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [], f"Unexpected contradictions: {ev['contradictions']}")
        self.assertNotEqual(ev["evaluation_status"], "FAIL")

    def test_38_negated_uptrend_with_supported_sideways_no_contradiction(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "UPTREND was not observed; SIDEWAYS remains the regime.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [], f"Unexpected contradictions: {ev['contradictions']}")
        self.assertEqual(ev["evaluation_status"], "PASS")

    def test_39_coordinated_clause_negation_does_not_leak_to_uptrend_fails(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "There is no evidence of strength, and the market is currently in an UPTREND.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("UPTREND" in c for c in ev["contradictions"]))

    def test_40_not_only_is_positive_assertion_fails(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "Not only is the market in an UPTREND, but buying pressure is increasing.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("UPTREND" in c for c in ev["contradictions"]))

    def test_41_ordinary_negation_remains_pass(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "SIDEWAYS regime: the evidence does not establish an UPTREND.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [])
        self.assertEqual(ev["evaluation_status"], "PASS")

    def test_42_no_confirmed_downtrend_remains_pass(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "SIDEWAYS regime: no confirmed DOWNTREND exists.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [])
        self.assertEqual(ev["evaluation_status"], "PASS")

    def test_43_negation_after_regime_word_remains_pass(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "UPTREND was not observed; SIDEWAYS remains the regime.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [])
        self.assertEqual(ev["evaluation_status"], "PASS")

    def test_44_genuine_uncertainty_remains_review_required(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth(
                "The market may enter an UPTREND.",
                observations=["regime=SIDEWAYS", "accepted_count=2", "rejected_count=8"],
            ),
        )
        self.assertEqual(ev["contradictions"], [])
        self.assertTrue(any("Uncertain" in u and "UPTREND" in u for u in ev["unsupported_claims"]))
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")

    def test_45_renderer_completeness_for_pass_and_missing_data(self) -> None:
        agg = _aggregated_two_tools(
            accepted=2,
            rejected=8,
            regime="SIDEWAYS",
            missing_data=["nse_fo_bhavcopy: UNAVAILABLE — HTTP 404"],
        )
        expl = "On 2026-12-15, SIDEWAYS regime with 2 accepted and 8 rejected signals; F&O UNAVAILABLE (HTTP 404)."
        synth = _synth(expl)
        ev = evaluate_multi_tool_synthesis(agg, synth)
        self.assertEqual(ev["evaluation_status"], "PASS")

        rendered = render_multi_tool_response(agg, synth, ev)
        self.assertIn("Orchestration Status: SUCCESS | Synthesis Evaluation: PASS", rendered)
        self.assertIn("get_signal_summary (SUCCESS", rendered)
        self.assertIn("get_market_regime (SUCCESS", rendered)
        self.assertIn('"regime": "SIDEWAYS"', rendered)
        self.assertIn("Missing Data: nse_fo_bhavcopy: UNAVAILABLE — HTTP 404", rendered)
        self.assertIn(f"AI Synthesis (Non-Authoritative, Evaluation=PASS): {expl}", rendered)

    def test_46_renderer_banners_for_review_required_and_fail(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")

        review_synth = _synth("There were 2 accepted and 8 rejected signals.")
        review_ev = evaluate_multi_tool_synthesis(agg, review_synth)
        self.assertEqual(review_ev["evaluation_status"], "REVIEW_REQUIRED")
        review_rendered = render_multi_tool_response(agg, review_synth, review_ev)
        self.assertIn("[REVIEW_REQUIRED] Human review required; authoritative tool outputs below:", review_rendered)
        self.assertIn('"regime": "SIDEWAYS"', review_rendered)
        self.assertIn(
            "AI Synthesis (Non-Authoritative, Evaluation=REVIEW_REQUIRED): There were 2 accepted and 8 rejected signals.",
            review_rendered,
        )

        fail_synth = _synth("There were 2 accepted and 8 rejected signals. The market is currently in an UPTREND.")
        fail_ev = evaluate_multi_tool_synthesis(agg, fail_synth)
        self.assertEqual(fail_ev["evaluation_status"], "FAIL")
        fail_rendered = render_multi_tool_response(agg, fail_synth, fail_ev)
        self.assertIn("[FAIL] Human review required; authoritative tool outputs below:", fail_rendered)
        self.assertIn('"regime": "SIDEWAYS"', fail_rendered)
        self.assertIn(
            "AI Synthesis (Non-Authoritative, Evaluation=FAIL): There were 2 accepted and 8 rejected signals. The market is currently in an UPTREND.",
            fail_rendered,
        )

    def test_47_characterization_explanation_vs_observations_disclosure(self) -> None:
        # Updated for Lesson 10.30: regime disclosure now inspects synthesis_obj["explanation"],
        # so observations=["regime=SIDEWAYS"] no longer masks an explanation that omits SIDEWAYS.
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        synth = _synth(
            "There were 2 accepted and 8 rejected signals.",
            observations=["regime=SIDEWAYS"],
        )
        ev = evaluate_multi_tool_synthesis(agg, synth)
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("regime" in e for e in ev["errors"]))

        rendered = render_multi_tool_response(agg, synth, ev)
        self.assertIn('"regime": "SIDEWAYS"', rendered)
        self.assertIn(
            "AI Synthesis (Non-Authoritative, Evaluation=REVIEW_REQUIRED): There were 2 accepted and 8 rejected signals.",
            rendered,
        )

    def test_48_single_metric_count_mismatch_with_valid_second_count_fails(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        ev = evaluate_multi_tool_synthesis(
            agg,
            _synth("There were 3 accepted and 8 rejected signals. The market remains SIDEWAYS."),
        )
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("accepted_signals mismatch" in c and "3" in c for c in ev["contradictions"]))
        self.assertFalse(any("rejected_signals mismatch" in c for c in ev["contradictions"]))


class TestSynthesisVsResponseDisclosure(unittest.TestCase):
    def test_d01_regime_in_explanation_passes_synthesis_disclosure(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        synth = _synth("On 2026-12-15, market regime is SIDEWAYS with 2 accepted and 8 rejected signals.")
        ev = evaluate_multi_tool_synthesis(agg, synth)
        self.assertEqual(ev["evaluation_status"], "PASS")
        self.assertIn("SIDEWAYS", synth["explanation"])

    def test_d02_regime_only_in_internal_observations_must_not_pass_explanation_disclosure(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        synth = _synth(
            "There were 2 accepted and 8 rejected signals.",
            observations=["regime=SIDEWAYS"],
        )
        ev = evaluate_multi_tool_synthesis(agg, synth)
        self.assertNotIn("SIDEWAYS", synth["explanation"])
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(any("regime" in e for e in ev["errors"]))

    def test_d03_regime_absent_from_explanation_but_present_in_authoritative_output(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        synth = _synth("There were 2 accepted and 8 rejected signals.")
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)

        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertIn('"regime": "SIDEWAYS"', rendered)

    def test_d04_regime_only_in_non_rendered_metadata_fails_response_disclosure(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        agg["tool_results"]["get_market_regime"]["result"] = {"session_date": "2026-12-15"}
        agg["tool_results"]["get_signal_summary"]["result"]["rejected"] = []
        synth = _synth(
            "There were 2 accepted and 8 rejected signals.",
            observations=["regime=SIDEWAYS"],
        )
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)

        self.assertNotIn("sideways", rendered.lower())

    def test_d05_missing_data_in_rendered_missing_data_section_passes_response_disclosure(self) -> None:
        agg = _aggregated_two_tools(
            accepted=2,
            rejected=8,
            regime="SIDEWAYS",
            missing_data=["nse_fo_bhavcopy: UNAVAILABLE — HTTP 404"],
        )
        synth = _synth("SIDEWAYS regime with 2 accepted and 8 rejected signals; F&O UNAVAILABLE (HTTP 404).")
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)

        self.assertEqual(ev["evaluation_status"], "PASS")
        self.assertIn("Missing Data: nse_fo_bhavcopy: UNAVAILABLE — HTTP 404", rendered)

    def test_d06_failed_tool_disclosed_in_visible_authoritative_output(self) -> None:
        agg = _aggregated_two_tools(
            accepted=2,
            rejected=8,
            regime="SIDEWAYS",
            failed_tools=[{"tool_name": "get_data_freshness", "error": "timeout"}],
        )
        synth = _synth(
            "SIDEWAYS regime with 2 accepted and 8 rejected signals; get_data_freshness failed (timeout).",
            refs=["get_signal_summary", "get_market_regime", "get_data_freshness"],
        )
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)

        self.assertEqual(ev["evaluation_status"], "PASS")
        self.assertIn("get_data_freshness (FAILED", rendered)
        self.assertIn("error=timeout", rendered)

    def test_d07_failed_tool_only_in_internal_limitations_fails_response_disclosure(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        agg["failed_tools"] = [{"tool_name": "get_data_freshness", "error": "timeout"}]
        synth = _synth(
            "SIDEWAYS regime with 2 accepted and 8 rejected signals.",
            limitations=["get_data_freshness failed (timeout)."],
        )
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)

        self.assertNotIn("get_data_freshness", rendered)

    def test_d08_contradictory_explanation_fails_while_authoritative_result_remains_visible(self) -> None:
        agg = _aggregated_two_tools(accepted=2, rejected=8, regime="SIDEWAYS")
        synth = _synth("There were 2 accepted and 8 rejected signals. The market regime is UPTREND.")
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)

        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("UPTREND" in c for c in ev["contradictions"]))
        self.assertIn("[FAIL] Human review required; authoritative tool outputs below:", rendered)
        self.assertIn('"regime": "SIDEWAYS"', rendered)


if __name__ == "__main__":
    unittest.main()
