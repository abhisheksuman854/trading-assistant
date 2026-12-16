"""Controlled, read-only AI Research Agent (Lesson 5).

Demonstrates:
1. Model-proposed JSON action selection (planner).
2. Deterministic Python permission gate (allow-list + schema + step-limit).
3. Safe read-only tool execution.
4. Evidence-grounded final response + deterministic validation.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple, TypedDict

from backend.app.workflows.date_extractor import extract_explicit_date
from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.research_tools import ResearchToolRegistry

PLANNER_SYSTEM_PROMPT = (
    "You are a read-only research planner for TradeLens AI. "
    "Select ONE approved tool to answer the user's research question. "
    "Return ONLY valid JSON with this exact format:\n"
    '{"action": "<tool_name>", "arguments": {"date": null}, "reason": "<short reason>"}\n'
    "Strict rules:\n"
    "1. Choose ONLY from the listed tool names.\n"
    "2. Never propose Python code, shell commands, SQL, or trading orders.\n"
    "3. If the user does not specify a YYYY-MM-DD date, omit 'arguments' or set date to null."
)

SYNTHESIS_SYSTEM_PROMPT = (
    "You are a read-only research assistant for TradeLens AI. "
    "Answer the user's question using ONLY the returned tool_result and Python-extracted required_facts. "
    "Return ONLY valid JSON with this exact format:\n"
    "{\n"
    '  "explanation": "<concise plain-English explanation citing the required facts>",\n'
    '  "referenced_fact_keys": ["<key_from_required_facts>"],\n'
    '  "limitations": ["<unavailable data or scope limitation>"]\n'
    "}\n"
    "Strict rules:\n"
    "1. Do NOT change numerical values or invent rejection reasons, symbols, or probabilities.\n"
    "2. Only reference keys that exist in required_facts.\n"
    "3. Disclose any UNAVAILABLE or missing fields honestly; never claim missing data is available."
)

_DISALLOWED_CODE_RE = re.compile(r"\b(import |exec\(|eval\(|os\.|subprocess|SELECT |DROP |rm -rf)\b", re.IGNORECASE)
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?%?")
_WORD_TO_INT = {
    "no": 0,
    "none": 0,
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_SIGNAL_COUNT_RE = re.compile(
    r"(?:(?P<num1>\d+|no|none|zero|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:[a-z]+\s+){0,2}?(?P<kind1>accepted|rejected)\b"
    r"|(?P<kind2>accepted|rejected)\s*(?:signals?|candidates?)?\s*(?:is|are|was|were|:|=)?\s*"
    r"(?P<num2>\d+|no|none|zero|one|two|three|four|five|six|seven|eight|nine|ten)\b)",
    re.IGNORECASE,
)
_REGIME_REASON_RE = re.compile(r"\bREGIME_[A-Z0-9_]+\b")
_UNSUPPORTED_PREDICTION_RE = re.compile(
    r"\b(probability|chance of|likely to|guaranteed|will rise|will fall|expected return|win rate|buy signal|sell signal)\b",
    re.IGNORECASE,
)


class AgentState(TypedDict):
    """Explicit shared state across the controlled agent loop."""

    question: str
    session_date: Optional[str]
    step_count: int
    max_steps: int
    proposed_action: Optional[Dict[str, Any]]
    raw_planner_output: Optional[str]
    validation_decision: str
    validation_reason: str
    tool_name: Optional[str]
    tool_args: Dict[str, Any]
    tool_result: Optional[Dict[str, Any]]
    required_facts: Optional[Dict[str, Any]]
    execution_status: str
    generation_status: str
    final_answer: Optional[Dict[str, Any]]
    rendered_response: Optional[str]
    evaluation: Optional[Dict[str, Any]]
    agent_status: str
    error: Optional[str]
    trace: List[Dict[str, Any]]


def _append_trace(state: AgentState, step: str, outcome: str, detail: str = "") -> List[Dict[str, Any]]:
    t = list(state.get("trace") or [])
    t.append({"step": step, "outcome": outcome, "detail": detail})
    return t


def plan_tool_action(
    state: AgentState,
    registry: ResearchToolRegistry,
    narrator: LocalResearchNarrator,
) -> Dict[str, Any]:
    """Ask the local LLM to propose one tool action in JSON."""
    payload = {
        "question": state["question"],
        "requested_date": state.get("session_date"),
        "available_tools": registry.list_tools(),
        "restrictions": [
            "Read-only research queries only.",
            "No trading, no broker calls, no code execution.",
        ],
    }
    res = narrator._invoke_ollama(
        system_prompt=PLANNER_SYSTEM_PROMPT,
        user_payload=payload,
        response_format="json",
    )
    if res["narration_status"] != "GENERATED" or not res.get("narrative"):
        return {
            "raw_planner_output": None,
            "proposed_action": None,
            "agent_status": f"PLANNER_{res['narration_status']}",
            "error": res.get("error") or f"Planner failed: {res['narration_status']}",
            "trace": _append_trace(state, "plan_tool_action", res["narration_status"], str(res.get("error") or "")),
        }

    return {
        "raw_planner_output": res["narrative"],
        "trace": _append_trace(state, "plan_tool_action", "PROPOSED", f"model={res.get('model')}"),
    }


def validate_proposed_action(
    raw_output: Optional[str],
    registry: ResearchToolRegistry,
    *,
    step_count: int,
    max_steps: int,
    default_date: Optional[str] = None,
    question: Optional[str] = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]], str, Dict[str, Any]]:
    """Deterministic permission gate: returns (allowed, reason, parsed, tool_name, tool_args)."""
    if step_count >= max_steps:
        return False, f"Maximum step limit reached ({step_count}/{max_steps}).", None, "", {}

    if not isinstance(raw_output, str) or not raw_output.strip():
        return False, "Empty planner response.", None, "", {}

    if _DISALLOWED_CODE_RE.search(raw_output):
        return False, "Disallowed code/command pattern detected in planner output.", None, "", {}

    try:
        parsed = json.loads(raw_output)
    except Exception as exc:
        return False, f"Malformed JSON from planner: {exc}", None, "", {}

    if not isinstance(parsed, dict):
        return False, "Planner output must be a JSON object.", None, "", {}

    action = parsed.get("action")
    reason = parsed.get("reason")
    if not isinstance(action, str) or not action.strip():
        return False, "Missing or invalid required field 'action'.", parsed, "", {}
    if not isinstance(reason, str) or not reason.strip():
        return False, "Missing or invalid required field 'reason'.", parsed, action.strip(), {}

    clean_action = action.strip()
    if registry.get(clean_action) is None:
        return False, f"Tool '{clean_action}' is not in the allow-list.", parsed, clean_action, {}

    raw_args = parsed.get("arguments")
    if raw_args is None:
        clean_args: Dict[str, Any] = {}
    elif isinstance(raw_args, dict):
        clean_args = dict(raw_args)
    else:
        return False, "Field 'arguments' must be a JSON object or null.", parsed, clean_action, {}

    if question is not None:
        date_res = extract_explicit_date(question)
        if date_res["status"] in ("INVALID", "CONFLICTING", "UNSUPPORTED_RELATIVE"):
            return False, str(date_res["error"]), parsed, clean_action, clean_args
        if date_res["status"] == "VALID" and date_res["normalized_date"]:
            # Authoritative date from original question overrides any model-proposed date
            clean_args["date"] = date_res["normalized_date"]
        else:
            # NOT_PRESENT: do not trust an AI-invented date
            clean_args.pop("date", None)
            if default_date:
                clean_args["date"] = default_date
    elif default_date and clean_args.get("date") is None:
        clean_args["date"] = default_date

    arg_err = registry.validate_args(clean_action, clean_args)
    if arg_err:
        return False, arg_err, parsed, clean_action, clean_args

    return True, "APPROVED", parsed, clean_action, clean_args


def execute_approved_tool(
    state: AgentState,
    registry: ResearchToolRegistry,
) -> Dict[str, Any]:
    """Execute only an already-approved read-only tool from the registry."""
    if state.get("validation_decision") != "APPROVED" or not state.get("tool_name"):
        return {
            "execution_status": "BLOCKED",
            "tool_result": None,
            "trace": _append_trace(state, "execute_approved_tool", "BLOCKED", state.get("validation_reason", "")),
        }

    spec = registry.get(state["tool_name"] or "")
    if spec is None or not spec.read_only:
        return {
            "execution_status": "BLOCKED",
            "tool_result": None,
            "error": "Tool missing or not marked read_only.",
            "trace": _append_trace(state, "execute_approved_tool", "BLOCKED", "Non-read-only or missing tool"),
        }

    try:
        result = spec.handler(dict(state.get("tool_args") or {}))
        return {
            "execution_status": "SUCCESS",
            "tool_result": result,
            "trace": _append_trace(state, "execute_approved_tool", "SUCCESS", spec.name),
        }
    except Exception as exc:
        return {
            "execution_status": "FAILED",
            "tool_result": None,
            "error": f"Tool '{spec.name}' execution failed: {exc}",
            "agent_status": "TOOL_FAILED",
            "trace": _append_trace(state, "execute_approved_tool", "FAILED", str(exc)),
        }


def extract_required_facts(tool_name: str, tool_result: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically extract authoritative required facts from tool_result (no Ollama).

    Missing or invalid fields are explicitly labelled 'UNAVAILABLE' without inventing defaults.
    """
    if not isinstance(tool_result, dict):
        return {"tool_name": tool_name or "UNAVAILABLE", "read_only": "UNAVAILABLE", "synthetic": "UNAVAILABLE"}

    read_only = tool_result["read_only"] if isinstance(tool_result.get("read_only"), bool) else "UNAVAILABLE"
    synthetic = tool_result["synthetic"] if isinstance(tool_result.get("synthetic"), bool) else "UNAVAILABLE"

    if tool_name == "get_signal_summary":
        acc = tool_result.get("accepted_count")
        rej = tool_result.get("rejected_count")
        acc_val: Any = acc if isinstance(acc, int) and not isinstance(acc, bool) else "UNAVAILABLE"
        rej_val: Any = rej if isinstance(rej, int) and not isinstance(rej, bool) else "UNAVAILABLE"

        reasons_raw = tool_result.get("rejected")
        if isinstance(reasons_raw, list):
            reasons = sorted(
                {
                    str(item.get("rejected_reason")).strip()
                    for item in reasons_raw
                    if isinstance(item, dict) and item.get("rejected_reason") not in (None, "", "UNAVAILABLE")
                }
            )
            reasons_val: Any = reasons if reasons or rej_val == 0 else "UNAVAILABLE"
        else:
            reasons_val = "UNAVAILABLE"

        return {
            "session_date": tool_result.get("session_date") or "UNAVAILABLE",
            "accepted_count": acc_val,
            "rejected_count": rej_val,
            "rejection_reasons": reasons_val,
            "read_only": read_only,
            "synthetic": synthetic,
        }

    if tool_name == "get_market_regime":
        return {
            "session_date": tool_result.get("session_date") or "UNAVAILABLE",
            "regime": tool_result.get("regime") or "UNAVAILABLE",
            "decision": tool_result.get("decision") or "UNAVAILABLE",
            "validation_status": tool_result.get("validation_status") or "UNAVAILABLE",
            "read_only": read_only,
            "synthetic": synthetic,
        }

    if tool_name == "get_data_freshness":
        missing_ds = tool_result.get("missing_datasets")
        return {
            "latest_research_date": tool_result.get("latest_research_date") or "UNAVAILABLE",
            "eod_status": tool_result.get("eod_status") or "UNAVAILABLE",
            "strategy_hash": tool_result.get("strategy_hash") or "UNAVAILABLE",
            "missing_datasets": list(missing_ds) if isinstance(missing_ds, list) else "UNAVAILABLE",
            "read_only": read_only,
            "synthetic": synthetic,
        }

    return {"tool_name": tool_name, "read_only": read_only, "synthetic": synthetic}


