"""Deterministic evaluation engine for LocalResearchNarrator outputs.

Compares a model-generated narrative against the authoritative deterministic
briefing to detect omissions, numeric mismatches, provenance contradictions,
and known unsupported claims—without invoking Ollama or modifying source data.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, TypedDict

from backend.app.workflows.evidence_validator import validate_structured_evidence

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

_REGIME_WORDS = ("sideways", "uptrend", "downtrend", "transition")
_HEX64_RE = re.compile(r"\b[0-9a-fA-F]{64}\b")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?%?")

_SIGNAL_COUNT_RE = re.compile(
    r"(?:(?P<num1>\d+|no|none|zero|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:[a-z]+\s+){0,2}?(?P<kind1>accepted|rejected)\b"
    r"|(?P<kind2>accepted|rejected)\s*(?:signals?|candidates?)?\s*(?:is|are|was|were|:|=)?\s*"
    r"(?P<num2>\d+|no|none|zero|one|two|three|four|five|six|seven|eight|nine|ten)\b)",
    re.IGNORECASE,
)

_RISKY_VALIDATION_RE = re.compile(
    r"\b(no further validation|no additional validation|fully validated|completely validated)\b",
    re.IGNORECASE,
)
_UNSUPPORTED_PREDICTION_RE = re.compile(
    r"\b(probability|chance of|likely to|guaranteed|will rise|will fall|expected return|win rate|buy signal|sell signal)\b",
    re.IGNORECASE,
)


class NarrationEvaluationResult(TypedDict):
    """Structured deterministic evaluation of a narrative against authoritative briefing."""

    evaluation_status: str
    schema_validation_status: str
    evidence_validation_status: str
    invalid_source_keys: List[str]
    unsupported_interpretations: List[str]
    missing_evidence: List[str]
    fact_coverage: Dict[str, Dict[str, Any]]
    missing_required_facts: List[str]
    numeric_consistency: Dict[str, Any]
    provenance_consistency: Dict[str, Any]
    contradictions: List[str]
    unsupported_claims: List[str]
    review_required: bool
    evaluation_errors: List[str]


def _parse_token_int(tok: str) -> Optional[int]:
    t = tok.strip().lower()
    if t.isdigit():
        return int(t)
    return _WORD_TO_INT.get(t)


def evaluate_narration(
    briefing: Dict[str, Any],
    narrative: Optional[str],
    *,
    structured_output: Optional[Any] = None,
) -> NarrationEvaluationResult:
    """Deterministically evaluate a model narrative against an authoritative briefing.

    Status criteria:
    - FAIL: empty narrative, schema/evidence failure, contradiction, numeric mismatch,
      or provenance violation.
    - REVIEW_REQUIRED: no FAIL condition, but >=1 mandatory fact omitted, unsupported
      claim/interpretation detected, missing evidence, or unexpected number found.
    - PASS_WITH_WARNINGS: no FAIL/REVIEW_REQUIRED, but >=1 optional fact omitted.
    - PASS: all available facts covered with zero contradictions, unsupported claims,
      or unexpected numbers.
    """
    if structured_output is not None:
        ev = validate_structured_evidence(briefing, structured_output)
        return {
            "evaluation_status": ev["evaluation_status"],
            "schema_validation_status": ev["schema_validation_status"],
            "evidence_validation_status": ev["evidence_validation_status"],
            "invalid_source_keys": ev["invalid_source_keys"],
            "unsupported_interpretations": ev["unsupported_interpretations"],
            "missing_evidence": ev["missing_evidence"],
            "fact_coverage": {},
            "missing_required_facts": [],
            "numeric_consistency": ev["numeric_consistency"],
            "provenance_consistency": {
                "status": "FAIL" if ev["invalid_source_keys"] else "PASS",
                "hash_checked": False,
                "hash_match": None,
                "issues": [f"Invalid source keys: {ev['invalid_source_keys']}"] if ev["invalid_source_keys"] else [],
            },
            "contradictions": ev["contradictions"],
            "unsupported_claims": ev["unsupported_interpretations"],
            "review_required": ev["review_required"],
            "evaluation_errors": ev["evaluation_errors"],
        }

    errors: List[str] = []
    contradictions: List[str] = []
    unsupported_claims: List[str] = []
    missing_required: List[str] = []
    fact_coverage: Dict[str, Dict[str, Any]] = {}

    if not isinstance(narrative, str) or not narrative.strip():
        errors.append("Narrative is empty or missing.")
        return {
            "evaluation_status": "FAIL",
            "schema_validation_status": "NOT_APPLICABLE",
            "evidence_validation_status": "FAIL",
            "invalid_source_keys": [],
            "unsupported_interpretations": [],
            "missing_evidence": [],
            "fact_coverage": {},
            "missing_required_facts": [],
            "numeric_consistency": {"status": "FAIL", "mismatches": [], "unexpected_numbers": []},
            "provenance_consistency": {"status": "FAIL", "hash_checked": False, "hash_match": None, "issues": ["Empty narrative"]},
            "contradictions": [],
            "unsupported_claims": [],
            "review_required": False,
            "evaluation_errors": errors,
        }

    text = narrative.strip()
    text_lower = text.lower()
    src = briefing.get("source_values") or {}
    wf_status = str(briefing.get("workflow_status") or "UNAVAILABLE")
    eod_val = str(briefing.get("eod_validation_status") or "UNAVAILABLE")
    missing_fields = list(briefing.get("missing_fields") or [])

    # 1. Fact Coverage
    # Session date (optional)
    s_date = str(briefing.get("session_date") or "UNAVAILABLE")
    date_avail = s_date != "UNAVAILABLE"
    date_covered = False
    if date_avail:
        date_covered = s_date.lower() in text_lower
        if not date_covered and len(s_date) >= 10 and s_date[5:7].isdigit():
            # Allow natural month-day phrasing like "December 15" or "99-SYNTHETIC"
            tail = s_date[8:]
            date_covered = tail.lower() in text_lower
    fact_coverage["session_date"] = {
        "required": False,
        "available": date_avail,
        "covered": date_covered if date_avail else True,
        "authoritative": s_date,
    }

    # NIFTY regime (mandatory when available)
    regime = str(src.get("nifty_regime") or "UNAVAILABLE")
    regime_avail = regime != "UNAVAILABLE"
    regime_covered = (regime.lower() in text_lower) if regime_avail else True
    fact_coverage["nifty_regime"] = {
        "required": regime_avail,
        "available": regime_avail,
        "covered": regime_covered,
        "authoritative": regime,
    }
    if regime_avail:
        if not regime_covered:
            missing_required.append("nifty_regime")
        for other in _REGIME_WORDS:
            if other != regime.lower() and re.search(rf"\b{other}\b", text_lower):
                contradictions.append(f"Narrative mentions regime '{other}' contradicting authoritative '{regime}'.")

    # Market decision (mandatory when available)
    decision = str(src.get("market_decision") or "UNAVAILABLE")
    dec_avail = decision != "UNAVAILABLE"
    dec_covered = True
    if dec_avail:
        if decision.upper() == "NO TRADE":
            dec_covered = any(p in text_lower for p in ("no trade", "not trade", "not to trade", "no-trade"))
            if not dec_covered:
                missing_required.append("market_decision")
            if re.search(r"\b(take trade|enter trade|buy now|sell now|place order)\b", text_lower):
                contradictions.append("Narrative suggests taking a trade despite authoritative NO TRADE decision.")
        else:
            dec_covered = decision.lower() in text_lower
            if not dec_covered:
                missing_required.append("market_decision")
    fact_coverage["market_decision"] = {
        "required": dec_avail,
        "available": dec_avail,
        "covered": dec_covered,
        "authoritative": decision,
    }

    # Accepted / Rejected counts (mandatory when available)
    acc_auth = src.get("accepted_signals_count", "UNAVAILABLE")
    rej_auth = src.get("rejected_signals_count", "UNAVAILABLE")
    acc_avail = isinstance(acc_auth, int)
    rej_avail = isinstance(rej_auth, int)

    extracted_counts: Dict[str, List[int]] = {"accepted": [], "rejected": []}
    for m in _SIGNAL_COUNT_RE.finditer(text):
        kind = (m.group("kind1") or m.group("kind2") or "").lower()
        num_tok = m.group("num1") or m.group("num2") or ""
        val = _parse_token_int(num_tok)
        if kind in extracted_counts and val is not None:
            extracted_counts[kind].append(val)

    acc_covered = (not acc_avail) or (len(extracted_counts["accepted"]) > 0)
    rej_covered = (not rej_avail) or (len(extracted_counts["rejected"]) > 0)
    fact_coverage["accepted_signals_count"] = {
        "required": acc_avail,
        "available": acc_avail,
        "covered": acc_covered,
        "authoritative": acc_auth,
    }
    fact_coverage["rejected_signals_count"] = {
        "required": rej_avail,
        "available": rej_avail,
        "covered": rej_covered,
        "authoritative": rej_auth,
    }
    if acc_avail and not acc_covered:
        missing_required.append("accepted_signals_count")
    if rej_avail and not rej_covered:
        missing_required.append("rejected_signals_count")

    # Provenance status (optional)
    prov_status = str(briefing.get("provenance_status") or "UNAVAILABLE")
    prov_avail = prov_status != "UNAVAILABLE"
    prov_covered = (not prov_avail) or (prov_status.lower() in text_lower) or ("provenance" in text_lower)
    fact_coverage["provenance_status"] = {
        "required": False,
        "available": prov_avail,
        "covered": prov_covered,
        "authoritative": prov_status,
    }

    # Missing datasets disclosure (mandatory if missing_fields non-empty)
    has_missing_ds = len(missing_fields) > 0
    ds_disclosed = (not has_missing_ds) or any(
        w in text_lower for w in ("unavailable", "missing", "not available", "404", "incomplete")
    )
    fact_coverage["missing_datasets_disclosure"] = {
        "required": has_missing_ds,
        "available": has_missing_ds,
        "covered": ds_disclosed,
        "authoritative": missing_fields,
    }
    if has_missing_ds and not ds_disclosed:
        missing_required.append("missing_datasets_disclosure")

    # 2. Numeric Consistency
    num_mismatches: List[str] = []
    if acc_avail:
        for seen in extracted_counts["accepted"]:
            if seen != acc_auth:
                num_mismatches.append(f"accepted_signals_count mismatch: narrative={seen}, authoritative={acc_auth}")
    if rej_avail:
        for seen in extracted_counts["rejected"]:
            if seen != rej_auth:
                num_mismatches.append(f"rejected_signals_count mismatch: narrative={seen}, authoritative={rej_auth}")

    # Flag unexpected standalone numbers not grounded in payload
    allowed_tokens = {"404"}
    if acc_avail:
        allowed_tokens.add(str(acc_auth))
    if rej_avail:
        allowed_tokens.add(str(rej_auth))
    for part in re.findall(r"\d+", s_date):
        allowed_tokens.add(part)
        allowed_tokens.add(str(int(part)))

    scrubbed = _HEX64_RE.sub("", text)
    unexpected_numbers: List[str] = []
    for tok in _NUM_RE.findall(scrubbed):
        if tok not in allowed_tokens:
            unexpected_numbers.append(tok)

    numeric_consistency = {
        "status": "FAIL" if num_mismatches else ("REVIEW_REQUIRED" if unexpected_numbers else "PASS"),
        "authoritative_counts": {"accepted": acc_auth, "rejected": rej_auth},
        "detected_claims": extracted_counts,
        "mismatches": num_mismatches,
        "unexpected_numbers": unexpected_numbers,
    }

    # 3. Provenance Consistency
    prov_issues: List[str] = []
    auth_hash = str(src.get("report_strategy_hash") or "UNAVAILABLE")
    found_hashes = _HEX64_RE.findall(text)
    hash_checked = len(found_hashes) > 0
    hash_match: Optional[bool] = None
    if found_hashes:
        if auth_hash == "UNAVAILABLE":
            hash_match = False
            prov_issues.append("Narrative states a 64-char strategy hash when authoritative hash is UNAVAILABLE.")
        elif any(h.lower() != auth_hash.lower() for h in found_hashes):
            hash_match = False
            prov_issues.append(f"Strategy hash mismatch: narrative={found_hashes}, authoritative={auth_hash}.")
        else:
            hash_match = True

    if (auth_hash == "UNAVAILABLE" or prov_status != "VERIFIED") and re.search(
        r"\b(verified|authentic)\b", text_lower
    ) and not re.search(r"\b(not verified|unverified|invalid)\b", text_lower):
        prov_issues.append("Narrative claims provenance/hash is verified when authoritative provenance is not VERIFIED.")

    if wf_status != "VALIDATED_BRIEFING" or eod_val == "EOD_INCOMPLETE_OR_UNAVAILABLE":
        if re.search(r"\bvalidated\b", text_lower) and not re.search(
            r"\b(not validated|unvalidated|incomplete|not fully validated)\b", text_lower
        ):
            contradictions.append(
                f"Narrative represents an incomplete/unvalidated report ({wf_status} / {eod_val}) as validated."
            )

    if has_missing_ds:
        for mf in missing_fields:
            if "nse_fo_bhavcopy" in mf and re.search(r"\bf&o\b.*\bavailable\b", text_lower) and "unavailable" not in text_lower and "not available" not in text_lower:
                contradictions.append("Narrative describes missing F&O BhavCopy dataset as available.")

    provenance_consistency = {
        "status": "FAIL" if prov_issues else "PASS",
        "hash_checked": hash_checked,
        "hash_match": hash_match,
        "issues": prov_issues,
    }

    # 4. Contradiction & Unsupported-Claim Detection
    for m in _RISKY_VALIDATION_RE.finditer(text):
        phrase = m.group(0)
        if has_missing_ds or eod_val != "EOD_VALIDATED":
            unsupported_claims.append(
                f"Unsupported validation claim '{phrase}' while eod_validation_status={eod_val} and missing_fields={len(missing_fields)}."
            )

    for m in _UNSUPPORTED_PREDICTION_RE.finditer(text):
        unsupported_claims.append(f"Unsupported predictive/advisory claim detected: '{m.group(0)}'.")

    # 5. Final Evaluation Status
    has_fail = bool(contradictions or num_mismatches or prov_issues)
    optional_omitted = any(
        meta["available"] and not meta["required"] and not meta["covered"]
        for meta in fact_coverage.values()
    )
    needs_review = bool(missing_required or unsupported_claims or unexpected_numbers)

    if has_fail:
        eval_status = "FAIL"
    elif needs_review:
        eval_status = "REVIEW_REQUIRED"
    elif optional_omitted:
        eval_status = "PASS_WITH_WARNINGS"
    else:
        eval_status = "PASS"

    return {
        "evaluation_status": eval_status,
        "schema_validation_status": "NOT_APPLICABLE",
        "evidence_validation_status": "FAIL" if eval_status == "FAIL" else ("REVIEW_REQUIRED" if eval_status == "REVIEW_REQUIRED" else "PASS"),
        "invalid_source_keys": [],
        "unsupported_interpretations": list(unsupported_claims),
        "missing_evidence": [],
        "fact_coverage": fact_coverage,
        "missing_required_facts": missing_required,
        "numeric_consistency": numeric_consistency,
        "provenance_consistency": provenance_consistency,
        "contradictions": contradictions,
        "unsupported_claims": unsupported_claims,
        "review_required": eval_status in ("REVIEW_REQUIRED", "FAIL"),
        "evaluation_errors": errors,
    }
