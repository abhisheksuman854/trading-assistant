"""Deterministic evidence-grounded validator for structured LLM narration.

Independent of Ollama: validates JSON schema, source-key provenance, exact
fact values, evidence linkage, missing-data preservation, numeric consistency,
and unsupported interpretations. Never modifies the deterministic briefing.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, TypedDict

from backend.app.workflows.local_narrator import (
    STRUCTURED_SCHEMA_VERSION,
    extract_authoritative_sources,
)

_HEX64_RE = re.compile(r"\b[0-9a-fA-F]{64}\b")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?%?")
_RISKY_VALIDATION_RE = re.compile(
    r"\b(no further validation|no additional validation|fully validated|completely validated)\b",
    re.IGNORECASE,
)
_UNSUPPORTED_PREDICTION_RE = re.compile(
    r"\b(probability|chance of|likely to|guaranteed|will rise|will fall|expected return|win rate|buy signal|sell signal)\b",
    re.IGNORECASE,
)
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


class EvidenceValidationResult(TypedDict):
    """Structured validation result for an evidence-linked LLM output."""

    schema_validation_status: str
    evidence_validation_status: str
    invalid_source_keys: List[str]
    unsupported_interpretations: List[str]
    missing_evidence: List[str]
    contradictions: List[str]
    numeric_consistency: Dict[str, Any]
    evaluation_status: str
    review_required: bool
    evaluation_errors: List[str]


def _values_match(actual: Any, expected: Any) -> bool:
    if actual == expected:
        return True
    if isinstance(expected, int) and not isinstance(expected, bool):
        if isinstance(actual, str) and actual.strip().isdigit():
            return int(actual.strip()) == expected
    if isinstance(expected, list) and isinstance(actual, list):
        return [str(x) for x in actual] == [str(x) for x in expected]
    return False


def validate_structured_evidence(
    briefing: Dict[str, Any],
    structured_output: Any,
) -> EvidenceValidationResult:
    """Validate structured JSON output against authoritative briefing sources."""
    errors: List[str] = []
    invalid_keys: List[str] = []
    unsupported_interps: List[str] = []
    missing_evidence: List[str] = []
    contradictions: List[str] = []

    if isinstance(structured_output, str):
        try:
            structured_output = json.loads(structured_output)
        except Exception as exc:
            errors.append(f"Invalid JSON: {exc}")
            return {
                "schema_validation_status": "FAIL",
                "evidence_validation_status": "FAIL",
                "invalid_source_keys": [],
                "unsupported_interpretations": [],
                "missing_evidence": [],
                "contradictions": [],
                "numeric_consistency": {"status": "FAIL", "mismatches": [], "unexpected_numbers": []},
                "evaluation_status": "FAIL",
                "review_required": True,
                "evaluation_errors": errors,
            }

    if not isinstance(structured_output, dict):
        errors.append("Structured output must be a JSON object.")
        return {
            "schema_validation_status": "FAIL",
            "evidence_validation_status": "FAIL",
            "invalid_source_keys": [],
            "unsupported_interpretations": [],
            "missing_evidence": [],
            "contradictions": [],
            "numeric_consistency": {"status": "FAIL", "mismatches": [], "unexpected_numbers": []},
            "evaluation_status": "FAIL",
            "review_required": True,
            "evaluation_errors": errors,
        }

    # 1. Schema validation
    required_top = ("schema_version", "facts", "interpretations", "limitations", "overall_summary")
    for k in required_top:
        if k not in structured_output:
            errors.append(f"Missing required top-level field: {k}")

    if structured_output.get("schema_version") != STRUCTURED_SCHEMA_VERSION:
        errors.append(
            f"Unsupported schema_version: {structured_output.get('schema_version')!r} "
            f"(expected {STRUCTURED_SCHEMA_VERSION!r})."
        )

    facts = structured_output.get("facts")
    interps = structured_output.get("interpretations")
    lims = structured_output.get("limitations")
    summary = structured_output.get("overall_summary")

    if not isinstance(facts, list):
        errors.append("Field 'facts' must be a list.")
    if not isinstance(interps, list):
        errors.append("Field 'interpretations' must be a list.")
    if not isinstance(lims, list):
        errors.append("Field 'limitations' must be a list.")
    if not isinstance(summary, str) or not summary.strip():
        errors.append("Field 'overall_summary' must be a non-empty string.")

    if isinstance(facts, list):
        for idx, item in enumerate(facts):
            if not isinstance(item, dict) or not all(k in item for k in ("source_key", "value", "explanation")):
                errors.append(f"facts[{idx}] missing required keys (source_key, value, explanation).")

    if isinstance(interps, list):
        for idx, item in enumerate(interps):
            if not isinstance(item, dict) or not all(k in item for k in ("statement", "evidence_keys", "interpretation_type")):
                errors.append(f"interpretations[{idx}] missing required keys (statement, evidence_keys, interpretation_type).")
            elif not isinstance(item.get("evidence_keys"), list):
                errors.append(f"interpretations[{idx}].evidence_keys must be a list.")

    if isinstance(lims, list):
        for idx, item in enumerate(lims):
            if not isinstance(item, dict) or not all(k in item for k in ("statement", "evidence_keys")):
                errors.append(f"limitations[{idx}] missing required keys (statement, evidence_keys).")
            elif not isinstance(item.get("evidence_keys"), list):
                errors.append(f"limitations[{idx}].evidence_keys must be a list.")

    if errors:
        return {
            "schema_validation_status": "FAIL",
            "evidence_validation_status": "FAIL",
            "invalid_source_keys": [],
            "unsupported_interpretations": [],
            "missing_evidence": [],
            "contradictions": [],
            "numeric_consistency": {"status": "FAIL", "mismatches": [], "unexpected_numbers": []},
            "evaluation_status": "FAIL",
            "review_required": True,
            "evaluation_errors": errors,
        }

    # 2. Evidence & Fact validation
    auth = extract_authoritative_sources(briefing)
    allowed_keys = set(auth.keys())
    eod_val = str(auth.get("eod_validation_status") or "UNAVAILABLE")
    missing_fields = list(auth.get("missing_fields") or [])

    all_text_parts: List[str] = [summary]

    for idx, f in enumerate(facts):
        sk = str(f["source_key"])
        all_text_parts.append(str(f.get("explanation") or ""))
        if sk not in allowed_keys:
            invalid_keys.append(sk)
        else:
            if not _values_match(f["value"], auth[sk]):
                contradictions.append(
                    f"facts[{idx}] value mismatch for '{sk}': got {f['value']!r}, expected {auth[sk]!r}."
                )

    for idx, it in enumerate(interps):
        stmt = str(it.get("statement") or "")
        all_text_parts.append(stmt)
        ekeys = [str(k) for k in (it.get("evidence_keys") or [])]
        if not ekeys:
            missing_evidence.append(f"interpretations[{idx}] has empty evidence_keys.")
        for k in ekeys:
            if k not in allowed_keys:
                invalid_keys.append(k)
        if _RISKY_VALIDATION_RE.search(stmt) and (missing_fields or eod_val != "EOD_VALIDATED"):
            unsupported_interps.append(f"interpretations[{idx}]: risky validation claim '{stmt}'.")
        if _UNSUPPORTED_PREDICTION_RE.search(stmt):
            unsupported_interps.append(f"interpretations[{idx}]: unsupported predictive/advisory claim '{stmt}'.")

    lim_evidence_keys_all: List[str] = []
    for idx, lm in enumerate(lims):
        stmt = str(lm.get("statement") or "")
        all_text_parts.append(stmt)
        ekeys = [str(k) for k in (lm.get("evidence_keys") or [])]
        lim_evidence_keys_all.extend(ekeys)
        if not ekeys:
            missing_evidence.append(f"limitations[{idx}] has empty evidence_keys.")
        for k in ekeys:
            if k not in allowed_keys:
                invalid_keys.append(k)

    combined_text = " ".join(all_text_parts)
    combined_lower = combined_text.lower()

    if missing_fields:
        if "missing_fields" not in lim_evidence_keys_all and not any(
            w in combined_lower for w in ("unavailable", "missing", "404", "not available")
        ):
            missing_evidence.append("missing_fields must remain disclosed as UNAVAILABLE in limitations.")
        if re.search(r"\bf&o\b.*\bavailable\b", combined_lower) and "unavailable" not in combined_lower and "not available" not in combined_lower:
            contradictions.append("Missing F&O dataset described as available.")

    if _RISKY_VALIDATION_RE.search(summary) and (missing_fields or eod_val != "EOD_VALIDATED"):
        unsupported_interps.append("overall_summary makes unsupported full-validation claim.")
    if _UNSUPPORTED_PREDICTION_RE.search(summary):
        unsupported_interps.append("overall_summary makes unsupported predictive/advisory claim.")

    # 3. Numeric consistency across all narrative text
    acc_auth = auth.get("accepted_signals_count")
    rej_auth = auth.get("rejected_signals_count")
    acc_avail = isinstance(acc_auth, int)
    rej_avail = isinstance(rej_auth, int)

    num_mismatches: List[str] = []
    for m in _SIGNAL_COUNT_RE.finditer(combined_text):
        kind = (m.group("kind1") or m.group("kind2") or "").lower()
        tok = (m.group("num1") or m.group("num2") or "").lower()
        val: Optional[int] = int(tok) if tok.isdigit() else _WORD_TO_INT.get(tok)
        if val is None:
            continue
        if kind == "accepted" and acc_avail and val != acc_auth:
            num_mismatches.append(f"accepted_signals_count mismatch: got {val}, expected {acc_auth}")
        if kind == "rejected" and rej_avail and val != rej_auth:
            num_mismatches.append(f"rejected_signals_count mismatch: got {val}, expected {rej_auth}")

    allowed_nums = {"404"}
    if acc_avail:
        allowed_nums.add(str(acc_auth))
    if rej_avail:
        allowed_nums.add(str(rej_auth))
    for part in re.findall(r"\d+", str(auth.get("session_date") or "")):
        allowed_nums.add(part)
        allowed_nums.add(str(int(part)))

    scrubbed = _HEX64_RE.sub("", combined_text)
    unexpected_nums = [t for t in _NUM_RE.findall(scrubbed) if t not in allowed_nums]

    numeric_consistency = {
        "status": "FAIL" if num_mismatches else ("REVIEW_REQUIRED" if unexpected_nums else "PASS"),
        "mismatches": num_mismatches,
        "unexpected_numbers": unexpected_nums,
    }

    has_fail = bool(invalid_keys or contradictions or num_mismatches)
    needs_review = bool(missing_evidence or unsupported_interps or unexpected_nums)

    if has_fail:
        eval_status = "FAIL"
        ev_status = "FAIL"
    elif needs_review:
        eval_status = "REVIEW_REQUIRED"
        ev_status = "REVIEW_REQUIRED"
    else:
        eval_status = "PASS"
        ev_status = "PASS"

    return {
        "schema_validation_status": "PASS",
        "evidence_validation_status": ev_status,
        "invalid_source_keys": sorted(set(invalid_keys)),
        "unsupported_interpretations": unsupported_interps,
        "missing_evidence": missing_evidence,
        "contradictions": contradictions,
        "numeric_consistency": numeric_consistency,
        "evaluation_status": eval_status,
        "review_required": eval_status in ("REVIEW_REQUIRED", "FAIL"),
        "evaluation_errors": errors,
    }