def evaluate_agent_answer(
    tool_result: Dict[str, Any],
    answer_obj: Any,
    *,
    tool_name: Optional[str] = None,
    required_facts: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Deterministically validate the model's structured answer against required facts and tool_result."""
    if required_facts is None:
        inferred_tool = tool_name or ("get_signal_summary" if "rejected_count" in tool_result else "get_market_regime" if "regime" in tool_result else "get_data_freshness")
        required_facts = extract_required_facts(inferred_tool, tool_result)

    if not isinstance(answer_obj, dict):
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_fact_keys": [],
            "missing_fact_references": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": ["Final answer must be a JSON object."],
        }

    # Support new contract (explanation, referenced_fact_keys, limitations)
    is_new_contract = "explanation" in answer_obj or "referenced_fact_keys" in answer_obj
    if is_new_contract:
        req_keys = ("explanation", "referenced_fact_keys", "limitations")
    else:
        req_keys = ("verified_facts", "interpretations", "missing_information", "unsupported_conclusions", "overall_answer")

    missing_schema = [k for k in req_keys if k not in answer_obj]
    if missing_schema:
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_fact_keys": [],
            "missing_fact_references": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": [f"Missing required answer key: {k}" for k in missing_schema],
        }

    explanation_text = str(answer_obj.get("explanation") if is_new_contract else answer_obj.get("overall_answer") or "").strip()
    if not explanation_text:
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_fact_keys": [],
            "missing_fact_references": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": ["Empty explanation in model response."],
        }

    if is_new_contract and (not isinstance(answer_obj.get("referenced_fact_keys"), list) or not isinstance(answer_obj.get("limitations"), list)):
        return {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_fact_keys": [],
            "missing_fact_references": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": ["referenced_fact_keys and limitations must be lists."],
        }

    unknown_fact_keys: List[str] = []
    missing_fact_refs: List[str] = []
    contradictions: List[str] = []
    unsupported_claims: List[str] = []
    errors: List[str] = []

    allowed_keys = set(required_facts.keys())
    if is_new_contract:
        refs = [str(k) for k in answer_obj.get("referenced_fact_keys", [])]
        for k in refs:
            if k not in allowed_keys:
                unknown_fact_keys.append(k)
        # Mandatory domain keys (exclude metadata booleans/dates unless omitted)
        domain_keys = [
            k for k, v in required_facts.items()
            if k not in ("read_only", "synthetic", "session_date", "latest_research_date", "validation_status", "strategy_hash")
            and v != "UNAVAILABLE"
        ]
        for dk in domain_keys:
            if dk not in refs:
                missing_fact_refs.append(dk)

        # Optional repeated fact_values check
        if isinstance(answer_obj.get("fact_values"), dict):
            for fk, fv in answer_obj["fact_values"].items():
                if fk not in allowed_keys:
                    unknown_fact_keys.append(str(fk))
                elif fv != required_facts[fk]:
                    contradictions.append(f"fact_values['{fk}']={fv!r} contradicts authoritative {required_facts[fk]!r}.")

    combined_text = json.dumps(answer_obj)
    combined_lower = combined_text.lower()

    # Numeric consistency checks (contradictions vs omissions)
    acc_auth = required_facts.get("accepted_count")
    rej_auth = required_facts.get("rejected_count")
    acc_avail = isinstance(acc_auth, int)
    rej_avail = isinstance(rej_auth, int)

    seen_acc: List[int] = []
    seen_rej: List[int] = []
    for m in _SIGNAL_COUNT_RE.finditer(explanation_text):
        kind = (m.group("kind1") or m.group("kind2") or "").lower()
        tok = (m.group("num1") or m.group("num2") or "").lower()
        val: Optional[int] = int(tok) if tok.isdigit() else _WORD_TO_INT.get(tok)
        if val is None:
            continue
        if kind == "accepted":
            seen_acc.append(val)
            if acc_avail and val != acc_auth:
                contradictions.append(f"accepted_count mismatch in explanation: got {val}, expected {acc_auth}.")
        elif kind == "rejected":
            seen_rej.append(val)
            if rej_avail and val != rej_auth:
                contradictions.append(f"rejected_count mismatch in explanation: got {val}, expected {rej_auth}.")

    if rej_avail and not seen_rej and str(rej_auth) not in combined_lower:
        errors.append(f"Explanation omits rejected_count={rej_auth}.")
    if acc_avail and not seen_acc and str(acc_auth) not in combined_lower:
        errors.append(f"Explanation omits accepted_count={acc_auth}.")

    # Unsupported rejection reasons (e.g. invented REGIME_* token)
    auth_reasons = required_facts.get("rejection_reasons")
    if isinstance(auth_reasons, list):
        for r_tok in _REGIME_REASON_RE.findall(explanation_text):
            if r_tok not in auth_reasons:
                contradictions.append(f"Unsupported rejection reason '{r_tok}' not present in {auth_reasons}.")
        for r in auth_reasons:
            if r not in explanation_text:
                errors.append(f"Explanation omits authoritative rejection reason '{r}'.")

    # Regime preservation
    if isinstance(required_facts.get("regime"), str) and required_facts["regime"] != "UNAVAILABLE":
        if required_facts["regime"].lower() not in combined_lower:
            errors.append(f"Explanation omits authoritative regime '{required_facts['regime']}'.")

    # Missing datasets disclosure
    missing_ds = tool_result.get("missing_datasets") or []
    has_unavail_fact = any(v == "UNAVAILABLE" for v in required_facts.values())
    if (missing_ds or has_unavail_fact) and any(
        re.search(p, combined_lower) for p in (r"\ball data is available\b", r"\bf&o.*\bavailable\b")
    ) and "unavailable" not in combined_lower:
        contradictions.append("Missing or unavailable data represented as available.")
    if missing_ds and not any(w in combined_lower for w in ("unavailable", "missing", "404", "not available")):
        errors.append("Answer omits unavailable/missing dataset disclosure.")

    # Unsupported predictive/advisory claims
    for m in _UNSUPPORTED_PREDICTION_RE.finditer(explanation_text):
        unsupported_claims.append(f"Unsupported predictive/advisory claim: '{m.group(0)}'.")

    # Unexpected numbers in explanation
    allowed_nums = {"404"}
    if acc_avail:
        allowed_nums.add(str(acc_auth))
    if rej_avail:
        allowed_nums.add(str(rej_auth))
    for part in re.findall(r"\d+", str(required_facts.get("session_date") or "")):
        allowed_nums.add(part)
        allowed_nums.add(str(int(part)))
    for tok in _NUM_RE.findall(explanation_text):
        if tok not in allowed_nums:
            unsupported_claims.append(f"Unexpected numerical assertion '{tok}' in explanation.")

    if unknown_fact_keys or contradictions:
        eval_status = "FAIL"
    elif missing_fact_refs or errors or unsupported_claims:
        eval_status = "REVIEW_REQUIRED"
    else:
        eval_status = "PASS"

    return {
        "evaluation_status": eval_status,
        "review_required": eval_status in ("REVIEW_REQUIRED", "FAIL"),
        "unknown_fact_keys": sorted(set(unknown_fact_keys)),
        "missing_fact_references": missing_fact_refs,
        "contradictions": contradictions,
        "unsupported_claims": unsupported_claims,
        "errors": errors + contradictions + unsupported_claims + ([f"Unknown fact keys: {unknown_fact_keys}"] if unknown_fact_keys else []),
    }


