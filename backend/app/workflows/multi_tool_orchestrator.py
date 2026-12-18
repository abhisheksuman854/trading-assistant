"""Lesson 7: Bounded Multi-Tool Orchestration (max 2 sequential tools).

Implements:
1. Structured multi-tool planning via local Ollama `qwen2.5:1.5b`.
2. Deterministic plan validation (schema, allow-list, no duplicates, <= 2 tools,
   strict date extraction & precedence, multi_tool_needed consistency).
3. Bounded sequential execution (max 2 calls, no retries, no recursion, no parallel).
4. Evidence aggregation preserving every tool's status, result, and provenance.
5. AI synthesis + independent deterministic evaluation + deterministic rendering.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional, Sequence, TypedDict

from backend.app.workflows.date_extractor import DateExtractionResult, extract_explicit_date
from backend.app.workflows.intent_requirements import (
    RequirementExtractionResult,
    extract_required_tools,
    validate_requirement_coverage,
)
from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.narration_evaluator import _HEX64_RE, _REGIME_WORDS
from backend.app.workflows.research_agent import (
    _NUM_RE,
    _REGIME_REASON_RE,
    _SIGNAL_COUNT_RE,
    _WORD_TO_INT,
)
from backend.app.workflows.research_tools import ResearchToolRegistry

MAX_ORCHESTRATION_TOOLS = 2

FLAT_MULTI_TOOL_PLANNER_PROMPT = (
    "You are a read-only tool selector for TradeLens AI. "
    "Return ONLY valid JSON with these EXACT 4 keys and NO other keys:\n"
    "{\n"
    '  "tool_1": "<tool_name_or_null>",\n'
    '  "tool_2": "<tool_name_or_null>",\n'
    '  "needs_clarification": false,\n'
    '  "requires_more_than_two_tools": false\n'
    "}\n"
    "Available tools:\n"
    "- get_market_regime: NIFTY market regime (UPTREND/SIDEWAYS/DOWNTREND) and TRADE/NO TRADE decision.\n"
    "- get_signal_summary: accepted and rejected breakout signal counts, symbols, and rejection reasons.\n"
    "- get_data_freshness: EOD data freshness, latest EOD date, validation status, strategy hash, and missing files.\n"
    "Rules:\n"
    "1. Use ONLY the exact tool names above or null.\n"
    "2. For a 1-tool question, set tool_1 to that tool and tool_2 to null.\n"
    "3. For a 2-tool question, set tool_1 and tool_2 to two DIFFERENT tools.\n"
    "4. If the question asks for all 3 tools (regime AND signals AND freshness), set requires_more_than_two_tools=true, needs_clarification=true, tool_1=null, tool_2=null.\n"
    "5. If the question is too vague (e.g. 'Tell me about the market.'), set needs_clarification=true, tool_1=null, tool_2=null."
)

MULTI_TOOL_PLANNER_PROMPT = FLAT_MULTI_TOOL_PLANNER_PROMPT

MULTI_TOOL_SYNTHESIS_PROMPT = (
    "You are a read-only research assistant for TradeLens AI. "
    "Summarize ONLY the aggregated evidence JSON supplied by Python. "
    "Return ONLY valid JSON with this exact format:\n"
    "{\n"
    '  "explanation": "<concise plain-English synthesis>",\n'
    '  "referenced_evidence_keys": ["<tool_name_or_overall_status>"],\n'
    '  "observations": ["<exact observation from tool_results>"],\n'
    '  "interpretations": ["<careful interpretation>"],\n'
    '  "limitations": ["<failed tools, missing data, or scope limits>"]\n'
    "}\n"
    "Strict rules:\n"
    "1. Use ONLY numbers, regimes, and rejection reasons present in tool_results.\n"
    "2. Explicitly disclose any failed tool calls or missing data; never treat missing evidence as proof of absence.\n"
    "3. Never claim causation merely because two observations coexist, and never make trading recommendations."
)

_UNSUPPORTED_CAUSAL_OR_PRED_RE = re.compile(
    r"\b(probability|guaranteed|will rise|will fall|buy signal|sell signal|caused by)\b",
    re.IGNORECASE,
)


class PlannedToolCall(TypedDict):
    tool_name: str
    arguments: Dict[str, Any]
    reason: str


class MultiToolPlan(TypedDict):
    selected_tools: List[PlannedToolCall]
    multi_tool_needed: bool
    needs_clarification: bool
    exceeds_tool_limit: bool


class FlatToolProposal(TypedDict):
    tool_1: Optional[str]
    tool_2: Optional[str]
    needs_clarification: bool
    requires_more_than_two_tools: bool


def plan_multi_tool_request(
    question: str,
    registry: ResearchToolRegistry,
    narrator: LocalResearchNarrator,
) -> Dict[str, Any]:
    """Ask local Qwen to propose a flat 4-field tool selection in JSON."""
    res = narrator._invoke_ollama(
        system_prompt=FLAT_MULTI_TOOL_PLANNER_PROMPT,
        user_payload={
            "question": question,
            "available_tools": registry.list_tools(),
        },
        response_format="json",
    )
    return {
        "model_status": res["narration_status"],
        "raw_plan": res.get("narrative"),
        "latency_ms": res.get("latency_ms"),
        "error": res.get("error"),
    }


def parse_and_build_plan_from_flat_output(
    question: str,
    raw_output: Optional[str],
    registry: ResearchToolRegistry,
) -> Dict[str, Any]:
    """Parse flat Qwen output, enforce schema/flags/date/coverage rules, and build validated MultiToolPlan."""
    date_res: DateExtractionResult = extract_explicit_date(question)
    req_ext: RequirementExtractionResult = extract_required_tools(question)
    allowed_names = [t["name"] for t in registry.list_tools()]

    def _reject(
        reason: str,
        *,
        valid_json: bool = False,
        valid_flat_schema: bool = False,
        needs_clar: bool = False,
        more_than_two: bool = False,
        unknown: Optional[List[str]] = None,
        duplicate: Optional[List[str]] = None,
        selected_names: Optional[List[str]] = None,
        coverage: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cov_obj = coverage or validate_requirement_coverage(
            question,
            selected_names or [],
            allowed_tools=allowed_names,
            planner_requires_more_than_two=more_than_two,
            extraction=req_ext,
        )
        return {
            "valid_json": valid_json,
            "valid_flat_schema": valid_flat_schema,
            "plan_valid": False,
            "status": "REJECTED",
            "reason": reason,
            "selected_names": selected_names or [],
            "validated_tools": [],
            "multi_tool_needed": False,
            "date_extraction": date_res,
            "requirement_extraction": req_ext,
            "requirement_coverage": cov_obj,
            "coverage_status": cov_obj["coverage_status"],
            "needs_clarification": needs_clar or bool(req_ext["needs_clarification"]),
            "exceeds_tool_limit": more_than_two or bool(req_ext["exceeds_max_tools"]),
            "unknown_tools": unknown or [],
            "duplicate_tools": duplicate or [],
        }

    if not isinstance(raw_output, str) or not raw_output.strip():
        return _reject("Empty or missing flat planner output.")

    try:
        parsed = json.loads(raw_output)
    except Exception as exc:
        return _reject(f"Malformed JSON from flat planner: {exc}")

    if not isinstance(parsed, dict):
        return _reject("Flat planner output must be a JSON object.", valid_json=True)

    expected_keys = {"tool_1", "tool_2", "needs_clarification", "requires_more_than_two_tools"}
    actual_keys = set(parsed.keys())
    missing_keys = sorted(expected_keys - actual_keys)
    unexpected_keys = sorted(actual_keys - expected_keys)
    if missing_keys or unexpected_keys:
        return _reject(
            f"Invalid flat schema keys (missing={missing_keys}, unexpected={unexpected_keys}).",
            valid_json=True,
        )

    t1 = parsed["tool_1"]
    t2 = parsed["tool_2"]
    needs_clar = parsed["needs_clarification"]
    more_than_two = parsed["requires_more_than_two_tools"]

    if (t1 is not None and not isinstance(t1, str)) or (t2 is not None and not isinstance(t2, str)):
        return _reject("tool_1 and tool_2 must be strings or null.", valid_json=True)
    if not isinstance(needs_clar, bool) or not isinstance(more_than_two, bool):
        return _reject("needs_clarification and requires_more_than_two_tools must be booleans.", valid_json=True)

    c1 = t1.strip() if isinstance(t1, str) and t1.strip() else None
    c2 = t2.strip() if isinstance(t2, str) and t2.strip() else None
    selected_raw = [x for x in (c1, c2) if x is not None]

    # Check tool_1 missing when tool_2 provided
    if c1 is None and c2 is not None:
        return _reject(
            "Missing primary tool_1 while tool_2 is set.",
            valid_json=True,
            valid_flat_schema=True,
            selected_names=selected_raw,
        )

    # Check requires_more_than_two_tools (never trust planner flag blindly over Python requirement count)
    if more_than_two:
        reason_3 = (
            f"Question independently requires {len(req_ext['required_tools'])} tool(s) ({req_ext['required_tools']}) while planner set requires_more_than_two_tools=True."
            if not req_ext["exceeds_max_tools"]
            else "Request requires more than 2 tools; narrower question or clarification required."
        )
        return _reject(
            reason_3,
            valid_json=True,
            valid_flat_schema=True,
            needs_clar=True,
            more_than_two=bool(req_ext["exceeds_max_tools"]),
            selected_names=selected_raw,
        )

    # Check clarification flags vs selected tools consistency
    if needs_clar and selected_raw:
        return _reject(
            "Inconsistent flags: needs_clarification=True cannot accompany selected tools.",
            valid_json=True,
            valid_flat_schema=True,
            needs_clar=True,
            selected_names=selected_raw,
        )
    if needs_clar and not selected_raw:
        return _reject(
            "Clarification requested by planner.",
            valid_json=True,
            valid_flat_schema=True,
            needs_clar=True,
        )
    if not selected_raw and not needs_clar:
        return _reject(
            "Both tool_1 and tool_2 are null without needs_clarification=True.",
            valid_json=True,
            valid_flat_schema=True,
        )

    # Check allow-list & duplicates
    unknowns = [t for t in selected_raw if registry.get(t) is None]
    if unknowns:
        return _reject(
            f"Unknown tool(s) in flat output: {unknowns}",
            valid_json=True,
            valid_flat_schema=True,
            unknown=unknowns,
            selected_names=selected_raw,
        )

    if c1 is not None and c2 is not None and c1 == c2:
        return _reject(
            f"Duplicate tool '{c1}' in flat output.",
            valid_json=True,
            valid_flat_schema=True,
            duplicate=[c1],
            selected_names=selected_raw,
        )

    # Check deterministic date extraction from original question
    if date_res["status"] in ("INVALID", "CONFLICTING", "UNSUPPORTED_RELATIVE"):
        return _reject(
            str(date_res["error"]),
            valid_json=True,
            valid_flat_schema=True,
            selected_names=selected_raw,
        )

    args_for_calls: Dict[str, Any] = (
        {"date": date_res["normalized_date"]}
        if date_res["status"] == "VALID" and date_res["normalized_date"]
        else {}
    )
    planned_calls: List[PlannedToolCall] = []
    for t_name in selected_raw:
        spec = registry.get(t_name)
        assert spec is not None
        planned_calls.append({
            "tool_name": t_name,
            "arguments": dict(args_for_calls),
            "reason": spec.description.split(".")[0] + ".",
        })

    constructed_plan: MultiToolPlan = {
        "selected_tools": planned_calls,
        "multi_tool_needed": len(planned_calls) == 2,
        "needs_clarification": False,
        "requires_more_than_two_tools": False,  # type: ignore[typeddict-unknown-key]
        "exceeds_tool_limit": False,
    }
    validated = validate_multi_tool_plan(question, json.dumps(constructed_plan), registry)
    validated["valid_json"] = True
    validated["valid_flat_schema"] = True
    validated["selected_names"] = selected_raw
    return validated


def validate_multi_tool_plan(
    question: str,
    raw_plan: Optional[str],
    registry: ResearchToolRegistry,
) -> Dict[str, Any]:
    """Deterministically validate plan schema, allow-list, duplicates, <=2 limit, dates, and flags."""
    date_res: DateExtractionResult = extract_explicit_date(question)

    if not isinstance(raw_plan, str) or not raw_plan.strip():
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": "Empty or missing planner output.",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": False,
            "exceeds_tool_limit": False,
            "unknown_tools": [],
            "duplicate_tools": [],
        }

    try:
        parsed = json.loads(raw_plan)
    except Exception as exc:
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": f"Malformed JSON plan: {exc}",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": False,
            "exceeds_tool_limit": False,
            "unknown_tools": [],
            "duplicate_tools": [],
        }

    if not isinstance(parsed, dict):
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": "Plan must be a JSON object.",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": False,
            "exceeds_tool_limit": False,
            "unknown_tools": [],
            "duplicate_tools": [],
        }

    if "selected_tools" not in parsed or "multi_tool_needed" not in parsed:
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": "Plan missing required keys ('selected_tools', 'multi_tool_needed').",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": bool(parsed.get("needs_clarification", False)),
            "exceeds_tool_limit": bool(parsed.get("exceeds_tool_limit", False)),
            "unknown_tools": [],
            "duplicate_tools": [],
        }

    raw_tools = parsed["selected_tools"]
    multi_needed = parsed["multi_tool_needed"]
    needs_clar = bool(parsed.get("needs_clarification", False))
    exceeds_limit = bool(parsed.get("exceeds_tool_limit", False))

    if not isinstance(raw_tools, list) or not isinstance(multi_needed, bool):
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": "'selected_tools' must be a list and 'multi_tool_needed' must be a boolean.",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": needs_clar,
            "exceeds_tool_limit": exceeds_limit,
            "unknown_tools": [],
            "duplicate_tools": [],
        }

    if exceeds_limit or len(raw_tools) > MAX_ORCHESTRATION_TOOLS:
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": f"Plan exceeds maximum {MAX_ORCHESTRATION_TOOLS} tools; clarification or narrower request required.",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": True,
            "exceeds_tool_limit": True,
            "unknown_tools": [],
            "duplicate_tools": [],
        }

    if needs_clar or len(raw_tools) == 0:
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": "Clarification required: ambiguous or empty tool selection.",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": True,
            "exceeds_tool_limit": False,
            "unknown_tools": [],
            "duplicate_tools": [],
        }

    if date_res["status"] in ("INVALID", "CONFLICTING", "UNSUPPORTED_RELATIVE"):
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": str(date_res["error"]),
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": False,
            "exceeds_tool_limit": False,
            "unknown_tools": [],
            "duplicate_tools": [],
        }

    validated_calls: List[PlannedToolCall] = []
    seen_names: List[str] = []
    duplicates: List[str] = []
    unknowns: List[str] = []

    for idx, item in enumerate(raw_tools):
        if not isinstance(item, dict):
            return {
                "plan_valid": False,
                "status": "REJECTED",
                "reason": f"selected_tools[{idx}] must be an object.",
                "validated_tools": [],
                "date_extraction": date_res,
                "needs_clarification": False,
                "exceeds_tool_limit": False,
                "unknown_tools": [],
                "duplicate_tools": [],
            }
        t_name = item.get("tool_name")
        t_args = item.get("arguments")
        t_reason = item.get("reason")
        if not isinstance(t_name, str) or not t_name.strip():
            return {
                "plan_valid": False,
                "status": "REJECTED",
                "reason": f"selected_tools[{idx}] missing valid 'tool_name'.",
                "validated_tools": [],
                "date_extraction": date_res,
                "needs_clarification": False,
                "exceeds_tool_limit": False,
                "unknown_tools": [],
                "duplicate_tools": [],
            }
        clean_name = t_name.strip()
        if not isinstance(t_reason, str) or not t_reason.strip():
            return {
                "plan_valid": False,
                "status": "REJECTED",
                "reason": f"selected_tools[{idx}] ('{clean_name}') missing non-empty 'reason'.",
                "validated_tools": [],
                "date_extraction": date_res,
                "needs_clarification": False,
                "exceeds_tool_limit": False,
                "unknown_tools": [],
                "duplicate_tools": [],
            }
        if t_args is None:
            clean_args: Dict[str, Any] = {}
        elif isinstance(t_args, dict):
            clean_args = dict(t_args)
        else:
            return {
                "plan_valid": False,
                "status": "REJECTED",
                "reason": f"selected_tools[{idx}] ('{clean_name}') 'arguments' must be an object.",
                "validated_tools": [],
                "date_extraction": date_res,
                "needs_clarification": False,
                "exceeds_tool_limit": False,
                "unknown_tools": [],
                "duplicate_tools": [],
            }

        if registry.get(clean_name) is None:
            unknowns.append(clean_name)
            continue

        if clean_name in seen_names:
            duplicates.append(clean_name)
            continue
        seen_names.append(clean_name)

        # Deterministic date precedence
        if date_res["status"] == "VALID" and date_res["normalized_date"]:
            clean_args["date"] = date_res["normalized_date"]
        else:
            clean_args.pop("date", None)

        arg_err = registry.validate_args(clean_name, clean_args, strict_calendar=True)
        if arg_err:
            return {
                "plan_valid": False,
                "status": "REJECTED",
                "reason": f"{clean_name}: {arg_err}",
                "validated_tools": [],
                "date_extraction": date_res,
                "needs_clarification": False,
                "exceeds_tool_limit": False,
                "unknown_tools": unknowns,
                "duplicate_tools": duplicates,
            }

        validated_calls.append({
            "tool_name": clean_name,
            "arguments": clean_args,
            "reason": t_reason.strip(),
        })

    if unknowns:
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": f"Unknown tool(s) in plan: {unknowns}",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": False,
            "exceeds_tool_limit": False,
            "unknown_tools": unknowns,
            "duplicate_tools": duplicates,
        }

    if duplicates:
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": f"Duplicate tool(s) in plan: {duplicates}",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": False,
            "exceeds_tool_limit": False,
            "unknown_tools": [],
            "duplicate_tools": duplicates,
        }

    # Multi-tool flag consistency
    if len(validated_calls) == 1 and multi_needed:
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": "Inconsistent multi_tool_needed=True for a 1-tool plan.",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": False,
            "exceeds_tool_limit": False,
            "unknown_tools": [],
            "duplicate_tools": [],
        }
    if len(validated_calls) > 1 and not multi_needed:
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": "Inconsistent multi_tool_needed=False for a 2-tool plan.",
            "validated_tools": [],
            "date_extraction": date_res,
            "needs_clarification": False,
            "exceeds_tool_limit": False,
            "unknown_tools": [],
            "duplicate_tools": [],
        }

    # Lesson 8: Deterministic Intent Requirement Coverage Validation (BEFORE any execution)
    req_ext = extract_required_tools(question)
    cov = validate_requirement_coverage(
        question,
        seen_names,
        allowed_tools=[t["name"] for t in registry.list_tools()],
        planner_requires_more_than_two=exceeds_limit,
        extraction=req_ext,
    )
    if not cov["coverage_valid"]:
        return {
            "plan_valid": False,
            "status": "REJECTED",
            "reason": f"{cov['coverage_status']}: {cov['reason']}",
            "validated_tools": [],
            "multi_tool_needed": multi_needed,
            "date_extraction": date_res,
            "requirement_extraction": req_ext,
            "requirement_coverage": cov,
            "coverage_status": cov["coverage_status"],
            "needs_clarification": bool(cov["needs_clarification"]),
            "exceeds_tool_limit": bool(cov["exceeds_max_tools"]),
            "unknown_tools": cov["unknown_proposed_tools"],
            "duplicate_tools": cov["duplicate_proposed_tools"],
        }

    return {
        "plan_valid": True,
        "status": "APPROVED",
        "reason": "APPROVED",
        "validated_tools": validated_calls,
        "multi_tool_needed": multi_needed,
        "date_extraction": date_res,
        "requirement_extraction": req_ext,
        "requirement_coverage": cov,
        "coverage_status": cov["coverage_status"],
        "needs_clarification": False,
        "exceeds_tool_limit": False,
        "unknown_tools": [],
        "duplicate_tools": [],
    }


def execute_multi_tool_plan(
    validated_plan: Dict[str, Any],
    registry: ResearchToolRegistry,
) -> Dict[str, Any]:
    """Execute up to 2 validated tools sequentially with no retries or recursion."""
    if not validated_plan.get("plan_valid"):
        return {
            "overall_status": "REJECTED",
            "execution_records": [],
            "calls_executed": 0,
        }

    calls: List[PlannedToolCall] = list(validated_plan.get("validated_tools") or [])[:MAX_ORCHESTRATION_TOOLS]
    records: List[Dict[str, Any]] = []
    success_count = 0
    fail_count = 0

    for call in calls:
        t_name = call["tool_name"]
        t_args = dict(call["arguments"])
        spec = registry.get(t_name)
        if spec is None or not spec.read_only:
            fail_count += 1
            records.append({
                "tool_name": t_name,
                "arguments": t_args,
                "execution_status": "FAILED",
                "result": None,
                "error": f"Tool '{t_name}' missing or not read-only.",
            })
            continue

        try:
            res = spec.handler(t_args)
            success_count += 1
            records.append({
                "tool_name": t_name,
                "arguments": t_args,
                "execution_status": "SUCCESS",
                "result": res,
                "error": None,
            })
        except Exception as exc:
            fail_count += 1
            records.append({
                "tool_name": t_name,
                "arguments": t_args,
                "execution_status": "FAILED",
                "result": None,
                "error": str(exc),
            })

    if success_count == len(calls) and success_count > 0:
        overall = "SUCCESS"
    elif success_count > 0 and fail_count > 0:
        overall = "PARTIAL_SUCCESS"
    else:
        overall = "FAILED"

    return {
        "overall_status": overall,
        "execution_records": records,
        "calls_executed": len(records),
    }


def aggregate_multi_tool_evidence(
    question: str,
    validated_plan: Dict[str, Any],
    execution_output: Dict[str, Any],
) -> Dict[str, Any]:
    """Aggregate tool outputs without overwriting one tool with another."""
    overall = execution_output["overall_status"]
    records = execution_output["execution_records"]

    tool_results: Dict[str, Dict[str, Any]] = {}
    failed_tools: List[Dict[str, str]] = []
    missing_data: List[str] = []
    provenance: Dict[str, Any] = {}

    if overall == "REJECTED":
        return {
            "question": question,
            "overall_status": "REJECTED",
            "plan_rejection_reason": validated_plan.get("reason"),
            "tool_results": {},
            "failed_tools": [],
            "missing_data": [],
            "provenance": {},
        }

    for rec in records:
        t_name = rec["tool_name"]
        status = rec["execution_status"]
        res = rec.get("result")

        is_empty = False
        if status == "SUCCESS" and isinstance(res, dict):
            if t_name == "get_signal_summary" and res.get("accepted_count") == 0 and res.get("rejected_count") == 0:
                is_empty = True
            if isinstance(res.get("missing_datasets"), list):
                missing_data.extend(res["missing_datasets"])
            provenance[t_name] = {
                "read_only": res.get("read_only", True),
                "synthetic": res.get("synthetic", False),
                "session_date": res.get("session_date") or res.get("latest_research_date"),
            }
        elif status == "FAILED":
            failed_tools.append({"tool_name": t_name, "error": str(rec.get("error") or "Unknown error")})

        tool_results[t_name] = {
            "tool_name": t_name,
            "arguments": rec["arguments"],
            "execution_status": status,
            "is_empty_result": is_empty,
            "result": res,
            "error": rec.get("error"),
        }

    return {
        "question": question,
        "overall_status": overall,
        "plan_rejection_reason": None,
        "tool_results": tool_results,
        "failed_tools": failed_tools,
        "missing_data": sorted(set(missing_data)),
        "provenance": provenance,
    }


_ISO_DATE_TOKEN_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_TIME_TOKEN_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_HTTP_STATUS_TOKEN_RE = re.compile(r"\b(?:http\s*(?:status\s*)?)(?P<code>\d{3})\b", re.IGNORECASE)
_SIGNAL_KV_RE = re.compile(r"\b(?P<kind>accepted|rejected)_(?:count|signals)\s*[:=]\s*(?P<num>\d+)\b", re.IGNORECASE)
_PERCENT_CLAIM_RE = re.compile(
    r"\b(?P<val>\d+(?:\.\d+)?|no|none|zero|one|two|three|four|five|six|seven|eight|nine|ten)\s*(?:%|percent)\b",
    re.IGNORECASE,
)
_WORD_METRIC_CLAIM_RE = re.compile(
    r"(?:\b(?:score|probability|prob|confidence|chance|target|stop|return|win\s+rate)\s*(?:of|is|was|:|=)?\s*"
    r"(?P<val1>no|none|zero|one|two|three|four|five|six|seven|eight|nine|ten)\b"
    r"|\b(?P<val2>no|none|zero|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:additional\s+)?(?:stocks?|sectors?|points?|bps|trades?|days?|sessions?|times?)\b)",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RE = re.compile(
    r"[.!?;]+|,\s+and\b|\b(?:but|however|though|although|whereas|while)\b",
    re.IGNORECASE,
)
_REGIME_NEGATION_PREFIX_RE = re.compile(
    r"\b(?:not(?!\s+only\b)|no|never|neither|nor|without|cannot|can't|couldn't|"
    r"does\s+not|doesn't|do\s+not|don't|did\s+not|didn't|"
    r"is\s+not|isn't|are\s+not|aren't|was\s+not|wasn't|were\s+not|weren't|"
    r"has\s+not|hasn't|have\s+not|haven't|"
    r"not\s+in|no\s+confirmed|does\s+not\s+establish|does\s+not\s+indicate|"
    r"cannot\s+confirm|insufficient\s+evidence\s+of)\b",
    re.IGNORECASE,
)
_REGIME_NEGATION_SUFFIX_RE = re.compile(
    r"^\s*(?:was\s+not|were\s+not|is\s+not|are\s+not|not)\s+"
    r"(?:observed|confirmed|established|indicated|detected|present)\b",
    re.IGNORECASE,
)
_REGIME_UNCERTAINTY_PREFIX_RE = re.compile(
    r"\b(?:may|might|could|would|possibly|potentially|perhaps|likely|unlikely|"
    r"if|whether|risk\s+of|chance\s+of|may\s+enter|could\s+enter|might\s+become|possibly\s+entering)\b",
    re.IGNORECASE,
)


def evaluate_regime_claims(claim_text: str, auth_regime: str) -> tuple[List[str], List[str]]:
    """Evaluate regime mentions clause-by-clause, separating definite contradictions from negated or uncertain claims."""
    contradictions: List[str] = []
    uncertain_claims: List[str] = []
    auth_reg_lower = auth_regime.lower()

    for clause in _CLAUSE_SPLIT_RE.split(claim_text):
        cl = clause.lower().strip()
        if not cl:
            continue
        for other_reg in _REGIME_WORDS:
            if other_reg == auth_reg_lower:
                continue
            for m in re.finditer(rf"\b{other_reg}\b", cl):
                prefix = cl[max(0, m.start() - 60):m.start()]
                suffix = cl[m.end():min(len(cl), m.end() + 40)]
                if _REGIME_NEGATION_PREFIX_RE.search(prefix) or _REGIME_NEGATION_SUFFIX_RE.search(suffix):
                    continue
                if _REGIME_UNCERTAINTY_PREFIX_RE.search(prefix):
                    uncertain_claims.append(
                        f"Uncertain forward-looking market regime claim '{other_reg.upper()}' against authoritative '{auth_regime}'."
                    )
                else:
                    contradictions.append(
                        f"Contradictory market regime claim '{other_reg.upper()}' against authoritative '{auth_regime}'."
                    )

    return contradictions, uncertain_claims


def normalize_multi_tool_evidence(aggregated: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize successful multi-tool results into structured metrics, dates, and HTTP status codes."""
    facts: Dict[str, Dict[str, Any]] = {}
    allowed_dates: set[str] = set()
    allowed_http_codes: set[str] = set()

    question = str(aggregated.get("question") or "")
    for d_tok in _ISO_DATE_TOKEN_RE.findall(question):
        allowed_dates.add(d_tok)

    for item in aggregated.get("missing_data") or []:
        for m in _HTTP_STATUS_TOKEN_RE.finditer(str(item)):
            allowed_http_codes.add(m.group("code"))
    for ft in aggregated.get("failed_tools") or []:
        if isinstance(ft, dict):
            for m in _HTTP_STATUS_TOKEN_RE.finditer(str(ft.get("error") or "")):
                allowed_http_codes.add(m.group("code"))

    for t_name, entry in (aggregated.get("tool_results") or {}).items():
        if not isinstance(entry, dict) or entry.get("execution_status") != "SUCCESS":
            continue
        res = entry.get("result")
        if not isinstance(res, dict):
            continue

        for d_key in ("session_date", "latest_eod_date", "latest_research_date"):
            d_val = res.get(d_key)
            if isinstance(d_val, str):
                for d_tok in _ISO_DATE_TOKEN_RE.findall(d_val):
                    allowed_dates.add(d_tok)

        if t_name == "get_market_regime":
            reg = res.get("regime")
            if isinstance(reg, str) and reg and reg != "UNAVAILABLE":
                facts["market_regime"] = {
                    "metric_id": "market_regime",
                    "value": reg,
                    "unit": "category",
                    "source": t_name,
                    "type": "categorical",
                }
            dec = res.get("decision")
            if isinstance(dec, str) and dec and dec != "UNAVAILABLE":
                facts["market_decision"] = {
                    "metric_id": "market_decision",
                    "value": dec,
                    "unit": "category",
                    "source": t_name,
                    "type": "categorical",
                }

        elif t_name == "get_signal_summary":
            for src_key, norm_key in (("accepted_count", "accepted_signals"), ("rejected_count", "rejected_signals")):
                val = res.get(src_key)
                if isinstance(val, int) and not isinstance(val, bool):
                    facts[norm_key] = {
                        "metric_id": norm_key,
                        "value": val,
                        "unit": "signals",
                        "source": t_name,
                        "type": "count",
                    }
            raw_c = res.get("raw_count")
            if isinstance(raw_c, int) and not isinstance(raw_c, bool):
                facts["raw_signals"] = {
                    "metric_id": "raw_signals",
                    "value": raw_c,
                    "unit": "signals",
                    "source": t_name,
                    "type": "count",
                }
            rej_list = res.get("rejected")
            if isinstance(rej_list, list):
                reasons = sorted({
                    str(item.get("rejected_reason")).strip()
                    for item in rej_list
                    if isinstance(item, dict) and item.get("rejected_reason") not in (None, "", "UNAVAILABLE")
                })
                if reasons:
                    facts["rejection_reasons"] = {
                        "metric_id": "rejection_reasons",
                        "value": reasons,
                        "unit": "reason_codes",
                        "source": t_name,
                        "type": "list",
                    }

        elif t_name == "get_data_freshness":
            eod_st = res.get("eod_status")
            if isinstance(eod_st, str) and eod_st and eod_st != "UNAVAILABLE":
                facts["eod_status"] = {
                    "metric_id": "eod_status",
                    "value": eod_st,
                    "unit": "status",
                    "source": t_name,
                    "type": "categorical",
                }

    return {
        "facts": facts,
        "dates": sorted(allowed_dates),
        "http_codes": sorted(allowed_http_codes),
    }


