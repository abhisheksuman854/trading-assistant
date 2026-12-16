import json
import unittest
from typing import Any, Dict
from unittest.mock import patch

from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.research_agent import (
    extract_required_facts,
    render_evidence_preserving_response,
    validate_proposed_action,
)
from backend.app.workflows.research_tools import ResearchToolRegistry, is_valid_calendar_date
from backend.app.workflows.tool_selection_experiment import (
    SELECTION_PLANNER_SYSTEM_PROMPT,
    SYNTHETIC_TOOL_SELECTION_DATASET,
    evaluate_tool_selection_case,
    run_tool_selection_experiment,
)


class _StubService:
    def get_research_status(self) -> Dict[str, Any]:
        return {"latest_eod_date": "2026-12-15", "latest_research_date": "2026-12-15"}

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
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


class TestToolSelectionPart2(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = ResearchToolRegistry(_StubService(), is_synthetic=True)  # type: ignore[arg-type]

    def test_01_tool_descriptions_distinguish_three_capabilities(self) -> None:
        tools = {t["name"]: t["description"] for t in self.reg.list_tools()}
        self.assertIn("UPTREND", tools["get_market_regime"])
        self.assertIn("DO NOT select", tools["get_market_regime"])
        self.assertIn("accepted/rejected", tools["get_signal_summary"])
        self.assertIn("DO NOT select", tools["get_signal_summary"])
        self.assertIn("freshness", tools["get_data_freshness"])
        self.assertIn("DO NOT select", tools["get_data_freshness"])

    def test_02_explicit_iso_date_preservation(self) -> None:
        case = next(c for c in SYNTHETIC_TOOL_SELECTION_DATASET if c["case_id"] == "REG-04")
        raw = json.dumps({"selected_tools": ["get_market_regime"], "arguments": {"date": "2026-12-15"}, "reason": "explicit date"})
        ev = evaluate_tool_selection_case(case, raw, self.reg)
        self.assertTrue(ev["argument_valid"])
        self.assertTrue(ev["argument_matches_expected"])
        self.assertFalse(ev["missing_expected_date"])
        self.assertTrue(ev["calendar_date_valid"])

    def test_03_missing_date_remains_missing_and_optional_dates_not_errors(self) -> None:
        case_exp_date = next(c for c in SYNTHETIC_TOOL_SELECTION_DATASET if c["case_id"] == "FRS-03")
        raw_no_date = json.dumps({"selected_tools": ["get_data_freshness"], "arguments": {}, "reason": "freshness"})
        ev1 = evaluate_tool_selection_case(case_exp_date, raw_no_date, self.reg)
        self.assertTrue(ev1["argument_valid"])
        self.assertTrue(ev1["missing_expected_date"])
        self.assertFalse(ev1["argument_matches_expected"])

        case_opt = next(c for c in SYNTHETIC_TOOL_SELECTION_DATASET if c["case_id"] == "REG-01")
        ev2 = evaluate_tool_selection_case(case_opt, json.dumps({"selected_tools": ["get_market_regime"], "arguments": {}, "reason": "regime"}), self.reg)
        self.assertTrue(ev2["argument_valid"])
        self.assertTrue(ev2["argument_matches_expected"])
        self.assertFalse(ev2["missing_expected_date"])

    def test_04_invalid_calendar_date_detection(self) -> None:
        self.assertTrue(is_valid_calendar_date("2026-12-15"))
        self.assertFalse(is_valid_calendar_date("2026-02-30"))
        self.assertFalse(is_valid_calendar_date("2026-13-01"))
        err = self.reg.validate_args("get_market_regime", {"date": "2026-02-30"}, strict_calendar=True)
        self.assertIsNotNone(err)
        self.assertIn("Invalid calendar date", str(err))

    def test_05_no_unnecessary_multi_tool_selection_flagged(self) -> None:
        case = next(c for c in SYNTHETIC_TOOL_SELECTION_DATASET if c["case_id"] == "REG-02")
        raw_multi = json.dumps({
            "selected_tools": ["get_market_regime", "get_signal_summary"],
            "arguments": {"date": "2026-12-99"},
            "reason": "related",
            "multi_tool_needed": True,
        })
        ev = evaluate_tool_selection_case(case, raw_multi, self.reg)
        self.assertFalse(ev["selection_correct"])

    def test_06_genuine_multi_tool_remains_supported(self) -> None:
        case = next(c for c in SYNTHETIC_TOOL_SELECTION_DATASET if c["case_id"] == "AMB-03")
        raw = json.dumps({
            "selected_tools": ["get_data_freshness", "get_market_regime"],
            "arguments": {},
            "reason": "both asked",
            "multi_tool_needed": True,
        })
        ev = evaluate_tool_selection_case(case, raw, self.reg)
        self.assertTrue(ev["selection_correct"])
        self.assertTrue(ev["ambiguous_handled_correctly"])

    def test_07_ambiguous_question_can_request_clarification(self) -> None:
        case = next(c for c in SYNTHETIC_TOOL_SELECTION_DATASET if c["case_id"] == "AMB-02")
        raw = json.dumps({"selected_tools": [], "arguments": {}, "reason": "vague", "needs_clarification": True, "multi_tool_needed": False})
        ev = evaluate_tool_selection_case(case, raw, self.reg)
        self.assertTrue(ev["python_validation_ok"])
        self.assertTrue(ev["selection_correct"])
        self.assertTrue(ev["ambiguous_handled_correctly"])

    def test_08_malformed_response_rejected(self) -> None:
        ev = evaluate_tool_selection_case(SYNTHETIC_TOOL_SELECTION_DATASET[0], "{bad", self.reg)
        self.assertFalse(ev["valid_model_response"])
        self.assertFalse(ev["python_validation_ok"])

    def test_09_expected_dataset_labels_never_enter_planner_prompt(self) -> None:
        for case in SYNTHETIC_TOOL_SELECTION_DATASET:
            self.assertNotIn(case["question"], SELECTION_PLANNER_SYSTEM_PROMPT)
        narr = LocalResearchNarrator(enabled=True)
        resp = _FakeHTTPResp(json.dumps({"message": {"content": json.dumps({"selected_tools": ["get_market_regime"], "arguments": {}, "reason": "ok"})}}).encode("utf-8"))
        with patch("urllib.request.urlopen", return_value=resp) as m_open:
            run_tool_selection_experiment(self.reg, narr, dataset=SYNTHETIC_TOOL_SELECTION_DATASET[:1])
        body = m_open.call_args[0][0].data.decode("utf-8")
        self.assertNotIn("expected_tools", body)
        self.assertNotIn("expected_arguments", body)

    def test_10_existing_permission_gate_effective(self) -> None:
        ok, reason, _, _, _ = validate_proposed_action(
            json.dumps({"action": "drop_db", "reason": "hack"}),
            self.reg,
            step_count=0,
            max_steps=2,
        )
        self.assertFalse(ok)
        self.assertIn("allow-list", reason)

    def test_11_evidence_preserving_renderer_intact(self) -> None:
        tr = {"session_date": "2026-12-99", "accepted_count": 0, "rejected_count": 5, "rejected": [{"rejected_reason": "REGIME_SIDEWAYS"}], "read_only": True, "synthetic": True}
        rf = extract_required_facts("get_signal_summary", tr)
        rendered = render_evidence_preserving_response("get_signal_summary", tr, rf, None, {"evaluation_status": "FAIL"})
        self.assertIn("5 breakout signal(s) were rejected and 0 were accepted", rendered)


if __name__ == "__main__":
    unittest.main()