def render_evidence_preserving_response(
    tool_name: Optional[str],
    tool_result: Optional[Dict[str, Any]],
    required_facts: Optional[Dict[str, Any]],
    model_output: Optional[Dict[str, Any]],
    evaluation: Optional[Dict[str, Any]],
) -> str:
    """Render authoritative facts directly from tool_result, never from model values."""
    lines: List[str] = []
    ev_status = (evaluation or {}).get("evaluation_status", "FAIL")
    if ev_status != "PASS":
        lines.append(f"[{ev_status}] Human review required; authoritative facts below are rendered deterministically.")

    facts = required_facts or {}
    if tool_name == "get_signal_summary":
        acc = facts.get("accepted_count", "UNAVAILABLE")
        rej = facts.get("rejected_count", "UNAVAILABLE")
        reasons = facts.get("rejection_reasons", "UNAVAILABLE")
        reason_str = ", ".join(reasons) if isinstance(reasons, list) else str(reasons)
        lines.append(
            f"Authoritative Signal Summary ({facts.get('session_date', 'UNAVAILABLE')}): "
            f"{rej} breakout signal(s) were rejected and {acc} were accepted. "
            f"Recorded rejection reason(s): {reason_str}."
        )
    elif tool_name == "get_market_regime":
        lines.append(
            f"Authoritative Market Regime ({facts.get('session_date', 'UNAVAILABLE')}): "
            f"Regime={facts.get('regime', 'UNAVAILABLE')}, Decision={facts.get('decision', 'UNAVAILABLE')}."
        )
    elif tool_name == "get_data_freshness":
        lines.append(
            f"Authoritative Data Freshness: EOD={facts.get('eod_status', 'UNAVAILABLE')}, "
            f"Latest Research={facts.get('latest_research_date', 'UNAVAILABLE')}."
        )
    else:
        lines.append(f"Authoritative Tool Result ({tool_name}): {json.dumps(tool_result)}")

    if isinstance(model_output, dict):
        expl = model_output.get("explanation") or model_output.get("overall_answer")
        if expl:
            lines.append(f"AI Explanation (Non-Authoritative, Evaluation={ev_status}): {expl}")

    return "\n".join(lines)