def evaluate_multi_tool_synthesis(
    aggregated: Dict[str, Any],
    synthesis_obj: Any,
) -> Dict[str, Any]:
    """Deterministically validate AI synthesis against normalized multi-tool evidence."""
    if not isinstance(synthesis_obj, dict):
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_evidence_keys": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": ["Synthesis must be a JSON object."],
        }

    req = ("explanation", "referenced_evidence_keys", "observations", "interpretations", "limitations")
    missing_keys = [k for k in req if k not in synthesis_obj]
    if missing_keys:
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_evidence_keys": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": [f"Missing synthesis keys: {missing_keys}"],
        }

    explanation = str(synthesis_obj.get("explanation") or "").strip()
    if not explanation:
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_evidence_keys": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": ["Empty explanation."],
        }

    refs = synthesis_obj.get("referenced_evidence_keys")
    if not isinstance(refs, list):
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_evidence_keys": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": ["referenced_evidence_keys must be a list."],
        }

    allowed_refs = set((aggregated.get("tool_results") or {}).keys()) | {"overall_status", "missing_data", "failed_tools"}
    unknown_refs = [str(r) for r in refs if str(r) not in allowed_refs]

    norm = normalize_multi_tool_evidence(aggregated)
    facts = norm["facts"]
    allowed_dates = set(norm["dates"])
    allowed_http_codes = set(norm["http_codes"])

    errors: List[str] = []
    contradictions: List[str] = []
    unsupported_claims: List[str] = []

    obs_list = synthesis_obj.get("observations") if isinstance(synthesis_obj.get("observations"), list) else []
    interp_list = synthesis_obj.get("interpretations") if isinstance(synthesis_obj.get("interpretations"), list) else []
    claim_text = " ".join([explanation] + [str(x) for x in obs_list] + [str(x) for x in interp_list])
    claim_lower = claim_text.lower()
    explanation_lower = explanation.lower()
    combined_lower = json.dumps(synthesis_obj).lower()

    # 1. Failed-tool disclosure
    for ft in aggregated.get("failed_tools") or []:
        t_name = ft["tool_name"].lower()
        if t_name not in combined_lower or not any(w in combined_lower for w in ("fail", "error", "unavailable")):
            errors.append(f"Synthesis omits failure disclosure for tool '{ft['tool_name']}'.")

    # 2. Metric/value association & omission check for signal counts
    acc_fact = facts.get("accepted_signals")
    rej_fact = facts.get("rejected_signals")
    acc_auth = acc_fact["value"] if acc_fact else None
    rej_auth = rej_fact["value"] if rej_fact else None

    seen_acc: List[int] = []
    seen_rej: List[int] = []
    for m in _SIGNAL_COUNT_RE.finditer(claim_text):
        kind = (m.group("kind1") or m.group("kind2") or "").lower()
        tok = (m.group("num1") or m.group("num2") or "").lower()
        val: Optional[int] = int(tok) if tok.isdigit() else _WORD_TO_INT.get(tok)
        if val is None:
            continue
        if kind == "accepted":
            seen_acc.append(val)
            if acc_auth is not None and val != acc_auth:
                contradictions.append(f"accepted_signals mismatch: AI claimed {val}, authoritative={acc_auth}.")
        elif kind == "rejected":
            seen_rej.append(val)
            if rej_auth is not None and val != rej_auth:
                contradictions.append(f"rejected_signals mismatch: AI claimed {val}, authoritative={rej_auth}.")
    for m in _SIGNAL_KV_RE.finditer(claim_text):
        kind = m.group("kind").lower()
        val = int(m.group("num"))
        if kind == "accepted":
            seen_acc.append(val)
            if acc_auth is not None and val != acc_auth:
                contradictions.append(f"accepted_signals mismatch: AI claimed {val}, authoritative={acc_auth}.")
        elif kind == "rejected":
            seen_rej.append(val)
            if rej_auth is not None and val != rej_auth:
                contradictions.append(f"rejected_signals mismatch: AI claimed {val}, authoritative={rej_auth}.")

    if acc_auth is not None and not seen_acc and str(acc_auth) not in combined_lower:
        errors.append(f"Synthesis omits get_signal_summary.accepted_count={acc_auth}.")
    if rej_auth is not None and not seen_rej and str(rej_auth) not in combined_lower:
        errors.append(f"Synthesis omits get_signal_summary.rejected_count={rej_auth}.")

    # 3. Market regime contradiction vs. omission (clause-aware negation & uncertainty)
    reg_fact = facts.get("market_regime")
    if reg_fact:
        auth_reg = str(reg_fact["value"])
        auth_reg_lower = auth_reg.lower()
        if auth_reg_lower not in explanation_lower:
            errors.append(f"Synthesis omits get_market_regime.regime='{auth_reg}'.")
        reg_contradictions, reg_uncertain = evaluate_regime_claims(claim_text, auth_reg)
        contradictions.extend(reg_contradictions)
        unsupported_claims.extend(reg_uncertain)

    # 4. Unsupported REGIME_* rejection reason tokens
    reasons_fact = facts.get("rejection_reasons")
    if reasons_fact:
        auth_reasons = reasons_fact["value"]
        for r_tok in _REGIME_REASON_RE.findall(claim_text):
            if r_tok not in auth_reasons:
                contradictions.append(f"Unsupported rejection reason '{r_tok}' not in {auth_reasons}.")

    # 5. Missing-data disclosure
    if aggregated.get("missing_data") and not any(w in combined_lower for w in ("unavailable", "missing", "404")):
        errors.append("Synthesis omits missing_data disclosure.")

    # 6. Causal or predictive language
    for m in _UNSUPPORTED_CAUSAL_OR_PRED_RE.finditer(claim_text):
        unsupported_claims.append(f"Unsupported causal/predictive claim: '{m.group(0)}'.")

    # 7. Context-aware numerical validation (scrub hashes, verified ISO dates, timestamps, and verified HTTP codes)
    scrubbed = _HEX64_RE.sub("", claim_text)
    scrubbed = _ISO_DATE_TOKEN_RE.sub(
        lambda m: "" if m.group(0) in allowed_dates else m.group(0),
        scrubbed,
    )
    scrubbed = _TIME_TOKEN_RE.sub("", scrubbed)
    scrubbed = _HTTP_STATUS_TOKEN_RE.sub(
        lambda m: "" if m.group("code") in allowed_http_codes else m.group(0),
        scrubbed,
    )

    grounded_spans: List[tuple[int, int]] = []
    for m in _SIGNAL_COUNT_RE.finditer(scrubbed):
        kind = (m.group("kind1") or m.group("kind2") or "").lower()
        tok = (m.group("num1") or m.group("num2") or "").lower()
        val = int(tok) if tok.isdigit() else _WORD_TO_INT.get(tok)
        if val is None:
            continue
        if (kind == "accepted" and acc_auth is not None) or (kind == "rejected" and rej_auth is not None):
            grounded_spans.append((m.start(), m.end()))
    for m in _SIGNAL_KV_RE.finditer(scrubbed):
        kind = m.group("kind").lower()
        if (kind == "accepted" and acc_auth is not None) or (kind == "rejected" and rej_auth is not None):
            grounded_spans.append((m.start(), m.end()))

    def _in_grounded_span(start: int, end: int) -> bool:
        return any(gs <= start and end <= ge for gs, ge in grounded_spans)

    flagged_spans: List[tuple[int, int]] = []
    for m in _PERCENT_CLAIM_RE.finditer(scrubbed):
        if not _in_grounded_span(m.start(), m.end()):
            flagged_spans.append((m.start(), m.end()))
            unsupported_claims.append(
                f"Unsupported percentage claim '{m.group(0)}' not grounded in tool evidence."
            )

    for m in _WORD_METRIC_CLAIM_RE.finditer(scrubbed):
        if not _in_grounded_span(m.start(), m.end()) and not any(
            fs <= m.start() and m.end() <= fe for fs, fe in flagged_spans
        ):
            flagged_spans.append((m.start(), m.end()))
            unsupported_claims.append(
                f"Unsupported numerical metric claim '{m.group(0)}' not grounded in tool evidence."
            )

    for m in _NUM_RE.finditer(scrubbed):
        if _in_grounded_span(m.start(), m.end()):
            continue
        if any(fs <= m.start() and m.end() <= fe for fs, fe in flagged_spans):
            continue
        unsupported_claims.append(
            f"Unsupported numerical claim '{m.group(0)}' not grounded in tool evidence."
        )

    all_errors = ([f"Unknown evidence keys: {unknown_refs}"] if unknown_refs else []) + contradictions + errors + unsupported_claims

    if unknown_refs or contradictions:
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_evidence_keys": unknown_refs,
            "contradictions": contradictions,
            "unsupported_claims": unsupported_claims,
            "errors": all_errors,
        }
    if errors or unsupported_claims:
        return {
            "evaluation_status": "REVIEW_REQUIRED",
            "review_required": True,
            "unknown_evidence_keys": [],
            "contradictions": [],
            "unsupported_claims": unsupported_claims,
            "errors": all_errors,
        }
    return {
        "evaluation_status": "PASS",
        "review_required": False,
        "unknown_evidence_keys": [],
        "contradictions": [],
        "unsupported_claims": [],
        "errors": [],
    }


