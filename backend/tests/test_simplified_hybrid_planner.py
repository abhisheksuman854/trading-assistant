import json
import unittest
from typing import Any, Dict, List
from unittest.mock import patch

from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.multi_tool_orchestrator import (
    aggregate_multi_tool_evidence,
    evaluate_multi_tool_synthesis,
    execute_multi_tool_plan,
    parse_and_build_plan_from_flat_output,
    render_multi_tool_response,
    run_multi_tool_orchestrator,
)
from backend.app.workflows.research_tools import ResearchToolRegistry

FROZEN_HASH = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


class _StubService:
    def __init__(self) -> None:
        self.calls: List[str] = []

    def get_research_status(self) -> Dict[str, Any]:
        self.calls.append("get_research_status")
        return {
            "latest_eod_date": "2026-12-15",
            "latest_research_date": "2026-12-15",
            "eod_status": "EOD_VALIDATED_NO_FO",
            "analysis_status": "ANALYSIS_GENERATED",
            "strategy_hash": FROZEN_HASH,
        }

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
        self.calls.append(f"get_canonical_report:{date_str}")
        return {
            "identification": {
                "session_date": date_str,
                "validation_status": "EOD_VALIDATED_NO_FO",
                "strategy_hash": FROZEN_HASH,
            },
            "market_overview": {"regime": "SIDEWAYS", "decision": "NO TRADE", "explanation": "SIDEWAYS."},
            "signal_analysis": {"raw_count": 5, "accepted": [], "rejected": [{"symbol": "LT", "rejected_reason": "REGIME_SIDEWAYS"}] * 5},
            "provenance": {
                "nse_index_csv": {"status": "AVAILABLE, subject to validation"},
                "nse_cm_bhavcopy": {"status": "AVAILABLE, subject to validation"},
                "nse_fo_bhavcopy": {"status": "UNAVAILABLE — HTTP 404"},
            },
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


def _flat(t1: Any, t2: Any, clar: Any = False, more2: Any = False) -> str:
    return json.dumps({
        "tool_1": t1,
        "tool_2": t2,
        "needs_clarification": clar,
        "requires_more_than_two_tools": more2,
    })


class TestSimplifiedHybridPlanner(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = _StubService()
        self.reg = ResearchToolRegistry(self.svc, is_synthetic=True)  # type: ignore[arg-type]

    # --- Flat model output (1-10) ---
    def test_01_valid_single_tool_and_null_second(self) -> None:
        v = parse_and_build_plan_from_flat_output("What is the regime?", _flat("get_market_regime", None), self.reg)
        self.assertTrue(v["plan_valid"])
        self.assertFalse(v["multi_tool_needed"])
        self.assertEqual([t["tool_name"] for t in v["validated_tools"]], ["get_market_regime"])

    def test_02_valid_two_tool_response(self) -> None:
        v = parse_and_build_plan_from_flat_output("Signals and regime?", _flat("get_signal_summary", "get_market_regime"), self.reg)
        self.assertTrue(v["plan_valid"])
        self.assertTrue(v["multi_tool_needed"])
        self.assertEqual([t["tool_name"] for t in v["validated_tools"]], ["get_signal_summary", "get_market_regime"])

    def test_03_missing_primary_tool_with_second_set_rejected(self) -> None:
        v = parse_and_build_plan_from_flat_output("Regime?", _flat(None, "get_market_regime"), self.reg)
        self.assertFalse(v["plan_valid"])
        self.assertIn("Missing primary tool_1", v["reason"])

    def test_04_missing_required_keys_rejected(self) -> None:
        v = parse_and_build_plan_from_flat_output("Regime?", json.dumps({"tool_1": "get_market_regime"}), self.reg)
        self.assertFalse(v["plan_valid"])
        self.assertFalse(v["valid_flat_schema"])

    def test_05_unexpected_keys_rejected(self) -> None:
        bad = json.dumps({
            "tool_1": "get_market_regime",
            "tool_2": None,
            "needs_clarification": False,
            "requires_more_than_two_tools": False,
            "date": "2020-01-01",
        })
        v = parse_and_build_plan_from_flat_output("Regime?", bad, self.reg)
        self.assertFalse(v["plan_valid"])
        self.assertIn("unexpected=", v["reason"])

    def test_06_wrong_field_types_rejected(self) -> None:
        v1 = parse_and_build_plan_from_flat_output("Regime?", _flat(123, None), self.reg)
        self.assertFalse(v1["plan_valid"])
        v2 = parse_and_build_plan_from_flat_output("Regime?", _flat("get_market_regime", None, clar="false"), self.reg)
        self.assertFalse(v2["plan_valid"])

    def test_07_invalid_json_rejected(self) -> None:
        v = parse_and_build_plan_from_flat_output("Regime?", "{not-json", self.reg)
        self.assertFalse(v["plan_valid"])
        self.assertFalse(v["valid_json"])

    def test_08_unknown_tool_rejected(self) -> None:
        v = parse_and_build_plan_from_flat_output("Buy?", _flat("place_order", None), self.reg)
        self.assertFalse(v["plan_valid"])
        self.assertIn("place_order", v["unknown_tools"])

    def test_09_duplicate_tool_rejected(self) -> None:
        v = parse_and_build_plan_from_flat_output("Signals?", _flat("get_signal_summary", "get_signal_summary"), self.reg)
        self.assertFalse(v["plan_valid"])
        self.assertIn("get_signal_summary", v["duplicate_tools"])

    def test_10_both_null_without_clarification_rejected(self) -> None:
        v = parse_and_build_plan_from_flat_output("Regime?", _flat(None, None, clar=False, more2=False), self.reg)
        self.assertFalse(v["plan_valid"])

    # --- Safety and validation (11-20) ---
    def test_11_clarification_requested_not_executed(self) -> None:
        v = parse_and_build_plan_from_flat_output("Tell me about the market.", _flat(None, None, clar=True), self.reg)
        self.assertFalse(v["plan_valid"])
        self.assertTrue(v["needs_clarification"])
        ex = execute_multi_tool_plan(v, self.reg)
        self.assertEqual(ex["overall_status"], "REJECTED")
        self.assertEqual(ex["calls_executed"], 0)
        self.assertEqual(self.svc.calls, [])

    def test_12_three_tool_requirement_rejected(self) -> None:
        v = parse_and_build_plan_from_flat_output(
            "Give me market regime, signal summary, and data freshness.",
            _flat(None, None, clar=True, more2=True),
            self.reg,
        )
        self.assertFalse(v["plan_valid"])
        self.assertTrue(v["exceeds_tool_limit"])
        self.assertTrue(v["needs_clarification"])

    def test_12b_ambiguous_all_three_triggers_clarification_without_tool_limit(self) -> None:
        v = parse_and_build_plan_from_flat_output(
            "All three?",
            _flat(None, None, clar=True, more2=True),
            self.reg,
        )
        self.assertFalse(v["plan_valid"])
        self.assertTrue(v["needs_clarification"])
        self.assertFalse(v["exceeds_tool_limit"])
        ex = execute_multi_tool_plan(v, self.reg)
        self.assertEqual(ex["overall_status"], "REJECTED")
        self.assertEqual(ex["calls_executed"], 0)
        self.assertEqual(self.svc.calls, [])

    def test_13_inconsistent_clarification_flags_rejected(self) -> None:
        v = parse_and_build_plan_from_flat_output("Regime?", _flat("get_market_regime", None, clar=True), self.reg)
        self.assertFalse(v["plan_valid"])
        self.assertIn("Inconsistent flags", v["reason"])

    def test_14_invalid_conflicting_and_relative_dates_rejected(self) -> None:
        for q in (
            "Regime on 2026-02-30?",
            "Compare 2026-12-14 and 2026-12-15.",
            "Signals yesterday?",
        ):
            v = parse_and_build_plan_from_flat_output(q, _flat("get_market_regime", None), self.reg)
            self.assertFalse(v["plan_valid"], f"Expected rejection for {q}")

    def test_15_explicit_date_from_question_and_missing_optional_date(self) -> None:
        v1 = parse_and_build_plan_from_flat_output("Signals on 15 December 2026?", _flat("get_signal_summary", None), self.reg)
        self.assertTrue(v1["plan_valid"])
        self.assertEqual(v1["validated_tools"][0]["arguments"], {"date": "2026-12-15"})

        v2 = parse_and_build_plan_from_flat_output("Check data freshness.", _flat("get_data_freshness", None), self.reg)
        self.assertTrue(v2["plan_valid"])
        self.assertEqual(v2["validated_tools"][0]["arguments"], {})

    # --- Regression (21-27) ---
    def test_16_sequential_execution_partial_failure_aggregation_and_rendering(self) -> None:
        v = parse_and_build_plan_from_flat_output(
            "Signals and regime on 2026-12-15?",
            _flat("get_signal_summary", "get_market_regime"),
            self.reg,
        )
        self.assertTrue(v["plan_valid"])
        ex_ok = execute_multi_tool_plan(v, self.reg)
        self.assertEqual(ex_ok["overall_status"], "SUCCESS")
        self.assertEqual(ex_ok["calls_executed"], 2)

        agg = aggregate_multi_tool_evidence("Signals and regime on 2026-12-15?", v, ex_ok)
        self.assertEqual(agg["tool_results"]["get_signal_summary"]["result"]["rejected_count"], 5)
        self.assertEqual(agg["tool_results"]["get_market_regime"]["result"]["regime"], "SIDEWAYS")

        ev = evaluate_multi_tool_synthesis(
            agg,
            {
                "explanation": "SIDEWAYS regime with 0 accepted and 5 rejected signals; F&O UNAVAILABLE.",
                "referenced_evidence_keys": ["get_signal_summary", "get_market_regime"],
                "observations": [],
                "interpretations": [],
                "limitations": [],
            },
        )
        self.assertEqual(ev["evaluation_status"], "PASS")
        rendered = render_multi_tool_response(agg, {"explanation": "SIDEWAYS, 0 accepted, 5 rejected."}, ev)
        self.assertIn("Orchestration Status: SUCCESS", rendered)

    def test_17_orchestrator_end_to_end_with_flat_mock(self) -> None:
        narr = LocalResearchNarrator(enabled=True)
        plan_bytes = json.dumps({"message": {"content": _flat("get_market_regime", None)}}).encode("utf-8")
        synth_bytes = json.dumps({
            "message": {
                "content": json.dumps({
                    "explanation": "On 2026-12-15, NIFTY regime is SIDEWAYS.",
                    "referenced_evidence_keys": ["get_market_regime"],
                    "observations": ["regime=SIDEWAYS"],
                    "interpretations": [],
                    "limitations": [],
                })
            }
        }).encode("utf-8")
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan_bytes), _FakeHTTPResp(synth_bytes)]):
            out = run_multi_tool_orchestrator("What is the regime on 2026-12-15?", self.reg, narr)
        self.assertEqual(out["overall_status"], "SUCCESS")
        self.assertEqual(out["evaluation"]["evaluation_status"], "PASS")


if __name__ == "__main__":
    unittest.main()
