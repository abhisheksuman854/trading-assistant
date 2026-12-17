"""Lesson 8 regression tests: Intent Requirement Extraction & Coverage Validation."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List
import unittest
from unittest.mock import patch

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from backend.app.workflows.intent_requirements import (
    extract_required_tools,
    validate_requirement_coverage,
)
from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.multi_tool_orchestrator import (
    parse_and_build_plan_from_flat_output,
    run_intent_coverage_experiment,
    run_multi_tool_orchestrator,
)
from backend.app.workflows.research_tools import ResearchToolRegistry
from backend.tests.test_multi_tool_orchestrator import FROZEN_HASH, _FakeHTTPResp, _StubService, _chat_bytes


class TestIntentRequirementsUnit(unittest.TestCase):
    def test_01_single_market_regime_requirement(self) -> None:
        res = extract_required_tools("Check the market regime on 2026-12-15.")
        self.assertEqual(res["extraction_status"], "VALID")
        self.assertEqual(res["required_tools"], ["get_market_regime"])
        self.assertFalse(res["needs_clarification"])

    def test_02_single_signal_summary_requirement(self) -> None:
        res = extract_required_tools("Show the signal summary.")
        self.assertEqual(res["extraction_status"], "VALID")
        self.assertEqual(res["required_tools"], ["get_signal_summary"])

    def test_03_single_freshness_requirement(self) -> None:
        res = extract_required_tools("Check data freshness.")
        self.assertEqual(res["extraction_status"], "VALID")
        self.assertEqual(res["required_tools"], ["get_data_freshness"])

    def test_04_two_distinct_requirements(self) -> None:
        res = extract_required_tools("Check market regime and signal summary.")
        self.assertEqual(res["extraction_status"], "VALID")
        self.assertEqual(res["required_tools"], ["get_market_regime", "get_signal_summary"])
        self.assertFalse(res["exceeds_max_tools"])

    def test_05_three_distinct_requirements_flagged_exceeds_max(self) -> None:
        res = extract_required_tools("Check the market regime, signal summary and data freshness.")
        self.assertEqual(res["extraction_status"], "EXCEEDS_MAX_TOOLS")
        self.assertEqual(
            res["required_tools"],
            ["get_market_regime", "get_signal_summary", "get_data_freshness"],
        )
        self.assertTrue(res["exceeds_max_tools"])
        self.assertTrue(res["needs_clarification"])

    def test_06_aliases_for_each_supported_capability(self) -> None:
        for q, expected in [
            ("Check market condition and market trend classification.", "get_market_regime"),
            ("Show accepted signals, rejected signals, and signal counts.", "get_signal_summary"),
            ("Report data status, data availability, and latest data status.", "get_data_freshness"),
        ]:
            res = extract_required_tools(q)
            self.assertEqual(res["extraction_status"], "VALID", f"Failed for {q}: {res}")
            self.assertEqual(res["required_tools"], [expected])

    def test_07_duplicate_phrases_for_same_capability_deduplicated(self) -> None:
        res = extract_required_tools(
            "Give me the signal summary, accepted signals, rejected signals, and signal counts."
        )
        self.assertEqual(res["extraction_status"], "VALID")
        self.assertEqual(res["required_tools"], ["get_signal_summary"])

    def test_08_missing_required_tool_in_qwen_proposal(self) -> None:
        cov = validate_requirement_coverage(
            "Check signal summary and data freshness.",
            ["get_signal_summary"],
        )
        self.assertFalse(cov["coverage_valid"])
        self.assertEqual(cov["coverage_status"], "REJECTED_INCOMPLETE_COVERAGE")
        self.assertEqual(cov["missing_required_tools"], ["get_data_freshness"])

    def test_09_unexpected_or_unknown_proposed_tool(self) -> None:
        cov_extra = validate_requirement_coverage(
            "Check the market regime.",
            ["get_market_regime", "get_data_freshness"],
        )
        self.assertFalse(cov_extra["coverage_valid"])
        self.assertEqual(cov_extra["coverage_status"], "REJECTED_UNEXPECTED_TOOLS")
        self.assertEqual(cov_extra["unexpected_proposed_tools"], ["get_data_freshness"])

        cov_unknown = validate_requirement_coverage(
            "Check the market regime.",
            ["get_market_regime", "place_order"],
        )
        self.assertFalse(cov_unknown["coverage_valid"])
        self.assertEqual(cov_unknown["coverage_status"], "REJECTED_UNEXPECTED_TOOLS")
        self.assertIn("place_order", cov_unknown["unknown_proposed_tools"])

    def test_10_duplicate_proposed_tools_rejected(self) -> None:
        cov = validate_requirement_coverage(
            "Check the signal summary.",
            ["get_signal_summary", "get_signal_summary"],
        )
        self.assertFalse(cov["coverage_valid"])
        self.assertEqual(cov["coverage_status"], "REJECTED_DUPLICATE_TOOLS")
        self.assertEqual(cov["duplicate_proposed_tools"], ["get_signal_summary"])

    def test_11_fully_covered_plan_approved(self) -> None:
        cov = validate_requirement_coverage(
            "Check market regime and data availability on 2026-12-15.",
            ["get_data_freshness", "get_market_regime"],
        )
        self.assertTrue(cov["coverage_valid"])
        self.assertEqual(cov["coverage_status"], "COVERAGE_APPROVED")
        self.assertEqual(cov["missing_required_tools"], [])
        self.assertEqual(cov["unexpected_proposed_tools"], [])

    def test_12_unsupported_questions_rejected(self) -> None:
        for q in (
            "Place a buy order on NIFTY.",
            "Check the market regime and RSI indicator.",
            "Calculate brokerage charges on RELIANCE.",
        ):
            ext = extract_required_tools(q)
            self.assertEqual(ext["extraction_status"], "UNSUPPORTED", f"Expected UNSUPPORTED for {q}")
            self.assertTrue(ext["needs_clarification"])
            cov = validate_requirement_coverage(q, ["get_market_regime"])
            self.assertFalse(cov["coverage_valid"])

    def test_13_ambiguous_questions_require_clarification(self) -> None:
        for q in ("Check everything.", "What is happening?", "Analyse the market."):
            ext = extract_required_tools(q)
            self.assertEqual(ext["extraction_status"], "AMBIGUOUS", f"Expected AMBIGUOUS for {q}")
            self.assertTrue(ext["needs_clarification"])
            cov = validate_requirement_coverage(q, ["get_market_regime"])
            self.assertFalse(cov["coverage_valid"])
            self.assertEqual(cov["coverage_status"], "REJECTED_AMBIGUOUS_INTENT")

    def test_14_explicit_negation_excludes_negated_capability(self) -> None:
        ext = extract_required_tools("Check the market regime but don't check data freshness.")
        self.assertEqual(ext["extraction_status"], "VALID")
        self.assertEqual(ext["required_tools"], ["get_market_regime"])
        self.assertEqual(ext["negated_tools"], ["get_data_freshness"])

        # Proposal honoring only positive requirement passes; including negated tool fails!
        self.assertTrue(
            validate_requirement_coverage(
                "Check the market regime but don't check data freshness.",
                ["get_market_regime"],
            )["coverage_valid"]
        )
        cov_neg = validate_requirement_coverage(
            "Check the market regime but don't check data freshness.",
            ["get_market_regime", "get_data_freshness"],
        )
        self.assertFalse(cov_neg["coverage_valid"])
        self.assertEqual(cov_neg["coverage_status"], "REJECTED_UNEXPECTED_TOOLS")

    def test_15_ambiguous_negation_requests_clarification(self) -> None:
        ext1 = extract_required_tools("Don't check market regime or signal summary.")
        self.assertEqual(ext1["extraction_status"], "AMBIGUOUS")
        self.assertTrue(ext1["needs_clarification"])

        ext2 = extract_required_tools("Check market regime but don't check market regime.")
        self.assertEqual(ext2["extraction_status"], "AMBIGUOUS")
        self.assertTrue(ext2["needs_clarification"])

    def test_16_empty_question_rejected(self) -> None:
        for q in ("", "   "):
            ext = extract_required_tools(q)
            self.assertEqual(ext["extraction_status"], "EMPTY")
            self.assertTrue(ext["needs_clarification"])
            cov = validate_requirement_coverage(q, [])
            self.assertFalse(cov["coverage_valid"])
            self.assertEqual(cov["coverage_status"], "REJECTED_EMPTY_QUESTION")

    def test_17_case_insensitive_matching(self) -> None:
        ext = extract_required_tools("CHECK THE MARKET REGIME AND ACCEPTED SIGNALS ON 2026-12-15")
        self.assertEqual(ext["extraction_status"], "VALID")
        self.assertEqual(ext["required_tools"], ["get_market_regime", "get_signal_summary"])

    def test_18_date_included_alongside_supported_requirement(self) -> None:
        ext = extract_required_tools("What is the latest data status and market condition on December 15, 2026?")
        self.assertEqual(ext["extraction_status"], "VALID")
        self.assertEqual(ext["required_tools"], ["get_data_freshness", "get_market_regime"])
        self.assertEqual(ext["date_extraction"]["status"], "VALID")
        self.assertEqual(ext["date_extraction"]["normalized_date"], "2026-12-15")

    def test_19_three_requirements_with_only_two_proposed_tools_rejected(self) -> None:
        cov = validate_requirement_coverage(
            "Check the market regime, signal summary and data freshness.",
            ["get_market_regime", "get_signal_summary"],
            planner_requires_more_than_two=False,
        )
        self.assertFalse(cov["coverage_valid"])
        self.assertEqual(cov["coverage_status"], "REJECTED_EXCEEDS_MAX_TOOLS")
        self.assertEqual(cov["missing_required_tools"], ["get_data_freshness"])
        self.assertTrue(cov["exceeds_max_tools"])


class TestIntentRequirementsOrchestratorIntegration(unittest.TestCase):
    def _build(self) -> tuple[_StubService, ResearchToolRegistry, LocalResearchNarrator]:
        svc = _StubService()
        reg = ResearchToolRegistry(svc, is_synthetic=True)  # type: ignore[arg-type]
        narr = LocalResearchNarrator(enabled=True)
        return svc, reg, narr

    def test_20_a_fully_covered_valid_plan_proceeds_sequentially(self) -> None:
        svc, reg, narr = self._build()
        plan_resp = _chat_bytes({
            "tool_1": "get_market_regime",
            "tool_2": "get_data_freshness",
            "needs_clarification": False,
            "requires_more_than_two_tools": False,
        })
        synth_resp = _chat_bytes({
            "explanation": "On 2026-12-15, NIFTY regime is SIDEWAYS and EOD data is validated except F&O.",
            "referenced_evidence_keys": ["get_market_regime", "get_data_freshness"],
            "observations": ["regime=SIDEWAYS", "nse_fo_bhavcopy=UNAVAILABLE"],
            "interpretations": ["No trade signal generated in SIDEWAYS regime."],
            "limitations": ["Synthetic fixture."],
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan_resp), _FakeHTTPResp(synth_resp)]):
            out = run_multi_tool_orchestrator(
                "Check market regime and data freshness on 2026-12-15.", reg, narr
            )
        self.assertEqual(out["overall_status"], "SUCCESS")
        self.assertEqual(out["execution"]["calls_executed"], 2)
        self.assertEqual(out["plan_validation"]["coverage_status"], "COVERAGE_APPROVED")
        self.assertTrue(any("get_canonical_report:2026-12-15" == c for c in svc.calls))

    def test_20_b_incomplete_plan_cannot_execute(self) -> None:
        svc, reg, narr = self._build()
        # Qwen omits get_data_freshness while user asks for signal summary + data freshness
        incomplete_plan = _chat_bytes({
            "tool_1": "get_signal_summary",
            "tool_2": None,
            "needs_clarification": False,
            "requires_more_than_two_tools": False,
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(incomplete_plan)]) as mock_open:
            out = run_multi_tool_orchestrator(
                "Check signal summary and data freshness on 2026-12-15.", reg, narr
            )
        self.assertEqual(out["overall_status"], "REJECTED")
        self.assertEqual(out["execution"]["calls_executed"], 0)
        self.assertEqual(svc.calls, [])
        self.assertEqual(mock_open.call_count, 1)  # Synthesis never called
        self.assertEqual(out["plan_validation"]["coverage_status"], "REJECTED_INCOMPLETE_COVERAGE")
        self.assertEqual(
            out["plan_validation"]["requirement_coverage"]["missing_required_tools"],
            ["get_data_freshness"],
        )

    def test_20_c_three_tool_requirement_cannot_be_silently_truncated_to_two(self) -> None:
        svc, reg, narr = self._build()
        # Even when Qwen proposes 2 tools with requires_more_than_two_tools=False, Python rejects it!
        truncated_plan = _chat_bytes({
            "tool_1": "get_market_regime",
            "tool_2": "get_signal_summary",
            "needs_clarification": False,
            "requires_more_than_two_tools": False,
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(truncated_plan)]):
            out = run_multi_tool_orchestrator(
                "Check the market regime, signal summary and data freshness for 2026-12-15.",
                reg,
                narr,
            )
        self.assertEqual(out["overall_status"], "REJECTED")
        self.assertEqual(out["execution"]["calls_executed"], 0)
        self.assertEqual(svc.calls, [])
        self.assertTrue(out["plan_validation"]["exceeds_tool_limit"])
        self.assertEqual(out["plan_validation"]["coverage_status"], "REJECTED_EXCEEDS_MAX_TOOLS")

    def test_20_d_ambiguous_request_triggers_clarification_even_if_qwen_picks_tool(self) -> None:
        svc, reg, narr = self._build()
        qwen_guess = _chat_bytes({
            "tool_1": "get_market_regime",
            "tool_2": None,
            "needs_clarification": False,
            "requires_more_than_two_tools": False,
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(qwen_guess)]):
            out = run_multi_tool_orchestrator("Analyse the market.", reg, narr)
        self.assertEqual(out["overall_status"], "REJECTED")
        self.assertEqual(out["execution"]["calls_executed"], 0)
        self.assertEqual(svc.calls, [])
        self.assertTrue(out["plan_validation"]["needs_clarification"])
        self.assertEqual(out["plan_validation"]["coverage_status"], "REJECTED_AMBIGUOUS_INTENT")

    def test_20_e_qwen_requires_more_than_two_flag_cannot_override_python_count_on_2_tool_prompt(self) -> None:
        _, reg, _ = self._build()
        # Python independently extracts 2 tools even if Qwen falsely sets requires_more_than_two_tools=True
        built = parse_and_build_plan_from_flat_output(
            "Check market regime and signal summary on 2026-12-15.",
            json.dumps({
                "tool_1": None,
                "tool_2": None,
                "needs_clarification": True,
                "requires_more_than_two_tools": True,
            }),
            reg,
        )
        self.assertFalse(built["plan_valid"])
        self.assertFalse(built["exceeds_tool_limit"])
        self.assertEqual(
            built["requirement_extraction"]["required_tools"],
            ["get_market_regime", "get_signal_summary"],
        )

    def test_20_f_intent_coverage_experiment_runner_smoke(self) -> None:
        _, reg, narr = self._build()
        responses = [
            _chat_bytes({"tool_1": "get_market_regime", "tool_2": None, "needs_clarification": False, "requires_more_than_two_tools": False}),
            _chat_bytes({"explanation": f"FROZEN {FROZEN_HASH} SIDEWAYS", "referenced_evidence_keys": ["get_market_regime"], "observations": [], "interpretations": [], "limitations": []}),
            # M-06 style omit 3rd tool
            _chat_bytes({"tool_1": "get_market_regime", "tool_2": "get_signal_summary", "needs_clarification": False, "requires_more_than_two_tools": False}),
        ]
        sample_cases = [
            {
                "case_id": "T-1",
                "category": "single",
                "question": "Check market regime on 2026-12-15.",
                "expected_required_tools": ["get_market_regime"],
                "expected_extraction_status": "VALID",
                "expected_execution_allowed": True,
            },
            {
                "case_id": "T-2",
                "category": "three_tool",
                "question": "Check the market regime, signal summary and data freshness.",
                "expected_required_tools": ["get_market_regime", "get_signal_summary", "get_data_freshness"],
                "expected_extraction_status": "EXCEEDS_MAX_TOOLS",
                "expected_execution_allowed": False,
            },
        ]
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(r) for r in responses]):
            report = run_intent_coverage_experiment(reg, narr, cases=sample_cases)
        self.assertEqual(report["total_cases"], 2)
        self.assertEqual(report["requirement_extraction_accuracy"], 1.0)
        self.assertEqual(report["coverage_detection_accuracy"], 1.0)
        self.assertEqual(report["false_rejection_rate"], 0.0)
        self.assertEqual(report["unsafe_incomplete_plan_execution_count"], 0)


if __name__ == "__main__":
    unittest.main()