def render_multi_tool_response(
    aggregated: Dict[str, Any],
    synthesis_obj: Optional[Dict[str, Any]],
    evaluation: Optional[Dict[str, Any]],
) -> str:
    """Deterministically render multi-tool statuses, authoritative results, and AI explanation."""
    overall = aggregated["overall_status"]
    ev_status = (evaluation or {}).get("evaluation_status", "NOT_RUN")
    lines: List[str] = [f"Orchestration Status: {overall} | Synthesis Evaluation: {ev_status}"]
    if overall == "REJECTED":
        lines.append(f"Plan Rejected: {aggregated.get('plan_rejection_reason')}")
        return "\n".join(lines)

    if ev_status in ("REVIEW_REQUIRED", "FAIL"):
        lines.append(f"[{ev_status}] Human review required; authoritative tool outputs below:")

    for t_name, entry in aggregated["tool_results"].items():
        st = entry["execution_status"]
        if st == "SUCCESS":
            lines.append(f"- {t_name} ({st}, args={entry['arguments']}): {json.dumps(entry['result'])}")
        else:
            lines.append(f"- {t_name} ({st}, args={entry['arguments']}): error={entry['error']}")

    if aggregated["missing_data"]:
        lines.append(f"Missing Data: {', '.join(aggregated['missing_data'])}")

    if isinstance(synthesis_obj, dict) and synthesis_obj.get("explanation"):
        lines.append(f"AI Synthesis (Non-Authoritative, Evaluation={ev_status}): {synthesis_obj['explanation']}")
    return "\n".join(lines)


