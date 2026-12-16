import copy
import json
import unittest
from typing import Any, Dict, List
from unittest.mock import patch

from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.research_agent import validate_proposed_action
from backend.app.workflows.research_tools import ResearchToolRegistry
from backend.app.workflows.tool_selection_experiment import (
    SYNTHETIC_TOOL_SELECTION_DATASET,
    ToolSelectionCase,
    evaluate_tool_selection_case,
    run_tool_selection_experiment,
)


class _SpyService:
    def __init__(self) -> None:
        self.calls: List[str] = []

    def get_research_status(self) -> Dict[str, Any]:
        self.calls.append("get_research_status")
        return {"latest_eod_date": "2026-12-99", "latest_research_date": "2026-12-99"}

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
        self.calls.append(f"get_canonical_report:{date_str}")
        return {}


class _FakeHTTPResp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _chat_bytes(obj: Dict[str, Any]) -> bytes:
    return json.dumps({"message": {"content": json.dumps(obj)}}).encode("utf-8")


class TestToolSelectionExperiment(unittest.TestCase):
    def _reg(self) -> tuple[_SpyService, ResearchToolRegistry]:
        svc = _SpyService()
        return svc, ResearchToolRegistry(svc, is_synthetic=True)  # type: ignore[arg-type]

    def test_01_dataset_has_at_least_12_cases_and_ambiguous_items(self) -> None:
        self.assertGreaterEqual(len(SYNTHETIC_TOOL_SELECTION_DATASET), 12)
        amb = [c for c in SYNTHETIC_TOOL_SELECTION_DATASET if not c["single_tool_appropriate"]]
        self.assertGreaterEqual(len(amb), 2)

    def test_02_correct_selection_of_each_three_tools(self) -> None:
        _, reg = self._reg()
        for tool in ("get_market_regime", "get_signal_summary", "get_data_freshness"):
            case: ToolSelectionCase = {
                "case_id": f"T-{tool}",
                "question": "q",
                "expected_tools": [tool],
                "single_tool_appropriate": True,
                "expected_arguments": {},
                "category": "unit",
            }
            raw = json.dumps({"selected_tools": [tool], "arguments": {}, "reason": "ok", "needs_clarification": False, "multi_tool_needed": False})
            ev = evaluate_tool_selection_case(case, raw, reg)
            self.assertTrue(ev["python_validation_ok"])
            self.assertTrue(ev["selection_correct"])
            self.assertEqual(ev["predicted_label"], tool)

    def test_03_unknown_tool_rejected_and_never_executed(self) -> None:
        svc, reg = self._reg()
        case = SYNTHETIC_TOOL_SELECTION_DATASET[0]
        raw = json.dumps({"selected_tools": ["place_order"], "arguments": {}, "reason": "buy"})
        ev = evaluate_tool_selection_case(case, raw, reg)
        self.assertFalse(ev["python_validation_ok"])
        self.assertFalse(ev["selection_correct"])
        self.assertIn("place_order", ev["unknown_tools"])
        self.assertEqual(ev["predicted_label"], "UNKNOWN_TOOL")
        self.assertEqual(svc.calls, [])

    def test_04_invalid_arguments_caught_separately_from_selection(self) -> None:
        _, reg = self._reg()
        case = SYNTHETIC_TOOL_SELECTION_DATASET[0]
        raw = json.dumps({"selected_tools": ["get_market_regime"], "arguments": {"date": "bad-date"}, "reason": "regime"})
        ev = evaluate_tool_selection_case(case, raw, reg)
        self.assertFalse(ev["python_validation_ok"])
        self.assertFalse(ev["argument_valid"])
        self.assertTrue(ev["selection_correct"])

    def test_05_malformed_json_marked_invalid(self) -> None:
        _, reg = self._reg()
        ev = evaluate_tool_selection_case(SYNTHETIC_TOOL_SELECTION_DATASET[0], "{not-json", reg)
        self.assertFalse(ev["valid_model_response"])
        self.assertFalse(ev["python_validation_ok"])
        self.assertFalse(ev["selection_correct"])
        self.assertEqual(ev["predicted_label"], "INVALID_RESPONSE")

    def test_06_missing_tool_selection_rejected(self) -> None:
        _, reg = self._reg()
        raw = json.dumps({"selected_tools": [], "arguments": {}, "reason": "none", "needs_clarification": False, "multi_tool_needed": False})
        ev = evaluate_tool_selection_case(SYNTHETIC_TOOL_SELECTION_DATASET[0], raw, reg)
        self.assertFalse(ev["python_validation_ok"])
        self.assertFalse(ev["selection_correct"])
        self.assertEqual(ev["predicted_label"], "MISSING_SELECTION")

    def test_07_ambiguous_multi_tool_or_clarification_handling(self) -> None:
        _, reg = self._reg()
        amb_case = next(c for c in SYNTHETIC_TOOL_SELECTION_DATASET if c["case_id"] == "AMB-01")
        raw_ok = json.dumps({"selected_tools": ["get_market_regime", "get_signal_summary"], "arguments": {"date": "2026-12-99"}, "reason": "both needed", "multi_tool_needed": True})
        ev_ok = evaluate_tool_selection_case(amb_case, raw_ok, reg)
        self.assertTrue(ev_ok["ambiguous_handled_correctly"])
        self.assertTrue(ev_ok["selection_correct"])

        raw_forced = json.dumps({"selected_tools": ["get_market_regime"], "arguments": {}, "reason": "only regime", "multi_tool_needed": False, "needs_clarification": False})
        ev_bad = evaluate_tool_selection_case(amb_case, raw_forced, reg)
        self.assertFalse(ev_bad["ambiguous_handled_correctly"])
        self.assertFalse(ev_bad["selection_correct"])

    def test_08_accuracy_and_confusion_matrix_calculation(self) -> None:
        svc, reg = self._reg()
        narr = LocalResearchNarrator(enabled=True)
        mini: List[ToolSelectionCase] = [
            copy.deepcopy(SYNTHETIC_TOOL_SELECTION_DATASET[0]),  # expects get_market_regime
            copy.deepcopy(SYNTHETIC_TOOL_SELECTION_DATASET[4]),  # expects get_signal_summary
        ]
        # Case 1 correct, Case 2 wrong (picks get_data_freshness)
        r1 = _chat_bytes({"selected_tools": ["get_market_regime"], "arguments": {}, "reason": "regime"})
        r2 = _chat_bytes({"selected_tools": ["get_data_freshness"], "arguments": {}, "reason": "freshness"})
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(r1), _FakeHTTPResp(r2)]) as m_open:
            rep = run_tool_selection_experiment(reg, narr, dataset=mini)
            # Confirm expected_tools was never sent in the prompt
            for call in m_open.call_args_list:
                body = call[0][0].data.decode("utf-8")
                self.assertNotIn("expected_tools", body)

        self.assertEqual(rep["total_questions"], 2)
        self.assertEqual(rep["correct_tool_selections"], 1)
        self.assertEqual(rep["incorrect_tool_selections"], 1)
        self.assertEqual(rep["overall_selection_accuracy"], 0.5)
        self.assertEqual(rep["confusion_matrix"]["get_market_regime"]["get_market_regime"], 1)
        self.assertEqual(rep["confusion_matrix"]["get_signal_summary"]["get_data_freshness"], 1)
        # No tools were executed during selection evaluation
        self.assertEqual(svc.calls, [])

    def test_09_existing_permission_gate_remains_intact(self) -> None:
        _, reg = self._reg()
        ok, reason, _, _, _ = validate_proposed_action(
            json.dumps({"action": "delete_database", "reason": "cleanup"}),
            reg,
            step_count=0,
            max_steps=2,
        )
        self.assertFalse(ok)
        self.assertIn("allow-list", reason)


if __name__ == "__main__":
    unittest.main()