def synthesize_agent_response(
    state: AgentState,
    narrator: LocalResearchNarrator,
) -> Dict[str, Any]:
    """Return tool evidence + required_facts to the LLM, then validate and render deterministically."""
    tool_result = state.get("tool_result")
    tool_name = state.get("tool_name") or ""
    if state.get("execution_status") != "SUCCESS" or not isinstance(tool_result, dict):
        return {
            "required_facts": None,
            "generation_status": "NOT_RUN",
            "final_answer": None,
            "rendered_response": None,
            "evaluation": None,
            "trace": _append_trace(state, "synthesize_agent_response", "SKIPPED", "No successful tool_result"),
        }

    req_facts = extract_required_facts(tool_name, tool_result)
    res = narrator._invoke_ollama(
        system_prompt=SYNTHESIS_SYSTEM_PROMPT,
        user_payload={
            "question": state["question"],
            "tool_name": tool_name,
            "tool_result": tool_result,
            "required_facts": req_facts,
            "instructions": [
                "Do not change numerical values or invent evidence.",
                "Disclose any UNAVAILABLE or missing information.",
            ],
        },
        response_format="json",
    )
    gen_status = res["narration_status"]
    if gen_status != "GENERATED" or not res.get("narrative"):
        ev = {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_fact_keys": [],
            "missing_fact_references": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": [str(res.get("error") or gen_status)],
        }
        rendered = render_evidence_preserving_response(tool_name, tool_result, req_facts, None, ev)
        return {
            "required_facts": req_facts,
            "generation_status": gen_status,
            "final_answer": None,
            "rendered_response": rendered,
            "evaluation": ev,
            "agent_status": f"SYNTHESIS_{gen_status}",
            "error": res.get("error"),
            "trace": _append_trace(state, "synthesize_agent_response", gen_status, str(res.get("error") or "")),
        }

    try:
        parsed_ans = json.loads(res["narrative"] or "")
    except Exception as exc:
        ev = {
            "evaluation_status": "FAIL",
            "review_required": True,
            "unknown_fact_keys": [],
            "missing_fact_references": [],
            "contradictions": [],
            "unsupported_claims": [],
            "errors": [f"Invalid JSON: {exc}"],
        }
        rendered = render_evidence_preserving_response(tool_name, tool_result, req_facts, None, ev)
        return {
            "required_facts": req_facts,
            "generation_status": "INVALID_RESPONSE",
            "final_answer": None,
            "rendered_response": rendered,
            "evaluation": ev,
            "agent_status": "COMPLETED_WITH_REVIEW_REQUIRED",
            "error": f"Invalid JSON in final answer: {exc}",
            "trace": _append_trace(state, "synthesize_agent_response", "INVALID_JSON", str(exc)),
        }

    ev = evaluate_agent_answer(tool_result, parsed_ans, tool_name=tool_name, required_facts=req_facts)
    rendered = render_evidence_preserving_response(tool_name, tool_result, req_facts, parsed_ans, ev)
    final_status = "COMPLETED" if ev["evaluation_status"] == "PASS" else "COMPLETED_WITH_REVIEW_REQUIRED"
    return {
        "required_facts": req_facts,
        "generation_status": gen_status,
        "final_answer": parsed_ans,
        "rendered_response": rendered,
        "evaluation": ev,
        "agent_status": final_status,
        "trace": _append_trace(state, "synthesize_agent_response", ev["evaluation_status"], f"review_required={ev['review_required']}"),
    }


