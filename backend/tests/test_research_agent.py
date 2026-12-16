import copy
import json
import unittest
from typing import Any, Dict, List
from unittest.mock import patch

from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.research_agent import (
    run_research_agent,
    validate_proposed_action,
)
from backend.app.workflows.research_tools import ResearchToolRegistry

FROZEN_HASH = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


class _FakeHTTPResp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class _SpyService:
    def __init__(self, status: Dict[str, Any], report: Dict[str, Any] | None = None, report_exc: Exception | None = None) -> None:
        self._status = status
        self._report = report
        self._report_exc = report_exc
        self.calls: List[str] = []

    def get_research_status(self) -> Dict[str, Any]:
        self.calls.append("get_research_status")
        return copy.deepcopy(self._status)

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
        self.calls.append(f"get_canonical_report:{date_str}")
        if self._report_exc is not None:
            raise self._report_exc
        if self._report is None:
            raise FileNotFoundError(f"Paper report for {date_str} is not generated.")
        return copy.deepcopy(self._report)


def _sample_report() -> Dict[str, Any]:
    return {
        "identification": {
            "report_id": "TRADELENS-DAILY-2026-12-99-SYNTHETIC",
            "session_date": "2026-12-15",
            "validation_status": "EOD_VALIDATED_NO_FO",
            "strategy_hash": FROZEN_HASH,
        },
        "market_overview": {
            "regime": "SIDEWAYS",
            "decision": "NO TRADE",
            "explanation": "Nifty 50 causal k=2 regime is SIDEWAYS; strategy requires UPTREND, so all 5 raw breakout(s) were rejected.",
        },
        "signal_analysis": {
            "raw_count": 5,
            "accepted": [],
            "rejected": [
                {"symbol": "LT", "rejected_reason": "REGIME_SIDEWAYS"},
                {"symbol": "LAURUSLABS", "rejected_reason": "REGIME_SIDEWAYS"},
                {"symbol": "EICHERMOT", "rejected_reason": "REGIME_SIDEWAYS"},
                {"symbol": "APOLLOHOSP", "rejected_reason": "REGIME_SIDEWAYS"},
                {"symbol": "SUNPHARMA", "rejected_reason": "REGIME_SIDEWAYS"},
            ],
        },
        "provenance": {
            "nse_index_csv": {"status": "AVAILABLE, subject to validation"},
            "nse_cm_bhavcopy": {"status": "AVAILABLE, subject to validation"},
            "nse_fo_bhavcopy": {"status": "UNAVAILABLE — HTTP 404"},
        },
    }


def _ollama_chat_bytes(obj: Dict[str, Any]) -> bytes:
    return json.dumps({"message": {"content": json.dumps(obj)}}).encode("utf-8")


