"""Lesson 8: Deterministic Intent Requirement Extraction & Coverage Validation.

Extracts supported research capability requirements from a user's question using
a bounded, transparent phrase vocabulary (aligned strictly to ResearchToolRegistry),
handles explicit and ambiguous negation/ambiguity safely without guessing, and
validates that Qwen's proposed tool plan completely covers Python's extracted
requirements BEFORE any tool executes.

This module is deterministic and domain-bounded — it does NOT claim unrestricted
general-purpose natural-language understanding.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, TypedDict

from backend.app.workflows.date_extractor import extract_explicit_date

SUPPORTED_CAPABILITY_TOOLS: Tuple[str, ...] = (
    "get_market_regime",
    "get_signal_summary",
    "get_data_freshness",
)

# Controlled, ordered phrase vocabulary derived from ResearchToolRegistry descriptions.
# Longer phrases are listed before shorter forms within each tool for clean longest-match spans.
CAPABILITY_VOCABULARY: Dict[str, Tuple[str, ...]] = {
    "get_market_regime": (
        "market trend classification",
        "market classification",
        "nifty market regime",
        "market condition",
        "market regime",
        "overall trading decision",
        "trading decision",
        "trade decision",
        "trade or no trade",
        "no trade",
        "uptrend",
        "sideways",
        "downtrend",
        "regime",
    ),
    "get_signal_summary": (
        "rejected signal summary",
        "breakout signal counts",
        "accepted breakout signals",
        "rejected breakout signals",
        "accepted signals",
        "rejected signals",
        "rejected symbols",
        "rejection reasons",
        "breakout signals",
        "signal summary",
        "signal counts",
        "signals",
    ),
    "get_data_freshness": (
        "latest research date",
        "latest eod date",
        "latest data status",
        "eod data freshness",
        "frozen strategy hash",
        "validation status",
        "data availability",
        "missing datasets",
        "missing files",
        "data freshness",
        "strategy hash",
        "data status",
        "bhavcopy",
        "freshness",
    ),
}

# Ambiguous/vague phrases that require clarification rather than guessing.
AMBIGUOUS_PHRASES: Tuple[str, ...] = (
    "what is happening",
    "what's happening",
    "whats happening",
    "check everything",
    "everything",
    "analyse the market",
    "analyze the market",
    "tell me about the market",
    "check all",
    "full check",
    "full overview",
    "market overview",
    "anything interesting",
    "how is the market",
)

# Unsupported domain/trading phrases that must NEVER be silently ignored.
UNSUPPORTED_PHRASES: Tuple[str, ...] = (
    "place an order",
    "place order",
    "place a buy",
    "execute trade",
    "buy signal",
    "sell signal",
    "option chain",
    "option greeks",
    "implied volatility",
    "bollinger bands",
    "moving average",
    "supertrend",
    "stop loss",
    "target price",
    "live price",
    "websocket",
    "brokerage",
    "candlestick",
    "backtest",
    "run strategy",
    "download",
    "predict",
    "forecast",
    "portfolio",
    "positions",
    "ledger",
    "rsi",
    "macd",
    "vwap",
    "atr",
    "ltp",
    "greeks",
    "order",
    "buy",
    "sell",
)

_CLAUSE_SPLIT_RE = re.compile(
    r"(?:,|;|\bbut\b|\bexcept\b|\bwithout\b|\brather than\b|\binstead of\b|\band\b)",
    re.IGNORECASE,
)

# Explicit negation cues appearing right before a capability phrase inside its local span.
_NEGATION_CUE_RE = re.compile(
    r"\b(?:do\s+not|don't|dont|not|never|skip|excluding|exclude|without|ignore|omit|no\s+need\s+(?:to|for))\b",
    re.IGNORECASE,
)

# Ambiguous negation cues inside the same clause: coordinated disjunction or sweeping negation.
_COORDINATED_SEP_RE = re.compile(r"\b(?:or|and|nor)\b|/", re.IGNORECASE)


def _phrase_to_regex(phrase: str) -> re.Pattern[str]:
    escaped = re.escape(phrase).replace(r"\ ", r"\s+")
    return re.compile(rf"(?<!\w){escaped}(?!\w)", re.IGNORECASE)


_COMPILED_VOCAB: Dict[str, List[Tuple[str, re.Pattern[str]]]] = {
    tool: [(p, _phrase_to_regex(p)) for p in sorted(phrases, key=len, reverse=True)]
    for tool, phrases in CAPABILITY_VOCABULARY.items()
}
_COMPILED_AMBIGUOUS: List[Tuple[str, re.Pattern[str]]] = [
    (p, _phrase_to_regex(p)) for p in sorted(AMBIGUOUS_PHRASES, key=len, reverse=True)
]
_COMPILED_UNSUPPORTED: List[Tuple[str, re.Pattern[str]]] = [
    (p, _phrase_to_regex(p)) for p in sorted(UNSUPPORTED_PHRASES, key=len, reverse=True)
]


class RequirementMatch(TypedDict):
    tool_name: str
    matched_phrases: List[str]
    spans: List[Tuple[int, int]]


class RequirementExtractionResult(TypedDict):
    question: str
    extraction_status: str  # VALID | EXCEEDS_MAX_TOOLS | EMPTY | NONE_REQUIRED | AMBIGUOUS | UNSUPPORTED
    extracted_requirements: List[RequirementMatch]
    required_tools: List[str]
    negated_tools: List[str]
    unsupported_phrases: List[str]
    ambiguous_phrases: List[str]
    clarification_reasons: List[str]
    needs_clarification: bool
    exceeds_max_tools: bool
    date_extraction: Dict[str, Any]


def _find_non_overlapping_matches(
    text: str,
) -> List[Tuple[int, int, str, str]]:
    """Find non-overlapping vocabulary matches across all supported tools (longest span wins)."""
    raw_hits: List[Tuple[int, int, str, str]] = []
    for tool, patterns in _COMPILED_VOCAB.items():
        for phrase, pat in patterns:
            for m in pat.finditer(text):
                raw_hits.append((m.start(), m.end(), tool, m.group(0).lower()))

    # Sort by longest length desc, then earlier start asc so longer specific phrases take precedence
    raw_hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
    accepted: List[Tuple[int, int, str, str]] = []
    for start, end, tool, text_hit in raw_hits:
        if any(not (end <= a_start or start >= a_end) for a_start, a_end, _, _ in accepted):
            continue
        accepted.append((start, end, tool, text_hit))
    accepted.sort(key=lambda h: h[0])
    return accepted


def extract_required_tools(question: str) -> RequirementExtractionResult:
    """
    Deterministically extract required supported tools from a user question.

    Never expands beyond the 3 supported allow-listed tools, preserves explicit
    negation, rejects ambiguous negation scopes, and flags vague/unsupported prompts.
    """
    date_res = extract_explicit_date(question if isinstance(question, str) else "")
    if not isinstance(question, str) or not question.strip():
        return {
            "question": question if isinstance(question, str) else "",
            "extraction_status": "EMPTY",
            "extracted_requirements": [],
            "required_tools": [],
            "negated_tools": [],
            "unsupported_phrases": [],
            "ambiguous_phrases": [],
            "clarification_reasons": ["Question is empty; specify market regime, signal summary, or data freshness."],
            "needs_clarification": True,
            "exceeds_max_tools": False,
            "date_extraction": dict(date_res),
        }

    clean_q = question.strip()
    ambiguous_hits: List[str] = []
    for _, pat in _COMPILED_AMBIGUOUS:
        m = pat.search(clean_q)
        if m:
            ambiguous_hits.append(m.group(0).lower())

    unsupported_hits: List[str] = []
    for _, pat in _COMPILED_UNSUPPORTED:
        m = pat.search(clean_q)
        if m:
            unsupported_hits.append(m.group(0).lower())

    # Remove ambiguous spans when extracting capability matches? Keep raw spans cleanly,
    # while checking for ambiguous keywords explicitly.
    vocab_hits = _find_non_overlapping_matches(clean_q)

    # Analyze negation per hit using local preceding clause context.
    boundary_breaks = [0] + [m.start() for m in re.finditer(r"[,;.]|\b(?:but|except|rather than|instead of)\b", clean_q, re.IGNORECASE)]
    positive_hits: Dict[str, List[Tuple[str, Tuple[int, int]]]] = {}
    negated_tools_set: List[str] = []
    ambiguous_reasons: List[str] = []

    # Group hits by local major clause (delimited by comma, semicolon, but, except, etc.)
    def _clause_start_for(pos: int) -> int:
        starts = [b for b in boundary_breaks if b <= pos]
        return starts[-1] if starts else 0

    hits_by_clause: Dict[int, List[Tuple[int, int, str, str]]] = {}
    for hit in vocab_hits:
        c_start = _clause_start_for(hit[0])
        hits_by_clause.setdefault(c_start, []).append(hit)

    for c_start, chits in hits_by_clause.items():
        # Evaluate prefix inside clause for each hit
        for idx_in_clause, (start, end, tool, matched_txt) in enumerate(chits):
            prev_end = chits[idx_in_clause - 1][1] if idx_in_clause > 0 else c_start
            prefix = clean_q[prev_end:start]
            neg_matches = list(_NEGATION_CUE_RE.finditer(prefix))
            clause_prefix_from_start = clean_q[c_start:chits[0][0]]
            first_hit_negated = bool(_NEGATION_CUE_RE.search(clause_prefix_from_start))

            if idx_in_clause == 0 and first_hit_negated and len(chits) > 1:
                # Multiple tools inside one clause right after a negation cue (e.g., "don't check A or B / and B"):
                # Unless each subsequent tool has its own clear polarity marker, negation scope is ambiguous!
                between_first_and_second = clean_q[chits[0][1] : chits[1][0]]
                if _COORDINATED_SEP_RE.search(between_first_and_second):
                    ambiguous_hits.append(clean_q[c_start : chits[-1][1]].strip())
                    ambiguous_reasons.append(
                        "Ambiguous negation scope across coordinated capabilities; specify clearly which check to run and which to skip."
                    )
                    break

            is_negated = bool(neg_matches)
            if not is_negated and idx_in_clause > 0 and first_hit_negated:
                # Single hit wasn't preceded cleanly if no separator reset polarity -> covered above
                pass

            if is_negated:
                if tool not in negated_tools_set:
                    negated_tools_set.append(tool)
            else:
                positive_hits.setdefault(tool, []).append((matched_txt, (start, end)))

    # Conflicting positive + negative mention of the exact same capability is ambiguous
    contradictions = [t for t in positive_hits if t in negated_tools_set]
    if contradictions:
        ambiguous_reasons.append(
            f"Conflicting positive and negated instructions for capability: {contradictions}."
        )
        for t in contradictions:
            positive_hits.pop(t, None)

    extracted_reqs: List[RequirementMatch] = []
    required_tools: List[str] = []
    for tool, entries in positive_hits.items():
        phrases = []
        spans: List[Tuple[int, int]] = []
        for phr, sp in entries:
            if phr not in phrases:
                phrases.append(phr)
            spans.append(sp)
        extracted_reqs.append({
            "tool_name": tool,
            "matched_phrases": phrases,
            "spans": spans,
        })
        required_tools.append(tool)

    # Deduplicate lists preserving order
    ambig_unique = list(dict.fromkeys(ambiguous_hits))
    unsupp_unique = list(dict.fromkeys(unsupported_hits))

    clarification_reasons: List[str] = list(dict.fromkeys(ambiguous_reasons))
    if ambig_unique:
        clarification_reasons.append(f"Ambiguous phrasing detected: {ambig_unique}.")
    if unsupp_unique:
        clarification_reasons.append(f"Unsupported requirement phrase(s) detected: {unsupp_unique}.")

    exceeds = len(required_tools) > 2
    if exceeds:
        clarification_reasons.append(
            f"Question requires {len(required_tools)} capabilities ({required_tools}), exceeding MAX_ORCHESTRATION_TOOLS=2; ask for at most 2 capabilities."
        )

    # Determine extraction_status strictly & fail-closed
    if contradictions or (ambig_unique and not required_tools) or ambiguous_reasons or ambig_unique:
        status = "AMBIGUOUS"
    elif unsupp_unique:
        status = "UNSUPPORTED"
    elif not required_tools and negated_tools_set:
        status = "NONE_REQUIRED"
        clarification_reasons.append(
            f"All mentioned capabilities were negated ({negated_tools_set}); no supported tool remains requested."
        )
    elif not required_tools:
        status = "UNSUPPORTED"
        clarification_reasons.append(
            "No supported capability matched (supported: get_market_regime, get_signal_summary, get_data_freshness)."
        )
    elif exceeds:
        status = "EXCEEDS_MAX_TOOLS"
    else:
        status = "VALID"

    return {
        "question": clean_q,
        "extraction_status": status,
        "extracted_requirements": extracted_reqs,
        "required_tools": required_tools,
        "negated_tools": negated_tools_set,
        "unsupported_phrases": unsupp_unique,
        "ambiguous_phrases": ambig_unique,
        "clarification_reasons": clarification_reasons,
        "needs_clarification": status != "VALID",
        "exceeds_max_tools": exceeds,
        "date_extraction": dict(date_res),
    }


def validate_requirement_coverage(
    question: str,
    proposed_tools: Sequence[str],
    *,
    allowed_tools: Sequence[str] = SUPPORTED_CAPABILITY_TOOLS,
    planner_requires_more_than_two: bool = False,
    extraction: Optional[RequirementExtractionResult] = None,
) -> Dict[str, Any]:
    """
    Deterministically compare Python-extracted requirements against Qwen's proposed tools.

    Rejects incomplete coverage, unexpected/negated/unknown tools, duplicate tools,
    ambiguous or unsupported questions, and >2 distinct required capabilities.
    Never trusts planner flags over independent requirement counting.
    """
    ext = extraction if extraction is not None else extract_required_tools(question)
    required = list(ext["required_tools"])

    raw_list = [str(t).strip() for t in proposed_tools if isinstance(t, str) and t.strip()]
    unique_proposed: List[str] = []
    duplicate_proposed: List[str] = []
    for t in raw_list:
        if t in unique_proposed:
            if t not in duplicate_proposed:
                duplicate_proposed.append(t)
        else:
            unique_proposed.append(t)

    allowed_set = set(allowed_tools)
    unknown_proposed = [t for t in unique_proposed if t not in allowed_set]
    unexpected_proposed = [t for t in unique_proposed if t not in required]
    missing_required = [t for t in required if t not in unique_proposed]

    def _result(cov_status: str, ok: bool, reason: str) -> Dict[str, Any]:
        return {
            "coverage_valid": ok,
            "coverage_status": cov_status,
            "reason": reason,
            "extraction": ext,
            "required_tools": required,
            "proposed_tools": unique_proposed,
            "missing_required_tools": missing_required,
            "unexpected_proposed_tools": unexpected_proposed,
            "unknown_proposed_tools": unknown_proposed,
            "duplicate_proposed_tools": duplicate_proposed,
            "negated_tools": list(ext["negated_tools"]),
            "exceeds_max_tools": ext["exceeds_max_tools"],
            "needs_clarification": (not ok) or ext["needs_clarification"],
        }

    ext_status = ext["extraction_status"]
    if ext_status == "EMPTY":
        return _result("REJECTED_EMPTY_QUESTION", False, "; ".join(ext["clarification_reasons"]))

    if ext_status == "AMBIGUOUS":
        return _result("REJECTED_AMBIGUOUS_INTENT", False, "; ".join(ext["clarification_reasons"]))

    if ext_status in ("UNSUPPORTED", "NONE_REQUIRED"):
        return _result("REJECTED_UNSUPPORTED_REQUIREMENT", False, "; ".join(ext["clarification_reasons"]))

    if ext_status == "EXCEEDS_MAX_TOOLS" or len(required) > 2:
        return _result(
            "REJECTED_EXCEEDS_MAX_TOOLS",
            False,
            f"Question requires {len(required)} capabilities {required}; max allowed is 2. Ask a narrower question.",
        )

    if len(raw_list) > 2 or planner_requires_more_than_two:
        return _result(
            "REJECTED_EXCEEDS_MAX_TOOLS",
            False,
            "Proposed plan exceeds maximum 2 tools or sets requires_more_than_two_tools=True.",
        )

    if duplicate_proposed:
        return _result(
            "REJECTED_DUPLICATE_TOOLS",
            False,
            f"Proposed plan contains duplicate tool(s): {duplicate_proposed}.",
        )

    if unknown_proposed:
        return _result(
            "REJECTED_UNEXPECTED_TOOLS",
            False,
            f"Proposed plan includes unknown tool(s): {unknown_proposed}.",
        )

    if missing_required and unexpected_proposed:
        return _result(
            "REJECTED_INCOMPLETE_COVERAGE",
            False,
            f"Proposed tools {unique_proposed} omit required {missing_required} and include unrequested {unexpected_proposed}.",
        )

    if missing_required:
        return _result(
            "REJECTED_INCOMPLETE_COVERAGE",
            False,
            f"Incomplete coverage: Qwen omitted required tool(s) {missing_required}.",
        )

    if unexpected_proposed:
        return _result(
            "REJECTED_UNEXPECTED_TOOLS",
            False,
            f"Proposed plan includes unrequested/negated tool(s): {unexpected_proposed}.",
        )

    return _result("COVERAGE_APPROVED", True, "All extracted requirements are completely covered.")
