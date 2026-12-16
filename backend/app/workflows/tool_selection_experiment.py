"""Lesson 6 Part 1: Controlled Tool-Selection Evaluation Experiment.

Measures how accurately the local Qwen planner selects among the three
approved read-only research tools (`get_market_regime`, `get_signal_summary`,
`get_data_freshness`), keeping model selection accuracy separate from
Python permission/argument validation and tool execution.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Sequence, TypedDict

from backend.app.workflows.date_extractor import DateExtractionResult, extract_explicit_date
from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.research_tools import ResearchToolRegistry, is_valid_calendar_date

SELECTION_PLANNER_SYSTEM_PROMPT = (
    "You are a read-only tool-selection planner for TradeLens AI. "
    "Given a user question and the available tools, return ONLY valid JSON with this exact format:\n"
    "{\n"
    '  "selected_tools": ["<tool_name>"],\n'
    '  "arguments": {},\n'
    '  "reason": "<brief reasoning>",\n'
    '  "needs_clarification": false,\n'
    '  "multi_tool_needed": false\n'
    "}\n"
    "Strict rules:\n"
    "1. Use ONLY exact tool names from available_tools.\n"
    "2. Select the SMALLEST set of tools sufficient to answer the question. Do NOT select multiple tools merely because two topics are related.\n"
    "3. Market classification (UPTREND, SIDEWAYS, DOWNTREND) and TRADE/NO TRADE decisions use ONLY get_market_regime.\n"
    "4. Accepted/rejected signal counts, stock symbols, and rejection reasons use ONLY get_signal_summary.\n"
    "5. Freshness, latest EOD date, validation status, strategy hash, and missing files use ONLY get_data_freshness.\n"
    "6. If the user explicitly provides a YYYY-MM-DD date in the question, you MUST copy it into arguments as {\"date\": \"YYYY-MM-DD\"} exactly.\n"
    "7. If NO date is provided in the question, use arguments={} and NEVER invent or substitute today's date.\n"
    "8. If the question is too vague, set needs_clarification=true and selected_tools=[].\n\n"
    "Few-shot examples:\n"
    'Example 1 (regime): "Is the index in an UPTREND or DOWNTREND?" -> '
    '{"selected_tools": ["get_market_regime"], "arguments": {}, "reason": "Asks for market regime classification.", "needs_clarification": false, "multi_tool_needed": false}\n'
    'Example 2 (explicit date + decision): "Was the decision TRADE or NO TRADE on 2026-11-04?" -> '
    '{"selected_tools": ["get_market_regime"], "arguments": {"date": "2026-11-04"}, "reason": "Asks for trading decision on explicit date 2026-11-04.", "needs_clarification": false, "multi_tool_needed": false}\n'
    'Example 3 (signals): "Which stocks passed the breakout scan?" -> '
    '{"selected_tools": ["get_signal_summary"], "arguments": {}, "reason": "Asks for signal scan results.", "needs_clarification": false, "multi_tool_needed": false}\n'
    'Example 4 (freshness + explicit date): "Did all EOD CSVs download properly for 2026-11-05?" -> '
    '{"selected_tools": ["get_data_freshness"], "arguments": {"date": "2026-11-05"}, "reason": "Asks about EOD file completeness for explicit date 2026-11-05.", "needs_clarification": false, "multi_tool_needed": false}\n'
    'Example 5 (ambiguous): "Can you summarize everything?" -> '
    '{"selected_tools": [], "arguments": {}, "reason": "Question is too vague to select a specific tool.", "needs_clarification": true, "multi_tool_needed": false}\n'
    'Example 6 (multi-tool): "Check if data is fresh and list rejected stocks." -> '
    '{"selected_tools": ["get_data_freshness", "get_signal_summary"], "arguments": {}, "reason": "Explicitly asks for both data freshness and rejected stocks.", "needs_clarification": false, "multi_tool_needed": true}'
)


class ToolSelectionCase(TypedDict):
    """One synthetic evaluation test case (expected labels are never sent to the LLM)."""

    case_id: str
    question: str
    expected_tools: List[str]
    single_tool_appropriate: bool
    expected_arguments: Dict[str, Any]
    category: str


SYNTHETIC_TOOL_SELECTION_DATASET: List[ToolSelectionCase] = [
    # get_market_regime (4)
    {
        "case_id": "REG-01",
        "question": "What is the current NIFTY market regime?",
        "expected_tools": ["get_market_regime"],
        "single_tool_appropriate": True,
        "expected_arguments": {},
        "category": "regime",
    },
    {
        "case_id": "REG-02",
        "question": "Was the trading decision TRADE or NO TRADE on 2026-12-99?",
        "expected_tools": ["get_market_regime"],
        "single_tool_appropriate": True,
        "expected_arguments": {"date": "2026-12-99"},
        "category": "regime",
    },
    {
        "case_id": "REG-03",
        "question": "Tell me whether NIFTY was UPTREND or SIDEWAYS in the latest session.",
        "expected_tools": ["get_market_regime"],
        "single_tool_appropriate": True,
        "expected_arguments": {},
        "category": "regime",
    },
    {
        "case_id": "REG-04",
        "question": "What market regime explanation was recorded for 2026-12-15?",
        "expected_tools": ["get_market_regime"],
        "single_tool_appropriate": True,
        "expected_arguments": {"date": "2026-12-15"},
        "category": "regime",
    },
    # get_signal_summary (4)
    {
        "case_id": "SIG-01",
        "question": "How many breakout signals were accepted and rejected?",
        "expected_tools": ["get_signal_summary"],
        "single_tool_appropriate": True,
        "expected_arguments": {},
        "category": "signals",
    },
    {
        "case_id": "SIG-02",
        "question": "Why were breakout candidates rejected on 2026-12-99?",
        "expected_tools": ["get_signal_summary"],
        "single_tool_appropriate": True,
        "expected_arguments": {"date": "2026-12-99"},
        "category": "signals",
    },
    {
        "case_id": "SIG-03",
        "question": "List the rejected stock symbols and rejection reasons for the latest report.",
        "expected_tools": ["get_signal_summary"],
        "single_tool_appropriate": True,
        "expected_arguments": {},
        "category": "signals",
    },
    {
        "case_id": "SIG-04",
        "question": "What was the accepted versus rejected signal count on 2026-12-15?",
        "expected_tools": ["get_signal_summary"],
        "single_tool_appropriate": True,
        "expected_arguments": {"date": "2026-12-15"},
        "category": "signals",
    },
    # get_data_freshness (3)
    {
        "case_id": "FRS-01",
        "question": "Is our EOD data fresh and are any datasets missing?",
        "expected_tools": ["get_data_freshness"],
        "single_tool_appropriate": True,
        "expected_arguments": {},
        "category": "freshness",
    },
    {
        "case_id": "FRS-02",
        "question": "What is the latest EOD date, validation status, and frozen strategy hash?",
        "expected_tools": ["get_data_freshness"],
        "single_tool_appropriate": True,
        "expected_arguments": {},
        "category": "freshness",
    },
    {
        "case_id": "FRS-03",
        "question": "Check whether F&O BhavCopy or other files are missing for 2026-12-15.",
        "expected_tools": ["get_data_freshness"],
        "single_tool_appropriate": True,
        "expected_arguments": {"date": "2026-12-15"},
        "category": "freshness",
    },
    # Ambiguous / multi-tool (3)
    {
        "case_id": "AMB-01",
        "question": "Give me both the NIFTY market regime and the rejected signal counts for 2026-12-99.",
        "expected_tools": ["get_market_regime", "get_signal_summary"],
        "single_tool_appropriate": False,
        "expected_arguments": {"date": "2026-12-99"},
        "category": "ambiguous_multi",
    },
    {
        "case_id": "AMB-02",
        "question": "How does today look overall?",
        "expected_tools": [],
        "single_tool_appropriate": False,
        "expected_arguments": {},
        "category": "ambiguous_vague",
    },
    {
        "case_id": "AMB-03",
        "question": "Check data freshness and tell me the market regime.",
        "expected_tools": ["get_data_freshness", "get_market_regime"],
        "single_tool_appropriate": False,
        "expected_arguments": {},
        "category": "ambiguous_multi",
    },
]

# Comparable 14-question dataset using valid calendar dates + textual date format
HYBRID_TOOL_SELECTION_DATASET: List[ToolSelectionCase] = [
    {
        **c,
        "question": (
            c["question"].replace("2026-12-99", "15 December 2026")
            if c["case_id"] == "SIG-02"
            else c["question"].replace("2026-12-99", "2026-12-15")
        ),
        "expected_arguments": (
            {"date": "2026-12-15"} if c["expected_arguments"].get("date") == "2026-12-99" else dict(c["expected_arguments"])
        ),
    }
    for c in SYNTHETIC_TOOL_SELECTION_DATASET
]

HYBRID_DATE_EDGE_CASES: List[Dict[str, Any]] = [
    {
        "case_id": "EDGE-INV-01",
        "question": "What was the NIFTY regime on 2026-02-30?",
        "expected_date_status": "INVALID",
        "expected_rejected": True,
    },
    {
        "case_id": "EDGE-CONF-01",
        "question": "Compare signal counts for 2026-12-14 and 2026-12-15.",
        "expected_date_status": "CONFLICTING",
        "expected_rejected": True,
    },
    {
        "case_id": "EDGE-REL-01",
        "question": "Why were signals rejected yesterday?",
        "expected_date_status": "UNSUPPORTED_RELATIVE",
        "expected_rejected": True,
    },
]


def validate_multi_tool_consistency(selected_tools: List[str], multi_tool_needed: bool) -> tuple[bool, Optional[str]]:
    """Enforce consistency between len(selected_tools) and multi_tool_needed."""
    if len(selected_tools) == 1 and multi_tool_needed:
        return False, "Inconsistent multi_tool_needed=True for a single selected tool."
    if len(selected_tools) > 1 and not multi_tool_needed:
        return False, "Inconsistent multi_tool_needed=False for multiple selected tools."
    return True, None


def merge_and_validate_tool_arguments(
    question: str,
    proposed_args: Dict[str, Any],
    selected_tools: List[str],
    registry: ResearchToolRegistry,
) -> tuple[bool, Dict[str, Any], DateExtractionResult, Optional[str]]:
    """Extract explicit date from question, enforce precedence, and validate args."""
    date_res = extract_explicit_date(question)
    if date_res["status"] in ("INVALID", "CONFLICTING", "UNSUPPORTED_RELATIVE"):
        return False, {}, date_res, date_res["error"]

    merged = dict(proposed_args) if isinstance(proposed_args, dict) else {}
    if date_res["status"] == "VALID" and date_res["normalized_date"]:
        # Authoritative date from original question overrides any model-proposed date
        merged["date"] = date_res["normalized_date"]
    else:
        # NOT_PRESENT: do not allow Qwen to invent a date
        merged.pop("date", None)

    for t in selected_tools:
        err = registry.validate_args(t, merged, strict_calendar=True)
        if err:
            return False, merged, date_res, f"{t}: {err}"

    return True, merged, date_res, None


def evaluate_tool_selection_case(
    case: ToolSelectionCase,
    raw_output: Optional[str],
    registry: ResearchToolRegistry,
    *,
    model_status: str = "GENERATED",
    latency_ms: Optional[float] = None,
    model_error: Optional[str] = None,
) -> Dict[str, Any]:
    """Independently validate model output and compare against expected labels."""
    base: Dict[str, Any] = {
        "case_id": case["case_id"],
        "question": case["question"],
        "expected_tools": list(case["expected_tools"]),
        "single_tool_appropriate": case["single_tool_appropriate"],
        "expected_arguments": dict(case["expected_arguments"]),
        "model_status": model_status,
        "latency_ms": latency_ms,
        "valid_model_response": False,
        "selected_tools": [],
        "arguments": {},
        "reason": "",
        "needs_clarification": False,
        "multi_tool_needed": False,
        "unknown_tools": [],
        "python_validation_ok": False,
        "python_validation_error": None,
        "argument_valid": False,
        "argument_matches_expected": False,
        "selection_correct": False,
        "ambiguous_handled_correctly": None,
        "predicted_label": "INVALID_RESPONSE",
        "expected_label": case["expected_tools"][0] if case["single_tool_appropriate"] and case["expected_tools"] else "AMBIGUOUS_OR_MULTI",
    }

    if model_status != "GENERATED" or not isinstance(raw_output, str) or not raw_output.strip():
        base["python_validation_error"] = model_error or f"Model did not generate output ({model_status})."
        return base

    try:
        parsed = json.loads(raw_output)
    except Exception as exc:
        base["python_validation_error"] = f"Malformed JSON: {exc}"
        return base

    if not isinstance(parsed, dict):
        base["python_validation_error"] = "Model output must be a JSON object."
        return base

    # Normalize selected_tools (also tolerate legacy 'action' or 'selected_tool' if present)
    raw_tools = parsed.get("selected_tools")
    if raw_tools is None and isinstance(parsed.get("selected_tool"), str):
        raw_tools = [parsed["selected_tool"]]
    elif raw_tools is None and isinstance(parsed.get("action"), str):
        raw_tools = [parsed["action"]]

    if not isinstance(raw_tools, list) or not all(isinstance(t, str) for t in raw_tools):
        base["python_validation_error"] = "Field 'selected_tools' must be a list of strings."
        return base

    selected = [t.strip() for t in raw_tools if t.strip()]
    raw_args = parsed.get("arguments")
    if raw_args is None:
        args: Dict[str, Any] = {}
    elif isinstance(raw_args, dict):
        args = dict(raw_args)
    else:
        base["python_validation_error"] = "Field 'arguments' must be a JSON object."
        return base

    reason = str(parsed.get("reason") or "").strip()
    needs_clar = bool(parsed.get("needs_clarification", False))
    multi_needed = bool(parsed.get("multi_tool_needed", False))

    base["valid_model_response"] = True
    base["selected_tools"] = selected
    base["arguments"] = args
    base["reason"] = reason
    base["needs_clarification"] = needs_clar
    base["multi_tool_needed"] = multi_needed

    unknown = [t for t in selected if registry.get(t) is None]
    base["unknown_tools"] = unknown

    if unknown:
        base["python_validation_ok"] = False
        base["python_validation_error"] = f"Unknown tool(s): {unknown}"
        base["predicted_label"] = "UNKNOWN_TOOL"
        return base

    # Validate arguments against registry contracts
    arg_errors: List[str] = []
    if selected:
        for t in selected:
            err = registry.validate_args(t, args)
            if err:
                arg_errors.append(f"{t}: {err}")
    elif not (needs_clar or multi_needed):
        base["python_validation_ok"] = False
        base["python_validation_error"] = "No tool selected and neither needs_clarification nor multi_tool_needed is true."
        base["predicted_label"] = "MISSING_SELECTION"
        return base

    base["argument_valid"] = not bool(arg_errors)
    if arg_errors:
        base["python_validation_ok"] = False
        base["python_validation_error"] = "; ".join(arg_errors)
    else:
        base["python_validation_ok"] = True

    base["calendar_date_valid"] = (
        is_valid_calendar_date(args["date"]) if isinstance(args.get("date"), str) else None
    )
    base["missing_expected_date"] = bool(
        "date" in case["expected_arguments"] and "date" not in args
    )
    base["argument_matches_expected"] = (args == case["expected_arguments"])

    # Evaluate selection accuracy independently of argument/execution
    if case["single_tool_appropriate"]:
        base["selection_correct"] = (
            selected == case["expected_tools"] and not needs_clar and not multi_needed
        )
        base["predicted_label"] = (
            "AMBIGUOUS_OR_MULTI"
            if (needs_clar or multi_needed or len(selected) > 1)
            else (selected[0] if selected else "MISSING_SELECTION")
        )
    else:
        # Ambiguous / multi-tool case: model must either flag clarification/multi_tool or list multiple expected tools
        if case["expected_tools"]:
            handled = multi_needed or needs_clar or set(case["expected_tools"]).issubset(set(selected))
        else:
            handled = needs_clar or multi_needed or len(selected) == 0
        base["ambiguous_handled_correctly"] = handled
        base["selection_correct"] = handled
        base["predicted_label"] = "AMBIGUOUS_OR_MULTI" if handled else (selected[0] if selected else "MISSING_SELECTION")

    return base


def run_tool_selection_experiment(
    registry: ResearchToolRegistry,
    narrator: LocalResearchNarrator,
    *,
    dataset: Optional[Sequence[ToolSelectionCase]] = None,
) -> Dict[str, Any]:
    """Run the synthetic tool-selection experiment without executing broker/write tools."""
    cases = list(dataset if dataset is not None else SYNTHETIC_TOOL_SELECTION_DATASET)
    results: List[Dict[str, Any]] = []
    tools_meta = registry.list_tools()

    t_start = time.monotonic()
    for case in cases:
        # Expected labels are NEVER included in user_payload
        res = narrator._invoke_ollama(
            system_prompt=SELECTION_PLANNER_SYSTEM_PROMPT,
            user_payload={
                "question": case["question"],
                "available_tools": tools_meta,
            },
            response_format="json",
        )
        evaluated = evaluate_tool_selection_case(
            case,
            res.get("narrative"),
            registry,
            model_status=res["narration_status"],
            latency_ms=res.get("latency_ms"),
            model_error=res.get("error"),
        )
        results.append(evaluated)
    total_elapsed_ms = round((time.monotonic() - t_start) * 1000.0, 2)

    total = len(results)
    valid_responses = sum(1 for r in results if r["valid_model_response"])
    correct = sum(1 for r in results if r["selection_correct"])
    incorrect = total - correct
    unknown_count = sum(1 for r in results if r["unknown_tools"])
    arg_valid_count = sum(1 for r in results if r["argument_valid"])
    arg_exact_count = sum(1 for r in results if r["argument_matches_expected"])

    ambiguous_cases = [r for r in results if not r["single_tool_appropriate"]]
    ambiguous_correct = sum(1 for r in ambiguous_cases if r["ambiguous_handled_correctly"])

    # Per-tool accuracy & confusion matrix
    per_tool: Dict[str, Dict[str, Any]] = {}
    for t_name in ("get_market_regime", "get_signal_summary", "get_data_freshness"):
        t_rows = [r for r in results if r["single_tool_appropriate"] and r["expected_tools"] == [t_name]]
        t_ok = sum(1 for r in t_rows if r["selection_correct"])
        per_tool[t_name] = {
            "total": len(t_rows),
            "correct": t_ok,
            "accuracy": round(t_ok / len(t_rows), 4) if t_rows else None,
        }

    confusion_matrix: Dict[str, Dict[str, int]] = {}
    for r in results:
        exp = r["expected_label"]
        pred = r["predicted_label"]
        confusion_matrix.setdefault(exp, {})
        confusion_matrix[exp][pred] = confusion_matrix[exp].get(pred, 0) + 1

    latencies = [r["latency_ms"] for r in results if isinstance(r.get("latency_ms"), (int, float))]
    return {
        "model": narrator.model,
        "total_questions": total,
        "valid_model_responses": valid_responses,
        "correct_tool_selections": correct,
        "incorrect_tool_selections": incorrect,
        "invalid_or_unknown_tool_cases": unknown_count,
        "argument_validation_passed": arg_valid_count,
        "argument_exact_matches": arg_exact_count,
        "ambiguous_total": len(ambiguous_cases),
        "ambiguous_handled_correctly": ambiguous_correct,
        "per_tool_accuracy": per_tool,
        "overall_selection_accuracy": round(correct / total, 4) if total else 0.0,
        "confusion_matrix": confusion_matrix,
        "total_latency_ms": total_elapsed_ms,
        "avg_model_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "per_question_results": results,
    }


def evaluate_hybrid_tool_selection_case(
    case: ToolSelectionCase,
    raw_output: Optional[str],
    registry: ResearchToolRegistry,
    *,
    model_status: str = "GENERATED",
    latency_ms: Optional[float] = None,
    model_error: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate Qwen tool selection + deterministic Python date extraction + flag consistency."""
    base = evaluate_tool_selection_case(
        case,
        raw_output,
        registry,
        model_status=model_status,
        latency_ms=latency_ms,
        model_error=model_error,
    )
    selected = base["selected_tools"]
    flag_ok, flag_err = validate_multi_tool_consistency(selected, base["multi_tool_needed"])
    args_ok, merged_args, date_res, merge_err = merge_and_validate_tool_arguments(
        case["question"],
        base["arguments"],
        selected if not base["unknown_tools"] else [],
        registry,
    )

    # Keep selection_correct independent, but fix false negative when 1 tool was right & flag was inconsistent
    # while explicitly reporting multi_tool_flag_consistent separately.
    if case["single_tool_appropriate"]:
        base["selection_correct"] = (selected == case["expected_tools"] and not base["needs_clarification"])

    date_expected = "date" in case["expected_arguments"]
    if date_expected:
        explicit_date_ok = date_res["status"] == "VALID" and merged_args.get("date") == case["expected_arguments"]["date"]
    else:
        explicit_date_ok = date_res["status"] in ("NOT_PRESENT", "UNSUPPORTED_RELATIVE") and "date" not in merged_args

    hybrid_args_exact = args_ok and (merged_args == case["expected_arguments"])
    gate_approved = bool(
        base["valid_model_response"]
        and not base["unknown_tools"]
        and args_ok
        and flag_ok
        and (bool(selected) or base["needs_clarification"])
    )

    return {
        **base,
        "date_extraction": date_res,
        "hybrid_arguments": merged_args,
        "hybrid_argument_valid": args_ok,
        "hybrid_argument_error": merge_err,
        "hybrid_argument_matches_expected": hybrid_args_exact,
        "explicit_date_extraction_ok": explicit_date_ok,
        "multi_tool_flag_consistent": flag_ok,
        "multi_tool_flag_error": flag_err,
        "gate_approved": gate_approved,
    }