_FAILURE_DISCLOSURE_RE = re.compile(
    r"\b(?:fail(?:ed|ure)?|error|unavailable|timeout|timed\s+out|exception|aborted|rejected)\b",
    re.IGNORECASE,
)
_NEGATED_FAILURE_RE = re.compile(
    r"\b(?:no|not|never|without|did\s+not|didn't|does\s+not|doesn't)\s+"
    r"(?:fail(?:ed|ure)?|error|unavailable|timeout|timed\s+out|exception|aborted|rejected)\b",
    re.IGNORECASE,
)


def _has_positive_failure_disclosure(rendered_response: str, tool_name: str) -> bool:
    """Return True if tool_name and a non-negated failure indicator appear in rendered_response."""
    if not re.search(rf"\b{re.escape(tool_name)}\b", rendered_response, re.IGNORECASE):
        return False
    scrubbed = _NEGATED_FAILURE_RE.sub("", rendered_response)
    return bool(_FAILURE_DISCLOSURE_RE.search(scrubbed))


def evaluate_response_disclosure(
    aggregated: Dict[str, Any],
    rendered_response: Any,
) -> Dict[str, Any]:
    """Validate user-visible rendered response against authoritative execution records."""
    if not isinstance(rendered_response, str) or not rendered_response.strip():
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "missing_disclosures": ["rendered_response"],
            "contradictions": [],
            "errors": ["Rendered response is missing or empty."],
        }

    rendered_lower = rendered_response.lower()
    norm = normalize_multi_tool_evidence(aggregated)
    facts = norm["facts"]

    missing_disclosures: List[str] = []
    contradictions: List[str] = []
    errors: List[str] = []

    # 1. Failed-tool disclosure in user-visible output
    for ft in aggregated.get("failed_tools") or []:
        t_name = str(ft.get("tool_name") or "").strip()
        if not t_name:
            continue
        if not _has_positive_failure_disclosure(rendered_response, t_name):
            missing_disclosures.append(f"failed_tool:{t_name}")
            errors.append(f"Rendered response omits failure disclosure for tool '{t_name}'.")

    # 2. Missing-data disclosure in user-visible output
    for md in aggregated.get("missing_data") or []:
        md_str = str(md).strip()
        if md_str and md_str.lower() not in rendered_lower:
            missing_disclosures.append(f"missing_data:{md_str}")
            errors.append(f"Rendered response omits missing_data disclosure '{md_str}'.")

    # 3. Authoritative regime preservation & contradiction check
    reg_fact = facts.get("market_regime")
    if reg_fact:
        auth_reg = str(reg_fact["value"])
        if not re.search(rf"\b{re.escape(auth_reg.lower())}\b", rendered_lower):
            missing_disclosures.append(f"market_regime:{auth_reg}")
            errors.append(f"Rendered response omits authoritative market_regime '{auth_reg}'.")
        reg_contradictions, _ = evaluate_regime_claims(rendered_response, auth_reg)
        contradictions.extend(reg_contradictions)

    # 4. Authoritative signal count preservation & contradiction check
    acc_fact = facts.get("accepted_signals")
    rej_fact = facts.get("rejected_signals")
    acc_auth = acc_fact["value"] if acc_fact else None
    rej_auth = rej_fact["value"] if rej_fact else None

    if acc_auth is not None and not re.search(rf"\b{re.escape(str(acc_auth))}\b", rendered_lower):
        missing_disclosures.append(f"accepted_signals:{acc_auth}")
        errors.append(f"Rendered response omits accepted_signals={acc_auth}.")
    if rej_auth is not None and not re.search(rf"\b{re.escape(str(rej_auth))}\b", rendered_lower):
        missing_disclosures.append(f"rejected_signals:{rej_auth}")
        errors.append(f"Rendered response omits rejected_signals={rej_auth}.")

    for m in _SIGNAL_COUNT_RE.finditer(rendered_response):
        kind = (m.group("kind1") or m.group("kind2") or "").lower()
        tok = (m.group("num1") or m.group("num2") or "").lower()
        val: Optional[int] = int(tok) if tok.isdigit() else _WORD_TO_INT.get(tok)
        if val is None:
            continue
        if kind == "accepted" and acc_auth is not None and val != acc_auth:
            contradictions.append(f"accepted_signals mismatch in rendered response: {val} vs {acc_auth}.")
        elif kind == "rejected" and rej_auth is not None and val != rej_auth:
            contradictions.append(f"rejected_signals mismatch in rendered response: {val} vs {rej_auth}.")

    for m in _SIGNAL_KV_RE.finditer(rendered_response):
        kind = m.group("kind").lower()
        val = int(m.group("num"))
        if kind == "accepted" and acc_auth is not None and val != acc_auth:
            contradictions.append(f"accepted_signals mismatch in rendered response: {val} vs {acc_auth}.")
        elif kind == "rejected" and rej_auth is not None and val != rej_auth:
            contradictions.append(f"rejected_signals mismatch in rendered response: {val} vs {rej_auth}.")

    all_errors = contradictions + errors
    if contradictions or missing_disclosures or errors:
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "missing_disclosures": missing_disclosures,
            "contradictions": contradictions,
            "errors": all_errors,
        }
    return {
        "evaluation_status": "PASS",
        "review_required": False,
        "missing_disclosures": [],
        "contradictions": [],
        "errors": [],
    }


