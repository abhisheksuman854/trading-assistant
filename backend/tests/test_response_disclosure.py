import unittest
from typing import Any, Dict
from unittest.mock import patch

from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.multi_tool_orchestrator import (
    evaluate_final_delivery,
    evaluate_multi_tool_synthesis,
    evaluate_response_disclosure,
    render_multi_tool_response,
    run_multi_tool_orchestrator,
)
from backend.app.workflows.research_tools import ResearchToolRegistry


def _aggregated(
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
            },
            "error": None,
        },
    }
    for ft in failed_tools or []:
        tool_results[ft["tool_name"]] = {
            "tool_name": ft["tool_name"],
            "arguments": {},
            "execution_status": "FAILED",
            "is_empty_result": False,
            "result": None,
            "error": ft["error"],
        }
    return {
        "question": "Market regime and signal summary on 2026-12-15?",
        "overall_status": "PARTIAL_SUCCESS" if failed_tools else "SUCCESS",
        "plan_rejection_reason": None,
        "tool_results": tool_results,
        "failed_tools": failed_tools or [],
        "missing_data": missing_data or [],
        "provenance": {},
    }


def _synth(explanation: str, *, refs: list[str] | None = None, observations: list[str] | None = None, limitations: list[str] | None = None) -> Dict[str, Any]:
    return {
        "explanation": explanation,
        "referenced_evidence_keys": refs if refs is not None else ["get_signal_summary", "get_market_regime"],
        "observations": observations or [],
        "interpretations": [],
        "limitations": limitations or [],
    }