class TestResearchAgent(unittest.TestCase):
    def _registry(self, report: Dict[str, Any] | None = None, report_exc: Exception | None = None) -> tuple[_SpyService, ResearchToolRegistry]:
        svc = _SpyService(
            status={
                "latest_eod_date": "2026-12-15",
                "latest_research_date": "2026-12-15" if report is not None or report_exc is not None else None,
                "eod_status": "EOD_VALIDATED",
                "analysis_status": "ANALYSIS_GENERATED",
                "strategy_hash": FROZEN_HASH,
            },
            report=report,
            report_exc=report_exc,
        )
        return svc, ResearchToolRegistry(svc, is_synthetic=True)  # type: ignore[arg-type]

    def test_01_valid_tool_selection_and_execution_success(self) -> None:
        svc, reg = self._registry(_sample_report())
        narr = LocalResearchNarrator(enabled=True)
        plan_resp = _ollama_chat_bytes({"action": "get_signal_summary", "reason": "User asked why signals were rejected."})
        synth_resp = _ollama_chat_bytes({
            "verified_facts": ["0 accepted signals and 5 rejected signals for 2026-12-15 due to REGIME_SIDEWAYS."],
            "interpretations": ["All 5 breakout candidates were rejected because NIFTY regime was SIDEWAYS."],
            "missing_information": ["NSE F&O BhavCopy is UNAVAILABLE (HTTP 404)."],
            "unsupported_conclusions": ["No probability of future breakout success can be inferred."],
            "overall_answer": "0 signals were accepted and 5 were rejected due to REGIME_SIDEWAYS.",
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan_resp), _FakeHTTPResp(synth_resp)]) as m_open:
            state = run_research_agent("Why were signals rejected?", reg, narr, max_steps=2)

        self.assertEqual(state["validation_decision"], "APPROVED")
        self.assertEqual(state["tool_name"], "get_signal_summary")
        self.assertEqual(state["execution_status"], "SUCCESS")
        self.assertEqual(state["tool_result"]["rejected_count"], 5)
        self.assertEqual(state["agent_status"], "COMPLETED")
        self.assertEqual(state["evaluation"]["evaluation_status"], "PASS")
        # Evidence returned to model on second call
        second_call_body = json.loads(m_open.call_args_list[1][0][0].data.decode("utf-8"))
        self.assertIn("tool_result", second_call_body["messages"][1]["content"])
        self.assertEqual(svc.calls, ["get_research_status", "get_canonical_report:2026-12-15"])

    def test_02_unknown_tool_rejected(self) -> None:
        _, reg = self._registry(_sample_report())
        ok, reason, _, _, _ = validate_proposed_action(
            json.dumps({"action": "place_broker_order", "reason": "Buy NIFTY"}),
            reg,
            step_count=0,
            max_steps=2,
        )
        self.assertFalse(ok)
        self.assertIn("allow-list", reason)

    def test_03_malformed_json_rejected(self) -> None:
        _, reg = self._registry(_sample_report())
        ok, reason, _, _, _ = validate_proposed_action("{bad json", reg, step_count=0, max_steps=2)
        self.assertFalse(ok)
        self.assertIn("Malformed JSON", reason)

    def test_04_invalid_arguments_rejected(self) -> None:
        _, reg = self._registry(_sample_report())
        ok1, r1, _, _, _ = validate_proposed_action(
            json.dumps({"action": "get_market_regime", "arguments": {"date": "not-a-date"}, "reason": "Check regime"}),
            reg,
            step_count=0,
            max_steps=2,
        )
        self.assertFalse(ok1)
        self.assertIn("Invalid 'date'", r1)

        ok2, r2, _, _, _ = validate_proposed_action(
            json.dumps({"action": "get_market_regime", "arguments": {"sql": "DROP TABLE"}, "reason": "Check"}),
            reg,
            step_count=0,
            max_steps=2,
        )
        self.assertFalse(ok2)

    def test_05_tool_execution_failure_handled_safely(self) -> None:
        _, reg = self._registry(report_exc=RuntimeError("corrupt archive"))
        narr = LocalResearchNarrator(enabled=True)
        plan_resp = _ollama_chat_bytes({"action": "get_market_regime", "reason": "Check regime"})
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResp(plan_resp)):
            state = run_research_agent("What is the market regime?", reg, narr)
        self.assertEqual(state["validation_decision"], "APPROVED")
        self.assertEqual(state["execution_status"], "FAILED")
        self.assertEqual(state["agent_status"], "TOOL_FAILED")
        self.assertIn("corrupt archive", str(state["error"]))

    def test_06_max_step_limit_enforced(self) -> None:
        _, reg = self._registry(_sample_report())
        ok, reason, _, _, _ = validate_proposed_action(
            json.dumps({"action": "get_market_regime", "reason": "Check"}),
            reg,
            step_count=2,
            max_steps=2,
        )
        self.assertFalse(ok)
        self.assertIn("Maximum step limit", reason)

    def test_07_repeated_invalid_actions_stop_safely(self) -> None:
        _, reg = self._registry(_sample_report())
        narr = LocalResearchNarrator(enabled=True)
        bad_plan = _ollama_chat_bytes({"action": "execute_trade", "reason": "Invalid"})
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(bad_plan), _FakeHTTPResp(bad_plan)]) as m_open:
            state = run_research_agent("Buy now?", reg, narr, max_steps=2)
        self.assertEqual(m_open.call_count, 2)
        self.assertEqual(state["step_count"], 2)
        self.assertEqual(state["validation_decision"], "REJECTED")
        self.assertEqual(state["agent_status"], "STOPPED_INVALID_ACTION")
        self.assertEqual(state["execution_status"], "NOT_RUN")

    def test_08_missing_research_data_handled_safely(self) -> None:
        _, reg = self._registry(report=None)
        narr = LocalResearchNarrator(enabled=True)
        plan_resp = _ollama_chat_bytes({"action": "get_market_regime", "reason": "Check regime"})
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResp(plan_resp)):
            state = run_research_agent("What is the regime?", reg, narr)
        self.assertEqual(state["execution_status"], "FAILED")
        self.assertIn("No eligible research session date", str(state["error"]))

    def test_09_no_arbitrary_code_execution_allowed(self) -> None:
        _, reg = self._registry(_sample_report())
        ok, reason, _, _, _ = validate_proposed_action(
            json.dumps({"action": "get_market_regime", "reason": "import os; os.system('rm -rf /')"}),
            reg,
            step_count=0,
            max_steps=2,
        )
        self.assertFalse(ok)
        self.assertIn("Disallowed code", reason)

    def test_10_deterministic_research_data_unchanged_and_failure_visible(self) -> None:
        orig_report = _sample_report()
        snapshot = copy.deepcopy(orig_report)
        svc, reg = self._registry(orig_report)
        narr = LocalResearchNarrator(enabled=True)
        plan_resp = _ollama_chat_bytes({"action": "get_market_regime", "reason": "Check regime"})
        # Final answer omits SIDEWAYS regime -> must stay REVIEW_REQUIRED, not PASS
        bad_synth = _ollama_chat_bytes({
            "verified_facts": ["Market decision is NO TRADE."],
            "interpretations": ["No trades were taken."],
            "missing_information": [],
            "unsupported_conclusions": [],
            "overall_answer": "No trades were taken today.",
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan_resp), _FakeHTTPResp(bad_synth)]):
            state = run_research_agent("What is the market regime?", reg, narr)
        self.assertEqual(orig_report, snapshot)
        self.assertEqual(state["evaluation"]["evaluation_status"], "REVIEW_REQUIRED")
        self.assertEqual(state["agent_status"], "COMPLETED_WITH_REVIEW_REQUIRED")


if __name__ == "__main__":
    unittest.main()
