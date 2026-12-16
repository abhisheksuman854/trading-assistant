import json
import unittest
from typing import Any, Dict

from backend.app.workflows.date_extractor import extract_explicit_date
from backend.app.workflows.research_agent import validate_proposed_action
from backend.app.workflows.research_tools import ResearchToolRegistry
from backend.app.workflows.tool_selection_experiment import (
    HYBRID_TOOL_SELECTION_DATASET,
    evaluate_hybrid_tool_selection_case,
    merge_and_validate_tool_arguments,
    validate_multi_tool_consistency,
)


class _StubService:
    def get_research_status(self) -> Dict[str, Any]:
        return {"latest_eod_date": "2026-12-15", "latest_research_date": "2026-12-15"}

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
        return {}


class TestDateExtractorAndHybridSelection(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = ResearchToolRegistry(_StubService(), is_synthetic=True)  # type: ignore[arg-type]

    # --- Date Extractor Unit Tests ---
    def test_01_supported_date_formats(self) -> None:
        for q in (
            "What was the regime on 2026-12-15?",
            "Why were signals rejected on 15 December 2026?",
            "Check data freshness for December 15, 2026.",
        ):
            res = extract_explicit_date(q)
            self.assertEqual(res["status"], "VALID", f"Failed for {q}: {res}")
            self.assertEqual(res["normalized_date"], "2026-12-15")

    def test_02_leap_year_valid_and_invalid(self) -> None:
        ok_leap = extract_explicit_date("Check 2024-02-29")
        self.assertEqual(ok_leap["status"], "VALID")
        self.assertEqual(ok_leap["normalized_date"], "2024-02-29")

        bad_leap = extract_explicit_date("Check 2025-02-29")
        self.assertEqual(bad_leap["status"], "INVALID")
        self.assertIsNone(bad_leap["normalized_date"])

    def test_03_invalid_month_and_day_values(self) -> None:
        for q in ("Check 2026-02-30", "Check 2026-13-01", "Check 2026-12-99"):
            res = extract_explicit_date(q)
            self.assertEqual(res["status"], "INVALID", f"Expected INVALID for {q}")
            self.assertIsNone(res["normalized_date"])

    def test_04_missing_dates_and_unrelated_numbers(self) -> None:
        for q in (
            "Why were 5 NIFTY 50 breakout signals rejected out of 100 stocks?",
            "What is the current NIFTY market regime in 2026?",
        ):
            res = extract_explicit_date(q)
            self.assertEqual(res["status"], "NOT_PRESENT", f"Failed for {q}: {res}")
            self.assertIsNone(res["normalized_date"])

    def test_05_repeated_identical_dates_treated_as_one(self) -> None:
        res = extract_explicit_date("On 2026-12-15 (December 15, 2026), what was the regime?")
        self.assertEqual(res["status"], "VALID")
        self.assertEqual(res["normalized_date"], "2026-12-15")

    def test_06_multiple_conflicting_dates_detected(self) -> None:
        res = extract_explicit_date("Compare 2026-12-14 and 2026-12-15.")
        self.assertEqual(res["status"], "CONFLICTING")
        self.assertIsNone(res["normalized_date"])

    def test_07_unsupported_relative_dates_detected(self) -> None:
        for q in ("How was today?", "Why were signals rejected yesterday?", "Check last Friday"):
            res = extract_explicit_date(q)
            self.assertEqual(res["status"], "UNSUPPORTED_RELATIVE", f"Failed for {q}")
            self.assertIsNone(res["normalized_date"])

    # --- Hybrid Pipeline Integration Tests ---
    def test_08_question_date_precedence_over_ai_proposed_date(self) -> None:
        # Qwen omits date OR proposes wrong date -> question's 15 December 2026 wins
        ok, merged, date_res, err = merge_and_validate_tool_arguments(
            "Why were signals rejected on 15 December 2026?",
            {"date": "2020-01-01"},
            ["get_signal_summary"],
            self.reg,
        )
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(date_res["status"], "VALID")
        self.assertEqual(merged, {"date": "2026-12-15"})

        # Also in permission gate
        raw = json.dumps({"action": "get_signal_summary", "arguments": {"date": "2020-01-01"}, "reason": "check"})
        allowed, _, _, _, clean_args = validate_proposed_action(
            raw,
            self.reg,
            step_count=0,
            max_steps=2,
            question="Why were signals rejected on 15 December 2026?",
        )
        self.assertTrue(allowed)
        self.assertEqual(clean_args["date"], "2026-12-15")

    def test_09_missing_date_drops_ai_invented_date(self) -> None:
        ok, merged, date_res, _ = merge_and_validate_tool_arguments(
            "What is the current NIFTY market regime?",
            {"date": "2026-12-16"},
            ["get_market_regime"],
            self.reg,
        )
        self.assertTrue(ok)
        self.assertEqual(date_res["status"], "NOT_PRESENT")
        self.assertEqual(merged, {})

    def test_10_invalid_conflicting_and_relative_dates_rejected(self) -> None:
        for q in (
            "What was the regime on 2026-02-30?",
            "Compare 2026-12-14 and 2026-12-15.",
            "Why were signals rejected yesterday?",
        ):
            ok, _, _, err = merge_and_validate_tool_arguments(q, {}, ["get_market_regime"], self.reg)
            self.assertFalse(ok, f"Expected rejection for {q}")
            self.assertIsNotNone(err)

            raw = json.dumps({"action": "get_market_regime", "reason": "check"})
            allowed, reason, _, _, _ = validate_proposed_action(raw, self.reg, step_count=0, max_steps=2, question=q)
            self.assertFalse(allowed)
            self.assertTrue(reason)

    def test_11_multi_tool_flag_consistency(self) -> None:
        ok1, err1 = validate_multi_tool_consistency(["get_signal_summary"], True)
        self.assertFalse(ok1)
        self.assertIn("single selected tool", str(err1))

        ok2, err2 = validate_multi_tool_consistency(["get_market_regime", "get_signal_summary"], False)
        self.assertFalse(ok2)
        self.assertIn("multiple selected tools", str(err2))

        ok3, err3 = validate_multi_tool_consistency(["get_signal_summary"], False)
        self.assertTrue(ok3)
        self.assertIsNone(err3)

    def test_12_hybrid_evaluator_recovers_date_when_qwen_omits_it(self) -> None:
        case = next(c for c in HYBRID_TOOL_SELECTION_DATASET if c["case_id"] == "SIG-02")
        raw = json.dumps({
            "selected_tools": ["get_signal_summary"],
            "arguments": {},
            "reason": "signals rejected on 15 December 2026",
            "needs_clarification": False,
            "multi_tool_needed": False,
        })
        ev = evaluate_hybrid_tool_selection_case(case, raw, self.reg)
        self.assertTrue(ev["selection_correct"])
        self.assertTrue(ev["explicit_date_extraction_ok"])
        self.assertEqual(ev["hybrid_arguments"], {"date": "2026-12-15"})
        self.assertTrue(ev["hybrid_argument_matches_expected"])
        self.assertTrue(ev["multi_tool_flag_consistent"])
        self.assertTrue(ev["gate_approved"])


if __name__ == "__main__":
    unittest.main()
