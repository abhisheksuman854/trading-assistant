import copy
import json
import unittest
from typing import Any, Dict
from unittest.mock import patch

from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.research_agent import (
    evaluate_agent_answer,
    extract_required_facts,
    render_evidence_preserving_response,
    run_research_agent,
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


class _StubService:
    def __init__(self, status: Dict[str, Any], report: Dict[str, Any] | None = None, report_exc: Exception | None = None) -> None:
        self._status = status
        self._report = report
        self._report_exc = report_exc

    def get_research_status(self) -> Dict[str, Any]:
        return copy.deepcopy(self._status)

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
        if self._report_exc is not None:
            raise self._report_exc
        if self._report is None:
            raise FileNotFoundError(f"Missing report for {date_str}")
        return copy.deepcopy(self._report)


def _sample_report() -> Dict[str, Any]:
    return {
        "identification": {
            "session_date": "2026-12-99",
            "validation_status": "EOD_VALIDATED_NO_FO",
            "strategy_hash": FROZEN_HASH,
        },
        "market_overview": {
            "regime": "SIDEWAYS",
            "decision": "NO TRADE",
            "explanation": "Nifty 50 causal k=2 regime is SIDEWAYS.",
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


def _sample_tool_result() -> Dict[str, Any]:
    return {
        "session_date": "2026-12-99",
        "raw_count": 5,
        "accepted_count": 0,
        "rejected_count": 5,
        "accepted": [],
        "rejected": [
            {"symbol": "LT", "rejected_reason": "REGIME_SIDEWAYS"},
            {"symbol": "LAURUSLABS", "rejected_reason": "REGIME_SIDEWAYS"},
            {"symbol": "EICHERMOT", "rejected_reason": "REGIME_SIDEWAYS"},
            {"symbol": "APOLLOHOSP", "rejected_reason": "REGIME_SIDEWAYS"},
            {"symbol": "SUNPHARMA", "rejected_reason": "REGIME_SIDEWAYS"},
        ],
        "validation_status": "EOD_VALIDATED_NO_FO",
        "read_only": True,
        "synthetic": True,
    }


def _ollama_json(obj: Dict[str, Any]) -> bytes:
    return json.dumps({"message": {"content": json.dumps(obj)}}).encode("utf-8")


class TestEvidencePreservingAgent(unittest.TestCase):
    def _reg(self, report: Dict[str, Any] | None = None, report_exc: Exception | None = None) -> ResearchToolRegistry:
        svc = _StubService(
            status={
                "latest_eod_date": "2026-12-99",
                "latest_research_date": "2026-12-99" if report is not None or report_exc is not None else None,
                "eod_status": "EOD_VALIDATED_NO_FO",
                "analysis_status": "ANALYSIS_GENERATED",
                "strategy_hash": FROZEN_HASH,
            },
            report=report,
            report_exc=report_exc,
        )
        return ResearchToolRegistry(svc, is_synthetic=True)  # type: ignore[arg-type]

    def test_01_all_required_facts_preserved_passes(self) -> None:
        tr = _sample_tool_result()
        rf = extract_required_facts("get_signal_summary", tr)
        ans = {
            "explanation": "0 breakout signals were accepted and 5 were rejected due to REGIME_SIDEWAYS.",
            "referenced_fact_keys": ["accepted_count", "rejected_count", "rejection_reasons"],
            "limitations": ["Synthetic research fixture; read-only."],
        }
        ev = evaluate_agent_answer(tr, ans, tool_name="get_signal_summary", required_facts=rf)
        self.assertEqual(ev["evaluation_status"], "PASS")
        self.assertFalse(ev["review_required"])

    def test_02_model_omits_rejected_count_requires_review(self) -> None:
        tr = _sample_tool_result()
        rf = extract_required_facts("get_signal_summary", tr)
        ans = {
            "explanation": "0 signals were accepted because of REGIME_SIDEWAYS.",
            "referenced_fact_keys": ["accepted_count", "rejection_reasons"],
            "limitations": [],
        }
        ev = evaluate_agent_answer(tr, ans, tool_name="get_signal_summary", required_facts=rf)
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertIn("rejected_count", ev["missing_fact_references"])

    def test_03_model_changes_rejected_count_in_fact_values_fails(self) -> None:
        tr = _sample_tool_result()
        rf = extract_required_facts("get_signal_summary", tr)
        ans = {
            "explanation": "0 accepted and 4 rejected signals due to REGIME_SIDEWAYS.",
            "referenced_fact_keys": ["accepted_count", "rejected_count", "rejection_reasons"],
            "fact_values": {"rejected_count": 4},
            "limitations": [],
        }
        ev = evaluate_agent_answer(tr, ans, tool_name="get_signal_summary", required_facts=rf)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(ev["contradictions"])

    def test_04_model_contradicts_rejected_count_in_explanation_fails(self) -> None:
        tr = _sample_tool_result()
        rf = extract_required_facts("get_signal_summary", tr)
        ans = {
            "explanation": "0 accepted signals and 4 rejected signals due to REGIME_SIDEWAYS.",
            "referenced_fact_keys": ["accepted_count", "rejected_count", "rejection_reasons"],
            "limitations": [],
        }
        ev = evaluate_agent_answer(tr, ans, tool_name="get_signal_summary", required_facts=rf)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("rejected_count mismatch" in c for c in ev["contradictions"]))

    def test_05_model_invents_rejection_reason_fails(self) -> None:
        tr = _sample_tool_result()
        rf = extract_required_facts("get_signal_summary", tr)
        ans = {
            "explanation": "0 accepted and 5 rejected signals due to REGIME_SIDEWAYS and REGIME_BEARISH_CRASH.",
            "referenced_fact_keys": ["accepted_count", "rejected_count", "rejection_reasons"],
            "limitations": [],
        }
        ev = evaluate_agent_answer(tr, ans, tool_name="get_signal_summary", required_facts=rf)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertTrue(any("REGIME_BEARISH_CRASH" in c for c in ev["contradictions"]))

    def test_06_model_references_unknown_fact_key_fails(self) -> None:
        tr = _sample_tool_result()
        rf = extract_required_facts("get_signal_summary", tr)
        ans = {
            "explanation": "0 accepted and 5 rejected signals due to REGIME_SIDEWAYS.",
            "referenced_fact_keys": ["accepted_count", "rejected_count", "rejection_reasons", "invented_win_rate"],
            "limitations": [],
        }
        ev = evaluate_agent_answer(tr, ans, tool_name="get_signal_summary", required_facts=rf)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertIn("invented_win_rate", ev["unknown_fact_keys"])

    def test_07_tool_result_with_missing_fields_explicit_unavailable(self) -> None:
        partial_tr = {"session_date": "2026-12-99", "accepted_count": 0, "read_only": True}
        rf = extract_required_facts("get_signal_summary", partial_tr)
        self.assertEqual(rf["accepted_count"], 0)
        self.assertEqual(rf["rejected_count"], "UNAVAILABLE")
        self.assertEqual(rf["rejection_reasons"], "UNAVAILABLE")
        self.assertEqual(rf["synthetic"], "UNAVAILABLE")

    def test_08_tool_execution_failure_preserves_statuses(self) -> None:
        reg = self._reg(report_exc=RuntimeError("archive unreadable"))
        narr = LocalResearchNarrator(enabled=True)
        plan = _ollama_json({"action": "get_signal_summary", "reason": "Check signals"})
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResp(plan)):
            st = run_research_agent("Why were signals rejected?", reg, narr)
        self.assertEqual(st["execution_status"], "FAILED")
        self.assertEqual(st["generation_status"], "NOT_RUN")
        self.assertEqual(st["agent_status"], "TOOL_FAILED")

    def test_09_ollama_timeout_preserves_authoritative_facts(self) -> None:
        reg = self._reg(_sample_report())
        narr = LocalResearchNarrator(enabled=True)
        plan = _ollama_json({"action": "get_signal_summary", "reason": "Check signals"})
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan), TimeoutError("timed out")]):
            st = run_research_agent("Why were signals rejected?", reg, narr)
        self.assertEqual(st["execution_status"], "SUCCESS")
        self.assertEqual(st["generation_status"], "TIMEOUT")
        self.assertEqual(st["agent_status"], "SYNTHESIS_TIMEOUT")
        self.assertIn("5 breakout signal(s) were rejected and 0 were accepted", str(st["rendered_response"]))
        self.assertIn("FAIL", str(st["rendered_response"]))

    def test_10_invalid_json_returned_by_model_stays_review_required(self) -> None:
        reg = self._reg(_sample_report())
        narr = LocalResearchNarrator(enabled=True)
        plan = _ollama_json({"action": "get_signal_summary", "reason": "Check signals"})
        bad_synth = json.dumps({"message": {"content": "{not-json"}}).encode("utf-8")
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan), _FakeHTTPResp(bad_synth)]):
            st = run_research_agent("Why were signals rejected?", reg, narr)
        self.assertEqual(st["generation_status"], "INVALID_RESPONSE")
        self.assertEqual(st["evaluation"]["evaluation_status"], "FAIL")
        self.assertEqual(st["agent_status"], "COMPLETED_WITH_REVIEW_REQUIRED")
        self.assertIn("5 breakout signal(s) were rejected", str(st["rendered_response"]))

    def test_11_deterministic_renderer_preserves_original_tool_values_even_on_bad_model(self) -> None:
        tr = _sample_tool_result()
        rf = extract_required_facts("get_signal_summary", tr)
        bad_model = {
            "explanation": "10 signals were accepted and 1 was rejected.",
            "referenced_fact_keys": ["accepted_count", "rejected_count", "rejection_reasons"],
            "limitations": [],
        }
        ev = evaluate_agent_answer(tr, bad_model, tool_name="get_signal_summary", required_facts=rf)
        rendered = render_evidence_preserving_response("get_signal_summary", tr, rf, bad_model, ev)
        self.assertEqual(ev["evaluation_status"], "FAIL")
        self.assertIn("[FAIL] Human review required", rendered)
        self.assertIn("5 breakout signal(s) were rejected and 0 were accepted", rendered)
        self.assertIn("REGIME_SIDEWAYS", rendered)

    def test_12_original_lesson5_omission_regression_caught(self) -> None:
        tr = _sample_tool_result()
        rf = extract_required_facts("get_signal_summary", tr)
        lesson5_omission = {
            "verified_facts": ["Rejected signals on 2026-12-99 were due to the regime being sideways for all symbols"],
            "interpretations": ["Breakout signals were rejected because of REGIME_SIDEWAYS."],
            "missing_information": [],
            "unsupported_conclusions": [],
            "overall_answer": "Signals were rejected on 2026-12-99 because of REGIME_SIDEWAYS.",
        }
        ev = evaluate_agent_answer(tr, lesson5_omission, tool_name="get_signal_summary", required_facts=rf)
        self.assertEqual(ev["evaluation_status"], "REVIEW_REQUIRED")
        self.assertTrue(ev["review_required"])
        self.assertTrue(any("rejected_count=5" in e for e in ev["errors"]))

    def test_13_max_step_and_permission_gate_intact(self) -> None:
        reg = self._reg(_sample_report())
        narr = LocalResearchNarrator(enabled=True)
        bad_plan = _ollama_json({"action": "execute_trade", "reason": "Unauthorized"})
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(bad_plan), _FakeHTTPResp(bad_plan)]) as m_open:
            st = run_research_agent("Execute trade?", reg, narr, max_steps=2)
        self.assertEqual(m_open.call_count, 2)
        self.assertEqual(st["validation_decision"], "REJECTED")
        self.assertEqual(st["agent_status"], "STOPPED_INVALID_ACTION")

    def test_14_deterministic_research_data_unchanged(self) -> None:
        rep = _sample_report()
        snap = copy.deepcopy(rep)
        reg = self._reg(rep)
        narr = LocalResearchNarrator(enabled=True)
        plan = _ollama_json({"action": "get_signal_summary", "reason": "Check signals"})
        synth = _ollama_json({
            "explanation": "0 accepted and 5 rejected signals due to REGIME_SIDEWAYS.",
            "referenced_fact_keys": ["accepted_count", "rejected_count", "rejection_reasons"],
            "limitations": ["Synthetic fixture."],
        })
        with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResp(plan), _FakeHTTPResp(synth)]):
            st = run_research_agent("Why were signals rejected?", reg, narr)
        self.assertEqual(rep, snap)
        self.assertEqual(st["agent_status"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