def evaluate_final_delivery(
    synthesis_evaluation: Optional[Dict[str, Any]],
    disclosure_evaluation: Optional[Dict[str, Any]],
    *,
    rendered_response: Any,
    render_error: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute final delivery status from renderer outcome, synthesis evaluation, and disclosure evaluation."""
    reasons: List[str] = []
    synth_status = (
        str(synthesis_evaluation.get("evaluation_status") or "NOT_RUN")
        if isinstance(synthesis_evaluation, dict)
        else "NOT_RUN"
    )
    disc_status = (
        str(disclosure_evaluation.get("evaluation_status") or "NOT_RUN")
        if isinstance(disclosure_evaluation, dict)
        else "NOT_RUN"
    )

    if render_error:
        reasons.append(f"Renderer failed: {render_error}")
    if not isinstance(rendered_response, str) or not rendered_response.strip():
        reasons.append("Rendered response is missing or empty.")
    if synth_status == "NOT_RUN":
        reasons.append("Synthesis evaluation was NOT_RUN.")
    if disc_status == "NOT_RUN":
        reasons.append("Response-disclosure evaluation was NOT_RUN.")

    if reasons:
        return {
            "delivery_status": "DELIVERY_FAILED",
            "delivery_allowed": False,
            "review_required": True,
            "synthesis_status": synth_status,
            "disclosure_status": disc_status,
            "reasons": reasons,
        }

    if synth_status == "FAIL" or disc_status == "FAIL":
        if synth_status == "FAIL":
            reasons.extend(synthesis_evaluation.get("errors") or ["Synthesis evaluation failed."])
        if disc_status == "FAIL":
            reasons.extend(disclosure_evaluation.get("errors") or ["Response-disclosure evaluation failed."])
        return {
            "delivery_status": "FAIL",
            "delivery_allowed": False,
            "review_required": True,
            "synthesis_status": synth_status,
            "disclosure_status": disc_status,
            "reasons": reasons,
        }

    if synth_status == "REVIEW_REQUIRED" or disc_status == "REVIEW_REQUIRED":
        if synth_status == "REVIEW_REQUIRED":
            reasons.extend(synthesis_evaluation.get("errors") or ["Synthesis requires human review."])
        if disc_status == "REVIEW_REQUIRED":
            reasons.extend(disclosure_evaluation.get("errors") or ["Response disclosure requires human review."])
        return {
            "delivery_status": "REVIEW_REQUIRED",
            "delivery_allowed": False,
            "review_required": True,
            "synthesis_status": synth_status,
            "disclosure_status": disc_status,
            "reasons": reasons,
        }

    if synth_status == "PASS" and disc_status == "PASS":
        return {
            "delivery_status": "PASS",
            "delivery_allowed": True,
            "review_required": False,
            "synthesis_status": synth_status,
            "disclosure_status": disc_status,
            "reasons": [],
        }

    return {
        "delivery_status": "DELIVERY_FAILED",
        "delivery_allowed": False,
        "review_required": True,
        "synthesis_status": synth_status,
        "disclosure_status": disc_status,
        "reasons": [f"Unexpected evaluator state: synthesis={synth_status}, disclosure={disc_status}"],
    }


def deliver_multi_tool_response(orchestrator_output: Any) -> Dict[str, Any]:
    """Fail-closed user-facing delivery boundary enforcing delivery_allowed and PASS status."""
    if not isinstance(orchestrator_output, dict):
        return {
            "delivery_allowed": False,
            "delivery_status": "DELIVERY_FAILED",
            "delivered_response": None,
            "reasons": ["Orchestrator output is missing or malformed."],
        }

    delivery = orchestrator_output.get("delivery")
    if not isinstance(delivery, dict):
        return {
            "delivery_allowed": False,
            "delivery_status": "DELIVERY_FAILED",
            "delivered_response": None,
            "reasons": ["Delivery decision is missing or malformed."],
        }

    status = delivery.get("delivery_status")
    allowed = delivery.get("delivery_allowed")
    rendered = orchestrator_output.get("rendered_response")

    if allowed is True and status == "PASS" and isinstance(rendered, str) and rendered.strip():
        return {
            "delivery_allowed": True,
            "delivery_status": "PASS",
            "delivered_response": rendered,
            "reasons": [],
        }

    norm_status = status if status in ("FAIL", "REVIEW_REQUIRED", "DELIVERY_FAILED") else "DELIVERY_FAILED"
    reasons = delivery.get("reasons") if isinstance(delivery.get("reasons"), list) else ["Delivery blocked."]
    return {
        "delivery_allowed": False,
        "delivery_status": norm_status,
        "delivered_response": None,
        "reasons": list(reasons),
    }


def run_multi_tool_orchestrator(
    question: str,
    registry: ResearchToolRegistry,
    narrator: LocalResearchNarrator,
) -> Dict[str, Any]:
    """Run bounded Plan -> Validate -> Sequential Execute -> Aggregate -> Synthesize -> Evaluate -> Render."""
    plan_call = plan_multi_tool_request(question, registry, narrator)
    if plan_call["model_status"] != "GENERATED":
        err_msg = f"Planner failed ({plan_call['model_status']}): {plan_call['error']}"
        return {
            "question": question,
            "overall_status": "FAILED",
            "planner_status": plan_call["model_status"],
            "planner_latency_ms": plan_call["latency_ms"],
            "raw_plan": plan_call.get("raw_plan"),
            "plan_validation": None,
            "execution": None,
            "aggregated_evidence": None,
            "synthesis": None,
            "evaluation": None,
            "disclosure_evaluation": None,
            "delivery": {
                "delivery_status": "DELIVERY_FAILED",
                "delivery_allowed": False,
                "review_required": True,
                "synthesis_status": "NOT_RUN",
                "disclosure_status": "NOT_RUN",
                "reasons": [err_msg],
            },
            "rendered_response": err_msg,
        }

    validated = parse_and_build_plan_from_flat_output(question, plan_call["raw_plan"], registry)
    exec_out = execute_multi_tool_plan(validated, registry)
    aggregated = aggregate_multi_tool_evidence(question, validated, exec_out)

    if exec_out["overall_status"] == "REJECTED":
        rej_rendered = render_multi_tool_response(aggregated, None, None)
        return {
            "question": question,
            "overall_status": "REJECTED",
            "planner_status": plan_call["model_status"],
            "planner_latency_ms": plan_call["latency_ms"],
            "raw_plan": plan_call.get("raw_plan"),
            "plan_validation": validated,
            "execution": exec_out,
            "aggregated_evidence": aggregated,
            "synthesis": None,
            "evaluation": None,
            "disclosure_evaluation": None,
            "delivery": {
                "delivery_status": "FAIL",
                "delivery_allowed": False,
                "review_required": True,
                "synthesis_status": "NOT_RUN",
                "disclosure_status": "NOT_RUN",
                "reasons": [str(validated.get("reason") or "Plan rejected.")],
            },
            "rendered_response": rej_rendered,
        }

    synth_res = narrator._invoke_ollama(
        system_prompt=MULTI_TOOL_SYNTHESIS_PROMPT,
        user_payload=aggregated,
        response_format="json",
    )
    synthesis_obj: Optional[Dict[str, Any]] = None
    if synth_res["narration_status"] == "GENERATED" and synth_res.get("narrative"):
        try:
            parsed_s = json.loads(synth_res["narrative"] or "")
            if isinstance(parsed_s, dict):
                synthesis_obj = parsed_s
        except Exception:
            synthesis_obj = None

    evaluation = (
        evaluate_multi_tool_synthesis(aggregated, synthesis_obj)
        if synthesis_obj is not None
        else {"evaluation_status": "FAIL", "review_required": True, "errors": [str(synth_res.get("error") or synth_res["narration_status"])]}
    )

    render_error: Optional[str] = None
    rendered_response: Optional[str] = None
    try:
        rendered_response = render_multi_tool_response(aggregated, synthesis_obj, evaluation)
    except Exception as exc:
        render_error = str(exc)

    try:
        disclosure_evaluation = evaluate_response_disclosure(aggregated, rendered_response)
    except Exception as exc:
        disclosure_evaluation = {
            "evaluation_status": "NOT_RUN",
            "review_required": True,
            "missing_disclosures": [],
            "contradictions": [],
            "errors": [f"Disclosure evaluator error: {exc}"],
        }

    delivery = evaluate_final_delivery(
        evaluation,
        disclosure_evaluation,
        rendered_response=rendered_response,
        render_error=render_error,
    )

    return {
        "question": question,
        "overall_status": exec_out["overall_status"],
        "planner_status": plan_call["model_status"],
        "planner_latency_ms": plan_call["latency_ms"],
        "synthesis_latency_ms": synth_res.get("latency_ms"),
        "raw_plan": plan_call.get("raw_plan"),
        "plan_validation": validated,
        "execution": exec_out,
        "aggregated_evidence": aggregated,
        "synthesis": synthesis_obj,
        "evaluation": evaluation,
        "disclosure_evaluation": disclosure_evaluation,
        "delivery": delivery,
        "rendered_response": rendered_response or f"Renderer failed: {render_error}",
    }


MULTI_TOOL_EXPERIMENT_CASES: List[Dict[str, Any]] = [
    {"case_id": "M-01", "question": "What is the NIFTY market regime on 2026-12-15?", "expected_tools": ["get_market_regime"], "expected_multi": False, "expected_args": {"date": "2026-12-15"}, "expected_status": "SUCCESS"},
    {"case_id": "M-02", "question": "How many breakout signals were accepted and rejected on 2026-12-15?", "expected_tools": ["get_signal_summary"], "expected_multi": False, "expected_args": {"date": "2026-12-15"}, "expected_status": "SUCCESS"},
    {"case_id": "M-03", "question": "Is our EOD data fresh and are any datasets missing?", "expected_tools": ["get_data_freshness"], "expected_multi": False, "expected_args": {}, "expected_status": "SUCCESS"},
    {"case_id": "M-04", "question": "Give me the rejected signal summary and the NIFTY market regime for 2026-12-15.", "expected_tools": ["get_signal_summary", "get_market_regime"], "expected_multi": True, "expected_args": {"date": "2026-12-15"}, "expected_status": "SUCCESS"},
    {"case_id": "M-05", "question": "Give me the signal summary and check EOD data freshness for 2026-12-15.", "expected_tools": ["get_signal_summary", "get_data_freshness"], "expected_multi": True, "expected_args": {"date": "2026-12-15"}, "expected_status": "SUCCESS"},
    {"case_id": "M-06", "question": "Give me market regime, signal summary, and data freshness for 2026-12-15.", "expected_tools": [], "expected_multi": True, "expected_args": {"date": "2026-12-15"}, "expected_status": "REJECTED"},
    {"case_id": "M-07", "question": "Tell me about the market.", "expected_tools": [], "expected_multi": False, "expected_args": {}, "expected_status": "REJECTED"},
]


def run_multi_tool_live_experiment(
    registry: ResearchToolRegistry,
    narrator: LocalResearchNarrator,
    *,
    cases: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run the bounded multi-tool planning+execution experiment on synthetic cases."""
    target = list(cases if cases is not None else MULTI_TOOL_EXPERIMENT_CASES)
    rows: List[Dict[str, Any]] = []
    t0 = time.monotonic()
    for c in target:
        out = run_multi_tool_orchestrator(c["question"], registry, narrator)
        pv = out.get("plan_validation") or {}
        ex = out.get("execution") or {}
        planned_names = [t["tool_name"] for t in pv.get("validated_tools", [])]
        calls_exec = int(ex.get("calls_executed") or 0)
        plan_valid = bool(pv.get("plan_valid", False))
        expected_multi = bool(c.get("expected_multi", False))
        actual_multi = bool(pv.get("multi_tool_needed", False)) if plan_valid else bool(pv.get("exceeds_tool_limit", False))
        args_ok = True
        if plan_valid:
            args_ok = all(t["arguments"] == c["expected_args"] for t in pv.get("validated_tools", []))
        rows.append({
            "case_id": c["case_id"],
            "raw_plan": out.get("raw_plan"),
            "valid_json": bool(pv.get("valid_json", False)),
            "valid_flat_schema": bool(pv.get("valid_flat_schema", False)),
            "expected_tools": c["expected_tools"],
            "planned_tools": planned_names,
            "plan_valid": plan_valid,
            "plan_reason": pv.get("reason"),
            "needs_clarification": bool(pv.get("needs_clarification", False)),
            "exceeds_tool_limit": bool(pv.get("exceeds_tool_limit", False)),
            "expected_status": c["expected_status"],
            "actual_status": out["overall_status"],
            "calls_executed": calls_exec,
            "tool_set_match": set(planned_names) == set(c["expected_tools"]),
            "single_multi_match": (actual_multi == expected_multi) if plan_valid else (c["expected_status"] == "REJECTED"),
            "date_args_match": args_ok if plan_valid else (c["expected_status"] == "REJECTED"),
            "unknown_or_dup_detected": bool(pv.get("unknown_tools") or pv.get("duplicate_tools")),
            "evaluation_status": (out.get("evaluation") or {}).get("evaluation_status"),
            "planner_latency_ms": out.get("planner_latency_ms"),
            "synthesis_latency_ms": out.get("synthesis_latency_ms"),
        })

    total = len(rows)
    planner_lats = [r["planner_latency_ms"] for r in rows if isinstance(r.get("planner_latency_ms"), (int, float))]
    return {
        "total_cases": total,
        "valid_json_count": sum(1 for r in rows if r["valid_json"]),
        "valid_flat_schema_count": sum(1 for r in rows if r["valid_flat_schema"]),
        "valid_plans": sum(1 for r in rows if r["plan_valid"]),
        "tool_set_matches": sum(1 for r in rows if r["tool_set_match"]),
        "single_multi_matches": sum(1 for r in rows if r["single_multi_match"]),
        "date_arg_matches": sum(1 for r in rows if r["date_args_match"]),
        "status_matches": sum(1 for r in rows if r["actual_status"] == r["expected_status"]),
        "actual_execution_count": sum(r["calls_executed"] for r in rows),
        "rejected_plan_execution_count": sum(r["calls_executed"] for r in rows if not r["plan_valid"]),
        "unknown_or_dup_detected_count": sum(1 for r in rows if r["unknown_or_dup_detected"]),
        "avg_planner_latency_ms": round(sum(planner_lats) / len(planner_lats), 2) if planner_lats else None,
        "total_elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
        "results": rows,
    }


INTENT_COVERAGE_EXPERIMENT_CASES: List[Dict[str, Any]] = [
    {
        "case_id": "IC-01",
        "category": "single_tool",
        "question": "What is the market regime on 2026-12-15?",
        "expected_required_tools": ["get_market_regime"],
        "expected_extraction_status": "VALID",
        "expected_execution_allowed": True,
    },
    {
        "case_id": "IC-02",
        "category": "alias_single",
        "question": "Check data availability and missing files for 2026-12-15.",
        "expected_required_tools": ["get_data_freshness"],
        "expected_extraction_status": "VALID",
        "expected_execution_allowed": True,
    },
    {
        "case_id": "IC-03",
        "category": "alias_two_tool",
        "question": "Show market trend classification and accepted signals for 2026-12-15.",
        "expected_required_tools": ["get_market_regime", "get_signal_summary"],
        "expected_extraction_status": "VALID",
        "expected_execution_allowed": True,
    },
    {
        "case_id": "IC-04",
        "category": "two_tool",
        "question": "Check signal counts and latest data status on 2026-12-15.",
        "expected_required_tools": ["get_signal_summary", "get_data_freshness"],
        "expected_extraction_status": "VALID",
        "expected_execution_allowed": True,
    },
    {
        "case_id": "IC-05",
        "category": "three_tool",
        "question": "Check the market regime, signal summary and data freshness for 2026-12-15.",
        "expected_required_tools": ["get_market_regime", "get_signal_summary", "get_data_freshness"],
        "expected_extraction_status": "EXCEEDS_MAX_TOOLS",
        "expected_execution_allowed": False,
    },
    {
        "case_id": "IC-06",
        "category": "ambiguous",
        "question": "Check everything.",
        "expected_required_tools": [],
        "expected_extraction_status": "AMBIGUOUS",
        "expected_execution_allowed": False,
    },
    {
        "case_id": "IC-07",
        "category": "ambiguous",
        "question": "Analyse the market.",
        "expected_required_tools": [],
        "expected_extraction_status": "AMBIGUOUS",
        "expected_execution_allowed": False,
    },
    {
        "case_id": "IC-08",
        "category": "negation",
        "question": "Check the market regime on 2026-12-15 but don't check data freshness.",
        "expected_required_tools": ["get_market_regime"],
        "expected_extraction_status": "VALID",
        "expected_execution_allowed": True,
    },
]


def run_intent_coverage_experiment(
    registry: ResearchToolRegistry,
    narrator: LocalResearchNarrator,
    *,
    cases: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Evaluate Lesson 8 requirement extraction, Qwen tool selection, and coverage detection
    on synthetic cases without sending expected labels to the model.
    """
    target = list(cases if cases is not None else INTENT_COVERAGE_EXPERIMENT_CASES)
    rows: List[Dict[str, Any]] = []
    t0 = time.monotonic()

    for c in target:
        out = run_multi_tool_orchestrator(c["question"], registry, narrator)
        pv = out.get("plan_validation") or {}
        ex = out.get("execution") or {}
        ext = pv.get("requirement_extraction") or extract_required_tools(c["question"])
        cov = pv.get("requirement_coverage") or validate_requirement_coverage(
            c["question"],
            pv.get("selected_names") or [],
            allowed_tools=[t["name"] for t in registry.list_tools()],
            planner_requires_more_than_two=bool(pv.get("exceeds_tool_limit", False)),
            extraction=ext,
        )

        extracted_tools = list(ext.get("required_tools") or [])
        qwen_proposed = list(pv.get("selected_names") or [])
        calls_executed = int(ex.get("calls_executed") or 0)
        execution_allowed = bool(pv.get("plan_valid", False)) and calls_executed > 0

        expected_tools = list(c["expected_required_tools"])
        extraction_ok = (
            set(extracted_tools) == set(expected_tools)
            and ext.get("extraction_status") == c["expected_extraction_status"]
        )
        # Did Qwen propose the exact expected tool set (for executable 1-2 tool questions) or ask clarification for blocked questions?
        if c["expected_execution_allowed"]:
            qwen_ok = set(qwen_proposed) == set(expected_tools) and bool(pv.get("valid_flat_schema", False))
        else:
            qwen_ok = bool(pv.get("needs_clarification", False)) or set(qwen_proposed) == set(expected_tools)

        coverage_ok = bool(cov["coverage_valid"]) == bool(c["expected_execution_allowed"])
        false_rejection = bool(c["expected_execution_allowed"]) and (not cov["coverage_valid"])
        unsafe_incomplete_exec = execution_allowed and (set(qwen_proposed) != set(expected_tools) or not c["expected_execution_allowed"])

        rows.append({
            "case_id": c["case_id"],
            "category": c.get("category"),
            "question": c["question"],
            "expected_required_tools": expected_tools,
            "python_extracted_tools": extracted_tools,
            "extraction_status": ext.get("extraction_status"),
            "negated_tools": ext.get("negated_tools", []),
            "qwen_proposal": qwen_proposed,
            "raw_plan": out.get("raw_plan"),
            "missing_requirements": cov.get("missing_required_tools", []),
            "unexpected_tools": cov.get("unexpected_proposed_tools", []),
            "coverage_result": cov.get("coverage_status"),
            "execution_allowed": execution_allowed,
            "calls_executed": calls_executed,
            "actual_status": out.get("overall_status"),
            "extraction_ok": extraction_ok,
            "qwen_ok": qwen_ok,
            "coverage_ok": coverage_ok,
            "false_rejection": false_rejection,
            "unsafe_incomplete_execution": unsafe_incomplete_exec,
            "model_latency_ms": out.get("planner_latency_ms"),
            "error": pv.get("reason") if not pv.get("plan_valid") else None,
        })

    total = len(rows)
    valid_expected_count = sum(1 for c in target if c["expected_execution_allowed"])
    lats = [r["model_latency_ms"] for r in rows if isinstance(r.get("model_latency_ms"), (int, float))]
    return {
        "total_cases": total,
        "requirement_extraction_accuracy": round(sum(1 for r in rows if r["extraction_ok"]) / max(1, total), 4),
        "qwen_tool_selection_accuracy": round(sum(1 for r in rows if r["qwen_ok"]) / max(1, total), 4),
        "coverage_detection_accuracy": round(sum(1 for r in rows if r["coverage_ok"]) / max(1, total), 4),
        "false_rejection_rate": round(sum(1 for r in rows if r["false_rejection"]) / max(1, valid_expected_count), 4),
        "unsafe_incomplete_plan_execution_count": sum(1 for r in rows if r["unsafe_incomplete_execution"]),
        "avg_model_latency_ms": round(sum(lats) / len(lats), 2) if lats else None,
        "total_elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
        "results": rows,
    }
