"""Deterministic explicit date extractor for natural-language research questions.

Uses Python standard library only (`re`, `datetime`) with strict calendar
validation. Never resolves relative dates against the system clock and never
invents missing dates.

Supported explicit formats:
- ISO: YYYY-MM-DD (e.g. "2026-12-15")
- Day Month Year: DD Month YYYY / DD Mon YYYY (e.g. "15 December 2026")
- Month Day, Year: Month DD, YYYY / Mon DD YYYY (e.g. "December 15, 2026")
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import List, Optional, Tuple, TypedDict

_MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH_PATTERN = "|".join(sorted(_MONTHS.keys(), key=len, reverse=True))

_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DMY_DATE_RE = re.compile(rf"\b(\d{{1,2}})\s+({_MONTH_PATTERN})\s+(\d{{4}})\b", re.IGNORECASE)
_MDY_DATE_RE = re.compile(rf"\b({_MONTH_PATTERN})\s+(\d{{1,2}}),?\s+(\d{{4}})\b", re.IGNORECASE)
_RELATIVE_DATE_RE = re.compile(
    r"\b(today|yesterday|tomorrow|last\s+(?:week|month|trading\s+day|monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b",
    re.IGNORECASE,
)


class DateExtractionResult(TypedDict):
    """Structured result of deterministic explicit-date extraction."""

    status: str  # VALID | NOT_PRESENT | INVALID | CONFLICTING | UNSUPPORTED_RELATIVE
    normalized_date: Optional[str]
    matched_expressions: List[str]
    error: Optional[str]


def _validate_ymd(year: int, month: int, day: int) -> Optional[str]:
    try:
        dt = datetime(year, month, day)
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return None


def extract_explicit_date(question: str) -> DateExtractionResult:
    """Extract and strictly validate explicit dates from a user question."""
    if not isinstance(question, str) or not question.strip():
        return {
            "status": "NOT_PRESENT",
            "normalized_date": None,
            "matched_expressions": [],
            "error": None,
        }

    candidates: List[Tuple[str, Optional[str]]] = []

    for m in _ISO_DATE_RE.finditer(question):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        candidates.append((m.group(0), _validate_ymd(y, mo, d)))

    for m in _DMY_DATE_RE.finditer(question):
        d = int(m.group(1))
        mo = _MONTHS[m.group(2).lower()]
        y = int(m.group(3))
        candidates.append((m.group(0), _validate_ymd(y, mo, d)))

    for m in _MDY_DATE_RE.finditer(question):
        mo = _MONTHS[m.group(1).lower()]
        d = int(m.group(2))
        y = int(m.group(3))
        candidates.append((m.group(0), _validate_ymd(y, mo, d)))

    matched_exprs = [expr for expr, _ in candidates]
    invalid_exprs = [expr for expr, norm in candidates if norm is None]
    valid_norms = sorted({norm for _, norm in candidates if norm is not None})

    if invalid_exprs:
        return {
            "status": "INVALID",
            "normalized_date": None,
            "matched_expressions": matched_exprs,
            "error": f"Invalid calendar date expression(s): {invalid_exprs}",
        }

    if len(valid_norms) > 1:
        return {
            "status": "CONFLICTING",
            "normalized_date": None,
            "matched_expressions": matched_exprs,
            "error": f"Multiple distinct explicit dates found: {valid_norms}",
        }

    if len(valid_norms) == 1:
        return {
            "status": "VALID",
            "normalized_date": valid_norms[0],
            "matched_expressions": matched_exprs,
            "error": None,
        }

    rel_matches = [m.group(0) for m in _RELATIVE_DATE_RE.finditer(question)]
    if rel_matches:
        return {
            "status": "UNSUPPORTED_RELATIVE",
            "normalized_date": None,
            "matched_expressions": rel_matches,
            "error": f"Relative date expression(s) not supported without explicit YYYY-MM-DD date: {rel_matches}",
        }

    return {
        "status": "NOT_PRESENT",
        "normalized_date": None,
        "matched_expressions": [],
        "error": None,
    }