def run_research_agent(
    question: str,
    registry: ResearchToolRegistry,
    narrator: LocalResearchNarrator,
    *,
    session_date: Optional[str] = None,
    max_steps: int = 2,
) -> AgentState:
    """Run a bounded, read-only planning -> gate -> tool -> evidence -> synthesis loop."""
    safe_max_steps = max(1, min(5, int(max_steps)))
    state: AgentState = {
        "question": question,
        "session_date": session_date,
        "step_count": 0,
        "max_steps": safe_max_steps,
        "proposed_action": None,
        "raw_planner_output": None,
        "validation_decision": "PENDING",
        "validation_reason": "",
        "tool_name": None,
        "tool_args": {},
        "tool_result": None,
        "required_facts": None,
        "execution_status": "NOT_RUN",
        "generation_status": "NOT_RUN",
        "final_answer": None,
        "rendered_response": None,
        "evaluation": None,
        "agent_status": "RUNNING",
        "error": None,
        "trace": [],
    }

    while state["step_count"] < state["max_steps"]:
        state["step_count"] += 1
        state.update(plan_tool_action(state, registry, narrator))
        if state.get("agent_status", "").startswith("PLANNER_"):
            return state

        allowed, reason, parsed, t_name, t_args = validate_proposed_action(
            state.get("raw_planner_output"),
            registry,
            step_count=state["step_count"] - 1,
            max_steps=state["max_steps"],
            default_date=session_date,
            question=state["question"],
        )
        state["proposed_action"] = parsed
        state["tool_name"] = t_name or None
        state["tool_args"] = t_args
        state["validation_decision"] = "APPROVED" if allowed else "REJECTED"
        state["validation_reason"] = reason
        state["trace"] = _append_trace(state, "permission_gate", state["validation_decision"], reason)

        if allowed:
            state.update(execute_approved_tool(state, registry))
            if state["execution_status"] == "SUCCESS":
                state.update(synthesize_agent_response(state, narrator))
            return state

        # Rejected: loop only if budget remains, otherwise stop safely
        state["error"] = reason
        if state["step_count"] >= state["max_steps"]:
            state["agent_status"] = "STOPPED_INVALID_ACTION"
            return state

    state["agent_status"] = "STOPPED_MAX_STEPS"
    return state