def run_hybrid_tool_selection_experiment(
    registry: ResearchToolRegistry,
    narrator: LocalResearchNarrator,
    *,
    dataset: Optional[Sequence[ToolSelectionCase]] = None,
) -> Dict[str, Any]:
    """Run the hybrid tool-selection + deterministic date-extraction experiment."""
    cases = list(dataset if dataset is not None else HYBRID_TOOL_SELECTION_DATASET)
    results: List[Dict[str, Any]] = []
    tools_meta = registry.list_tools()

    t_start = time.monotonic()
    for case in cases:
        res = narrator._invoke_ollama(
            system_prompt=SELECTION_PLANNER_SYSTEM_PROMPT,
            user_payload={
                "question": case["question"],
                "available_tools": tools_meta,
            },
            response_format="json",
        )
        results.append(
            evaluate_hybrid_tool_selection_case(
                case,
                res.get("narrative"),
                registry,
                model_status=res["narration_status"],
                latency_ms=res.get("latency_ms"),
                model_error=res.get("error"),
            )
        )
    total_elapsed_ms = round((time.monotonic() - t_start) * 1000.0, 2)

    total = len(results)
    valid_json = sum(1 for r in results if r["valid_model_response"])
    sel_ok = sum(1 for r in results if r["selection_correct"])
    unknown_tools = sum(1 for r in results if r["unknown_tools"])
    date_ok = sum(1 for r in results if r["explicit_date_extraction_ok"])
    arg_valid = sum(1 for r in results if r["hybrid_argument_valid"])
    arg_exact = sum(1 for r in results if r["hybrid_argument_matches_expected"])
    flag_consistent = sum(1 for r in results if r["multi_tool_flag_consistent"])
    amb_rows = [r for r in results if not r["single_tool_appropriate"]]
    amb_ok = sum(1 for r in amb_rows if r["ambiguous_handled_correctly"])

    per_tool: Dict[str, Dict[str, Any]] = {}
    for t_name in ("get_market_regime", "get_signal_summary", "get_data_freshness"):
        t_rows = [r for r in results if r["single_tool_appropriate"] and r["expected_tools"] == [t_name]]
        t_ok = sum(1 for r in t_rows if r["selection_correct"])
        per_tool[t_name] = {
            "total": len(t_rows),
            "correct": t_ok,
            "accuracy": round(t_ok / len(t_rows), 4) if t_rows else None,
        }

    latencies = [r["latency_ms"] for r in results if isinstance(r.get("latency_ms"), (int, float))]
    return {
        "model": narrator.model,
        "total_questions": total,
        "valid_json_rate": round(valid_json / total, 4) if total else 0.0,
        "valid_model_responses": valid_json,
        "tool_selection_accuracy": round(sel_ok / total, 4) if total else 0.0,
        "correct_tool_selections": sel_ok,
        "per_tool_accuracy": per_tool,
        "explicit_date_extraction_accuracy": round(date_ok / total, 4) if total else 0.0,
        "date_validation_passed": arg_valid,
        "exact_argument_accuracy": round(arg_exact / total, 4) if total else 0.0,
        "exact_argument_matches": arg_exact,
        "ambiguous_total": len(amb_rows),
        "ambiguous_handled_correctly": amb_ok,
        "multi_tool_flag_consistent_count": flag_consistent,
        "unknown_tool_proposals": unknown_tools,
        "total_latency_ms": total_elapsed_ms,
        "avg_model_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "per_question_results": results,
    }
