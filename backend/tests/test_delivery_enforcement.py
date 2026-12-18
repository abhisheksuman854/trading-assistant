import json
import unittest
from typing import Any, Dict
from unittest.mock import patch

from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.multi_tool_orchestrator import (
    deliver_multi_tool_response,
    evaluate_final_delivery,
    evaluate_multi_tool_synthesis,
    evaluate_response_disclosure,
    render_multi_tool_response,
    run_multi_tool_orchestrator,
)
from backend.tests.test_multi_tool_orchestrator import TestMultiToolOrchestrator, _FakeHTTPResp


def _chat_bytes(payload: Dict[str, Any]) -> bytes:
    return json.dumps({"message": {"content": json.dumps(payload)}}).encode("utf-8")


def _agg_with_counts(accepted: int = 2, rejected: int = 8) -> Dict[str, Any]:
    return {
        "question": "Signals and regime on 2026-12-15?",
        "overall_status": "SUCCESS",
        "plan_rejection_reason": None,
        "tool_results": {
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
                    "regime": "SIDEWAYS",
                    "decision": "NO TRADE",
                },
                "error": None,
            },
        },
        "failed_tools": [],
        "missing_data": [],
        "provenance": {},
    }


class TestDeliveryEnforcementAndDisclosureRobustness(unittest.TestCase):
    def test_e01_both_evaluators_pass_delivers_rendered_response(self) -> None:
        _, reg = TestMultiToolOrchestrator()._reg()
        narr = LocalResearchNarrator(enabled=True)
        plan_resp = _chat_bytes({
            "tool_1": "get_signal_summary",
            "tool_2": "get_market_regime",
            "needs_clarification": False,
            "requires_more_than_two_tools": False,
        })
        synth_resp = _chat_bytes({
            "explanation": "On 2026-12-15, NIFTY regime was SIDEWAYS with 0 accepted and 5 rejected signals.",
            "referenced_evidence_keys": ["get_signal_summary", "get_market_regime"],
            "observations": ["accepted_count=0", "rejected_count=5", "regime=SIDEWAYS"],
            "interpretations": ["No breakout signals qualified under SIDEWAYS regime."],
            "limitations": ["Synthetic read-only fixture."],
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan_resp), _FakeHTTPResp(synth_resp)]):
            out = run_multi_tool_orchestrator("Signals and regime on 2026-12-15", reg, narr)

        delivered = deliver_multi_tool_response(out)
        self.assertTrue(delivered["delivery_allowed"])
        self.assertEqual(delivered["delivery_status"], "PASS")
        self.assertEqual(delivered["delivered_response"], out["rendered_response"])

    def test_e02_disclosure_fail_blocks_delivery(self) -> None:
        agg = _agg_with_counts(accepted=2, rejected=8)
        agg["failed_tools"] = [{"tool_name": "get_data_freshness", "error": "timeout"}]
        synth = {
            "explanation": "SIDEWAYS regime with 2 accepted and 8 rejected signals.",
            "referenced_evidence_keys": ["get_signal_summary", "get_market_regime"],
            "observations": [],
            "interpretations": [],
            "limitations": [],
        }
        ev = evaluate_multi_tool_synthesis(agg, synth)
        rendered = '- get_signal_summary (SUCCESS): {"accepted_count": 2, "rejected_count": 8}\n- get_market_regime (SUCCESS): {"regime": "SIDEWAYS"}'
        disc = evaluate_response_disclosure(agg, rendered)
        delivery = evaluate_final_delivery(ev, disc, rendered_response=rendered)
        out = {"delivery": delivery, "rendered_response": rendered}

        delivered = deliver_multi_tool_response(out)
        self.assertFalse(delivered["delivery_allowed"])
        self.assertEqual(delivered["delivery_status"], "FAIL")
        self.assertIsNone(delivered["delivered_response"])

    def test_e03_synthesis_fail_blocks_delivery(self) -> None:
        _, reg = TestMultiToolOrchestrator()._reg()
        narr = LocalResearchNarrator(enabled=True)
        plan_resp = _chat_bytes({
            "tool_1": "get_signal_summary",
            "tool_2": "get_market_regime",
            "needs_clarification": False,
            "requires_more_than_two_tools": False,
        })
        synth_resp = _chat_bytes({
            "explanation": "On 2026-12-15, NIFTY regime is UPTREND with 0 accepted and 5 rejected signals.",
            "referenced_evidence_keys": ["get_signal_summary", "get_market_regime"],
            "observations": [],
            "interpretations": [],
            "limitations": [],
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan_resp), _FakeHTTPResp(synth_resp)]):
            out = run_multi_tool_orchestrator("Signals and regime on 2026-12-15", reg, narr)

        delivered = deliver_multi_tool_response(out)
        self.assertFalse(delivered["delivery_allowed"])
        self.assertEqual(delivered["delivery_status"], "FAIL")
        self.assertIsNone(delivered["delivered_response"])

    def test_e04_review_required_not_delivered_as_success(self) -> None:
        _, reg = TestMultiToolOrchestrator()._reg()
        narr = LocalResearchNarrator(enabled=True)
        plan_resp = _chat_bytes({
            "tool_1": "get_signal_summary",
            "tool_2": "get_market_regime",
            "needs_clarification": False,
            "requires_more_than_two_tools": False,
        })
        synth_resp = _chat_bytes({
            "explanation": "On 2026-12-15, 0 accepted and 5 rejected signals.",
            "referenced_evidence_keys": ["get_signal_summary", "get_market_regime"],
            "observations": ["regime=SIDEWAYS"],
            "interpretations": [],
            "limitations": [],
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan_resp), _FakeHTTPResp(synth_resp)]):
            out = run_multi_tool_orchestrator("Signals and regime on 2026-12-15", reg, narr)

        delivered = deliver_multi_tool_response(out)
        self.assertFalse(delivered["delivery_allowed"])
        self.assertEqual(delivered["delivery_status"], "REVIEW_REQUIRED")
        self.assertIsNone(delivered["delivered_response"])

    def test_e05_delivery_failed_not_delivered(self) -> None:
        out = {
            "delivery": {
                "delivery_status": "DELIVERY_FAILED",
                "delivery_allowed": False,
                "review_required": True,
                "reasons": ["Renderer failed"],
            },
            "rendered_response": "Partial text",
        }
        delivered = deliver_multi_tool_response(out)
        self.assertFalse(delivered["delivery_allowed"])
        self.assertEqual(delivered["delivery_status"], "DELIVERY_FAILED")
        self.assertIsNone(delivered["delivered_response"])

    def test_e06_missing_delivery_object_fails_closed(self) -> None:
        for payload in (None, {}, {"rendered_response": "Unvalidated text"}):
            delivered = deliver_multi_tool_response(payload)
            self.assertFalse(delivered["delivery_allowed"])
            self.assertEqual(delivered["delivery_status"], "DELIVERY_FAILED")
            self.assertIsNone(delivered["delivered_response"])

    def test_e07_malformed_delivery_object_fails_closed(self) -> None:
        for bad_delivery in ("PASS", [], {"delivery_allowed": "yes", "delivery_status": "PASS"}, {"delivery_allowed": True, "delivery_status": "UNKNOWN"}):
            delivered = deliver_multi_tool_response({"delivery": bad_delivery, "rendered_response": "Text"})
            self.assertFalse(delivered["delivery_allowed"])
            self.assertEqual(delivered["delivery_status"], "DELIVERY_FAILED")
            self.assertIsNone(delivered["delivered_response"])

    def test_e08_early_orchestrator_paths_carry_fail_closed_delivery(self) -> None:
        _, reg = TestMultiToolOrchestrator()._reg()
        narr = LocalResearchNarrator(enabled=False)
        out_failed = run_multi_tool_orchestrator("What is regime?", reg, narr)
        delivered_failed = deliver_multi_tool_response(out_failed)
        self.assertFalse(delivered_failed["delivery_allowed"])
        self.assertEqual(delivered_failed["delivery_status"], "DELIVERY_FAILED")

        narr_on = LocalResearchNarrator(enabled=True)
        ambig = _chat_bytes({"tool_1": None, "tool_2": None, "needs_clarification": True, "requires_more_than_two_tools": False})
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResp(ambig)):
            out_rej = run_multi_tool_orchestrator("Tell me about the market.", reg, narr_on)
        delivered_rej = deliver_multi_tool_response(out_rej)
        self.assertFalse(delivered_rej["delivery_allowed"])
        self.assertEqual(delivered_rej["delivery_status"], "FAIL")

    def test_e09_json_serialization_preserves_delivery_enforcement(self) -> None:
        _, reg = TestMultiToolOrchestrator()._reg()
        narr = LocalResearchNarrator(enabled=True)
        plan_resp = _chat_bytes({
            "tool_1": "get_signal_summary",
            "tool_2": "get_market_regime",
            "needs_clarification": False,
            "requires_more_than_two_tools": False,
        })
        synth_resp = _chat_bytes({
            "explanation": "On 2026-12-15, NIFTY regime is UPTREND with 0 accepted and 5 rejected signals.",
            "referenced_evidence_keys": ["get_signal_summary", "get_market_regime"],
            "observations": [],
            "interpretations": [],
            "limitations": [],
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan_resp), _FakeHTTPResp(synth_resp)]):
            out = run_multi_tool_orchestrator("Signals and regime on 2026-12-15", reg, narr)

        roundtrip = json.loads(json.dumps(out))
        delivered = deliver_multi_tool_response(roundtrip)
        self.assertFalse(delivered["delivery_allowed"])
        self.assertEqual(delivered["delivery_status"], "FAIL")
        self.assertIsNone(delivered["delivered_response"])

    def test_e10_disclosure_rejects_negated_failure_and_date_substring_counts(self) -> None:
        agg_fail = _agg_with_counts(accepted=2, rejected=8)
        agg_fail["failed_tools"] = [{"tool_name": "get_data_freshness", "error": "timeout"}]
        negated_rendered = (
            '- get_signal_summary (SUCCESS): {"accepted_count": 2, "rejected_count": 8}\n'
            '- get_market_regime (SUCCESS): {"regime": "SIDEWAYS"}\n'
            "Note: get_data_freshness did not fail and had no error."
        )
        disc_neg = evaluate_response_disclosure(agg_fail, negated_rendered)
        self.assertEqual(disc_neg["evaluation_status"], "FAIL")
        self.assertTrue(any("get_data_freshness" in d for d in disc_neg["missing_disclosures"]))

        agg_counts = _agg_with_counts(accepted=2, rejected=8)
        date_only_rendered = (
            "Session 2026-12-15: SIDEWAYS regime, 8 rejected signals."
        )
        disc_date = evaluate_response_disclosure(agg_counts, date_only_rendered)
        self.assertEqual(disc_date["evaluation_status"], "FAIL")
        self.assertTrue(any("accepted_signals:2" in d for d in disc_date["missing_disclosures"]))

    def test_e11_disclosure_accepts_additional_failure_keywords(self) -> None:
        agg_fail = _agg_with_counts(accepted=2, rejected=8)
        agg_fail["failed_tools"] = [{"tool_name": "get_data_freshness", "error": "aborted"}]
        rendered = (
            '- get_signal_summary (SUCCESS): {"accepted_count": 2, "rejected_count": 8}\n'
            '- get_market_regime (SUCCESS): {"regime": "SIDEWAYS"}\n'
            "- get_data_freshness (FAILED): aborted due to upstream exception."
        )
        disc = evaluate_response_disclosure(agg_fail, rendered)
        self.assertEqual(disc["evaluation_status"], "PASS", f"Unexpected failure: {disc}")


if __name__ == "__main__":
    unittest.main()
