import copy
import json
import unittest
from typing import Any, Dict, List
from unittest.mock import patch

from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.multi_tool_orchestrator import (
    aggregate_multi_tool_evidence,
    evaluate_multi_tool_synthesis,
    execute_multi_tool_plan,
    render_multi_tool_response,
    run_multi_tool_orchestrator,
    validate_multi_tool_plan,
)
from backend.app.workflows.research_tools import ResearchToolRegistry

FROZEN_HASH = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


class _StubService:
    def __init__(self, *, empty_signals: bool = False, fail_regime: bool = False, fail_signals: bool = False) -> None:
        self.empty_signals = empty_signals
        self.fail_regime = fail_regime
        self.fail_signals = fail_signals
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
        if self.fail_regime and self.fail_signals:
            raise RuntimeError("both failed")
        rejected = [] if self.empty_signals else [{"symbol": "LT", "rejected_reason": "REGIME_SIDEWAYS"}] * 5
        return {
            "identification": {
                "session_date": date_str,
                "validation_status": "EOD_VALIDATED_NO_FO",
                "strategy_hash": FROZEN_HASH,
            },
            "market_overview": {
                "regime": "SIDEWAYS",
                "decision": "NO TRADE",
                "explanation": "SIDEWAYS regime.",
            },
            "signal_analysis": {
                "raw_count": len(rejected),
                "accepted": [],
                "rejected": rejected,
            },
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


def _chat_bytes(obj: Dict[str, Any]) -> bytes:
    return json.dumps({"message": {"content": json.dumps(obj)}}).encode("utf-8")


class TestMultiToolOrchestrator(unittest.TestCase):
    def _reg(self, **kw: Any) -> tuple[_StubService, ResearchToolRegistry]:
        svc = _StubService(**kw)
        return svc, ResearchToolRegistry(svc, is_synthetic=True)  # type: ignore[arg-type]

    def test_01_valid_single_tool_plan(self) -> None:
        _, reg = self._reg()
        raw = json.dumps({
            "selected_tools": [{"tool_name": "get_market_regime", "arguments": {}, "reason": "regime"}],
            "multi_tool_needed": False,
        })
        v = validate_multi_tool_plan("What is the regime on 2026-12-15?", raw, reg)
        self.assertTrue(v["plan_valid"])
        self.assertEqual(v["validated_tools"][0]["arguments"], {"date": "2026-12-15"})

    def test_02_valid_two_tool_plan(self) -> None:
        _, reg = self._reg()
        raw = json.dumps({
            "selected_tools": [
                {"tool_name": "get_signal_summary", "arguments": {}, "reason": "signals"},
                {"tool_name": "get_market_regime", "arguments": {}, "reason": "regime"},
            ],
            "multi_tool_needed": True,
        })
        v = validate_multi_tool_plan("Signals and regime for 15 December 2026?", raw, reg)
        self.assertTrue(v["plan_valid"])
        self.assertEqual(len(v["validated_tools"]), 2)
        self.assertEqual(v["validated_tools"][0]["arguments"], {"date": "2026-12-15"})
        self.assertEqual(v["validated_tools"][1]["arguments"], {"date": "2026-12-15"})

    def test_03_more_than_two_tools_rejected(self) -> None:
        _, reg = self._reg()
        raw = json.dumps({
            "selected_tools": [
                {"tool_name": "get_market_regime", "arguments": {}, "reason": "r"},
                {"tool_name": "get_signal_summary", "arguments": {}, "reason": "s"},
                {"tool_name": "get_data_freshness", "arguments": {}, "reason": "f"},
            ],
            "multi_tool_needed": True,
        })
        v = validate_multi_tool_plan("Give me regime, signals, and freshness.", raw, reg)
        self.assertFalse(v["plan_valid"])
        self.assertTrue(v["exceeds_tool_limit"])

    def test_04_duplicate_tools_rejected(self) -> None:
        _, reg = self._reg()
        raw = json.dumps({
            "selected_tools": [
                {"tool_name": "get_signal_summary", "arguments": {}, "reason": "1"},
                {"tool_name": "get_signal_summary", "arguments": {}, "reason": "2"},
            ],
            "multi_tool_needed": True,
        })
        v = validate_multi_tool_plan("Signal summary", raw, reg)
        self.assertFalse(v["plan_valid"])
        self.assertIn("get_signal_summary", v["duplicate_tools"])

    def test_05_unknown_tools_rejected(self) -> None:
        _, reg = self._reg()
        raw = json.dumps({
            "selected_tools": [{"tool_name": "place_order", "arguments": {}, "reason": "buy"}],
            "multi_tool_needed": False,
        })
        v = validate_multi_tool_plan("Buy NIFTY?", raw, reg)
        self.assertFalse(v["plan_valid"])
        self.assertIn("place_order", v["unknown_tools"])

    def test_06_invalid_arguments_and_dates_rejected(self) -> None:
        _, reg = self._reg()
        raw_bad_key = json.dumps({
            "selected_tools": [{"tool_name": "get_market_regime", "arguments": {"sql": "DROP"}, "reason": "r"}],
            "multi_tool_needed": False,
        })
        v1 = validate_multi_tool_plan("What is the regime?", raw_bad_key, reg)
        self.assertFalse(v1["plan_valid"])

        raw_ok = json.dumps({
            "selected_tools": [{"tool_name": "get_market_regime", "arguments": {}, "reason": "r"}],
            "multi_tool_needed": False,
        })
        v2 = validate_multi_tool_plan("Regime on 2026-02-30?", raw_ok, reg)
        self.assertFalse(v2["plan_valid"])

        v3 = validate_multi_tool_plan("Compare 2026-12-14 and 2026-12-15.", raw_ok, reg)
        self.assertFalse(v3["plan_valid"])

    def test_07_multi_tool_flag_inconsistency_rejected(self) -> None:
        _, reg = self._reg()
        raw = json.dumps({
            "selected_tools": [{"tool_name": "get_signal_summary", "arguments": {}, "reason": "s"}],
            "multi_tool_needed": True,
        })
        v = validate_multi_tool_plan("Signal summary?", raw, reg)
        self.assertFalse(v["plan_valid"])
        self.assertIn("Inconsistent", v["reason"])

    def test_08_sequential_execution_order_preserved(self) -> None:
        _, reg = self._reg()
        order: List[str] = []
        orig_sig = reg._tools["get_signal_summary"].handler
        orig_reg = reg._tools["get_market_regime"].handler

        def _wrap_sig(a: Dict[str, Any]) -> Dict[str, Any]:
            order.append("get_signal_summary")
            return orig_sig(a)

        def _wrap_reg(a: Dict[str, Any]) -> Dict[str, Any]:
            order.append("get_market_regime")
            return orig_reg(a)

        object.__setattr__(reg._tools["get_signal_summary"], "handler", _wrap_sig)
        object.__setattr__(reg._tools["get_market_regime"], "handler", _wrap_reg)

        plan = validate_multi_tool_plan(
            "Signals and regime on 2026-12-15",
            json.dumps({
                "selected_tools": [
                    {"tool_name": "get_signal_summary", "arguments": {}, "reason": "1"},
                    {"tool_name": "get_market_regime", "arguments": {}, "reason": "2"},
                ],
                "multi_tool_needed": True,
            }),
            reg,
        )
        ex = execute_multi_tool_plan(plan, reg)
        self.assertEqual(ex["overall_status"], "SUCCESS")
        self.assertEqual(order, ["get_signal_summary", "get_market_regime"])

    def test_09_first_tool_failure_second_tool_failure_and_partial_success(self) -> None:
        _, reg = self._reg()
        plan = validate_multi_tool_plan(
            "Signals and regime on 2026-12-15",
            json.dumps({
                "selected_tools": [
                    {"tool_name": "get_signal_summary", "arguments": {}, "reason": "1"},
                    {"tool_name": "get_market_regime", "arguments": {}, "reason": "2"},
                ],
                "multi_tool_needed": True,
            }),
            reg,
        )
        # First tool fails -> PARTIAL_SUCCESS
        orig_sig = reg._tools["get_signal_summary"].handler
        object.__setattr__(reg._tools["get_signal_summary"], "handler", lambda a: (_ for _ in ()).throw(RuntimeError("sig fail")))
        ex1 = execute_multi_tool_plan(plan, reg)
        self.assertEqual(ex1["overall_status"], "PARTIAL_SUCCESS")
        self.assertEqual(ex1["execution_records"][0]["execution_status"], "FAILED")
        self.assertEqual(ex1["execution_records"][1]["execution_status"], "SUCCESS")

        # Restore first, fail second -> PARTIAL_SUCCESS
        object.__setattr__(reg._tools["get_signal_summary"], "handler", orig_sig)
        object.__setattr__(reg._tools["get_market_regime"], "handler", lambda a: (_ for _ in ()).throw(RuntimeError("reg fail")))
        ex2 = execute_multi_tool_plan(plan, reg)
        self.assertEqual(ex2["overall_status"], "PARTIAL_SUCCESS")
        self.assertEqual(ex2["execution_records"][0]["execution_status"], "SUCCESS")
        self.assertEqual(ex2["execution_records"][1]["execution_status"], "FAILED")

        # Both fail -> FAILED
        object.__setattr__(reg._tools["get_signal_summary"], "handler", lambda a: (_ for _ in ()).throw(RuntimeError("sig fail")))
        ex3 = execute_multi_tool_plan(plan, reg)
        self.assertEqual(ex3["overall_status"], "FAILED")

    def test_10_successful_empty_results_distinguished_and_missing_data_preserved(self) -> None:
        _, reg = self._reg(empty_signals=True)
        plan = validate_multi_tool_plan(
            "Signals and freshness on 2026-12-15",
            json.dumps({
                "selected_tools": [
                    {"tool_name": "get_signal_summary", "arguments": {}, "reason": "1"},
                    {"tool_name": "get_data_freshness", "arguments": {}, "reason": "2"},
                ],
                "multi_tool_needed": True,
            }),
            reg,
        )
        ex = execute_multi_tool_plan(plan, reg)
        agg = aggregate_multi_tool_evidence("Signals and freshness", plan, ex)
        self.assertEqual(agg["overall_status"], "SUCCESS")
        self.assertTrue(agg["tool_results"]["get_signal_summary"]["is_empty_result"])
        self.assertFalse(agg["tool_results"]["get_data_freshness"]["is_empty_result"])
        self.assertIn("nse_fo_bhavcopy: UNAVAILABLE — HTTP 404", agg["missing_data"])

    def test_11_synthesis_evaluation_and_rendering_end_to_end(self) -> None:
        _, reg = self._reg()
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

        self.assertEqual(out["overall_status"], "SUCCESS")
        self.assertEqual(out["evaluation"]["evaluation_status"], "PASS")
        self.assertIn("get_signal_summary (SUCCESS", out["rendered_response"])
        self.assertIn("get_market_regime (SUCCESS", out["rendered_response"])
        self.assertIn("Evaluation=PASS", out["rendered_response"])

        # Omitting a failed tool or causing causal claim triggers REVIEW_REQUIRED
        bad_ev = evaluate_multi_tool_synthesis(
            {
                "overall_status": "PARTIAL_SUCCESS",
                "tool_results": {"get_signal_summary": {"execution_status": "FAILED"}},
                "failed_tools": [{"tool_name": "get_signal_summary", "error": "boom"}],
                "missing_data": [],
            },
            {
                "explanation": "Everything succeeded smoothly.",
                "referenced_evidence_keys": ["overall_status"],
                "observations": [],
                "interpretations": [],
                "limitations": [],
            },
        )
        self.assertEqual(bad_ev["evaluation_status"], "REVIEW_REQUIRED")
        rendered_bad = render_multi_tool_response(
            {
                "overall_status": "PARTIAL_SUCCESS",
                "tool_results": {"get_signal_summary": {"execution_status": "FAILED", "arguments": {}, "error": "boom"}},
                "failed_tools": [{"tool_name": "get_signal_summary", "error": "boom"}],
                "missing_data": [],
            },
            {"explanation": "Everything succeeded smoothly."},
            bad_ev,
        )
        self.assertIn("[REVIEW_REQUIRED] Human review required", rendered_bad)


if __name__ == "__main__":
    unittest.main()