class TestResponseDisclosureContract(unittest.TestCase):
    def test_d01_failed_tool_disclosed_passes(self) -> None:
        agg = _aggregated(failed_tools=[{"tool_name": "get_data_freshness", "error": "timeout"}])
        synth = _synth(
            "On 2026-12-15, SIDEWAYS regime with 2 accepted and 8 rejected signals; get_data_freshness failed (timeout).",
            refs=["get_signal_summary", "get_market_regime", "get_data_freshness"],
        )
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)
        disc = evaluate_response_disclosure(agg, rendered)
        self.assertEqual(disc["evaluation_status"], "PASS", f"Unexpected disclosure failure: {disc}")

    def test_d02_failed_tool_hidden_in_internal_metadata_fails(self) -> None:
        agg = _aggregated(failed_tools=[{"tool_name": "get_data_freshness", "error": "timeout"}])
        rendered = (
            "Orchestration Status: SUCCESS | Synthesis Evaluation: PASS\n"
            '- get_signal_summary (SUCCESS): {"accepted_count": 2, "rejected_count": 8}\n'
            '- get_market_regime (SUCCESS): {"regime": "SIDEWAYS"}\n'
            "AI Synthesis: SIDEWAYS regime with 2 accepted and 8 rejected signals."
        )
        disc = evaluate_response_disclosure(agg, rendered)
        self.assertEqual(disc["evaluation_status"], "FAIL")
        self.assertTrue(any("get_data_freshness" in d for d in disc["missing_disclosures"]))

    def test_d03_missing_data_disclosed_passes(self) -> None:
        agg = _aggregated(missing_data=["nse_fo_bhavcopy: UNAVAILABLE — HTTP 404"])
        synth = _synth("On 2026-12-15, SIDEWAYS regime with 2 accepted and 8 rejected signals; F&O UNAVAILABLE (HTTP 404).")
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)
        disc = evaluate_response_disclosure(agg, rendered)
        self.assertEqual(disc["evaluation_status"], "PASS", f"Unexpected disclosure failure: {disc}")

    def test_d04_missing_data_omitted_fails(self) -> None:
        agg = _aggregated(missing_data=["nse_fo_bhavcopy: UNAVAILABLE — HTTP 404"])
        rendered = (
            "Orchestration Status: SUCCESS | Synthesis Evaluation: PASS\n"
            '- get_signal_summary (SUCCESS): {"accepted_count": 2, "rejected_count": 8}\n'
            '- get_market_regime (SUCCESS): {"regime": "SIDEWAYS"}\n'
            "AI Synthesis: SIDEWAYS regime with 2 accepted and 8 rejected signals."
        )
        disc = evaluate_response_disclosure(agg, rendered)
        self.assertEqual(disc["evaluation_status"], "FAIL")
        self.assertTrue(any("nse_fo_bhavcopy" in d for d in disc["missing_disclosures"]))

    def test_d05_successful_authoritative_result_preserved_passes(self) -> None:
        agg = _aggregated(accepted=2, rejected=8, regime="SIDEWAYS")
        synth = _synth("On 2026-12-15, SIDEWAYS regime with 2 accepted and 8 rejected signals.")
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)
        disc = evaluate_response_disclosure(agg, rendered)
        self.assertEqual(disc["evaluation_status"], "PASS")

    def test_d06_internal_observation_is_not_visible_disclosure(self) -> None:
        agg = _aggregated(missing_data=["nse_fo_bhavcopy: UNAVAILABLE — HTTP 404"])
        synth = _synth(
            "SIDEWAYS regime with 2 accepted and 8 rejected signals.",
            observations=["nse_fo_bhavcopy: UNAVAILABLE — HTTP 404"],
        )
        rendered = (
            '- get_signal_summary (SUCCESS): {"accepted_count": 2, "rejected_count": 8}\n'
            '- get_market_regime (SUCCESS): {"regime": "SIDEWAYS"}\n'
            f"AI Synthesis: {synth['explanation']}"
        )
        disc = evaluate_response_disclosure(agg, rendered)
        self.assertEqual(disc["evaluation_status"], "FAIL")
        self.assertTrue(any("nse_fo_bhavcopy" in d for d in disc["missing_disclosures"]))

    def test_d07_renderer_failure_prevents_pass_delivery(self) -> None:
        delivery_err = evaluate_final_delivery(
            {"evaluation_status": "PASS", "review_required": False},
            {"evaluation_status": "PASS", "review_required": False},
            rendered_response=None,
            render_error="renderer crashed",
        )
        self.assertEqual(delivery_err["delivery_status"], "DELIVERY_FAILED")
        self.assertFalse(delivery_err["delivery_allowed"])

        delivery_empty = evaluate_final_delivery(
            {"evaluation_status": "PASS", "review_required": False},
            {"evaluation_status": "PASS", "review_required": False},
            rendered_response="   ",
        )
        self.assertEqual(delivery_empty["delivery_status"], "DELIVERY_FAILED")
        self.assertFalse(delivery_empty["delivery_allowed"])

    def test_d08_disclosure_evaluator_not_run_prevents_pass_delivery(self) -> None:
        for state in (None, {"evaluation_status": "NOT_RUN"}):
            delivery = evaluate_final_delivery(
                {"evaluation_status": "PASS", "review_required": False},
                state,
                rendered_response="Some rendered output",
            )
            self.assertEqual(delivery["delivery_status"], "DELIVERY_FAILED")
            self.assertFalse(delivery["delivery_allowed"])

    def test_d09_synthesis_passes_disclosure_fails_blocks_delivery(self) -> None:
        delivery = evaluate_final_delivery(
            {"evaluation_status": "PASS", "review_required": False},
            {"evaluation_status": "FAIL", "review_required": True, "errors": ["Missing failed tool"]},
            rendered_response="Some rendered output",
        )
        self.assertEqual(delivery["delivery_status"], "FAIL")
        self.assertFalse(delivery["delivery_allowed"])

    def test_d10_synthesis_fails_disclosure_passes_blocks_delivery(self) -> None:
        delivery = evaluate_final_delivery(
            {"evaluation_status": "FAIL", "review_required": True, "errors": ["UPTREND contradiction"]},
            {"evaluation_status": "PASS", "review_required": False},
            rendered_response="Some rendered output",
        )
        self.assertEqual(delivery["delivery_status"], "FAIL")
        self.assertFalse(delivery["delivery_allowed"])

    def test_d11_contradictory_user_visible_content_fails(self) -> None:
        agg = _aggregated(accepted=2, rejected=8, regime="SIDEWAYS")
        synth = _synth("There were 2 accepted and 8 rejected signals. The market is currently in an UPTREND.")
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)
        disc = evaluate_response_disclosure(agg, rendered)
        self.assertEqual(disc["evaluation_status"], "FAIL")
        self.assertTrue(any("UPTREND" in c for c in disc["contradictions"]))

    def test_d12_no_disclosure_requirements_passes(self) -> None:
        agg = _aggregated(accepted=2, rejected=8, regime="SIDEWAYS", missing_data=[], failed_tools=[])
        synth = _synth("On 2026-12-15, SIDEWAYS regime with 2 accepted and 8 rejected signals.")
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = render_multi_tool_response(agg, synth, ev)
        disc = evaluate_response_disclosure(agg, rendered)
        delivery = evaluate_final_delivery(ev, disc, rendered_response=rendered)
        self.assertEqual(disc["evaluation_status"], "PASS")
        self.assertEqual(delivery["delivery_status"], "PASS")
        self.assertTrue(delivery["delivery_allowed"])

    def test_d13_orchestrator_integrates_disclosure_and_blocks_on_evaluator_exception(self) -> None:
        from backend.tests.test_multi_tool_orchestrator import TestMultiToolOrchestrator
        _, reg = TestMultiToolOrchestrator()._reg()
        narr = LocalResearchNarrator(enabled=True)
        plan_json = '{"tool_1": "get_signal_summary", "tool_2": "get_market_regime", "needs_clarification": false, "requires_more_than_two_tools": false}'
        synth_json = '{"explanation": "On 2026-12-15, SIDEWAYS regime with 0 accepted and 5 rejected signals.", "referenced_evidence_keys": ["get_signal_summary", "get_market_regime"], "observations": [], "interpretations": [], "limitations": []}'

        import json
        p_bytes = json.dumps({"message": {"content": plan_json}}).encode("utf-8")
        s_bytes = json.dumps({"message": {"content": synth_json}}).encode("utf-8")

        class _RawResp:
            def __init__(self, b: bytes) -> None:
                self._b = b
            def read(self) -> bytes:
                return self._b
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        with patch("urllib.request.urlopen", side_effect=[_RawResp(p_bytes), _RawResp(s_bytes)]):
            with patch("backend.app.workflows.multi_tool_orchestrator.evaluate_response_disclosure", side_effect=RuntimeError("boom")):
                out = run_multi_tool_orchestrator("Signals and regime on 2026-12-15", reg, narr)

        self.assertEqual(out["delivery"]["delivery_status"], "DELIVERY_FAILED")
        self.assertFalse(out["delivery"]["delivery_allowed"])


if __name__ == "__main__":
    unittest.main()
