"""Read-only, deterministic NSE Delivery Participation Intelligence module.

Computes delivery participation metrics, data-quality validation, historical comparisons,
and neutral descriptive market-context observations using Python standard library only.
Does not infer institutional intent, modify frozen C_Baseline_Uptrend, or alter trading decisions.
"""

from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_FORMATS = ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%d%m%Y")
_NULL_TOKENS = frozenset({"", "-", "na", "n/a", "null", "none"})
DEFAULT_SOURCE_PCT_TOLERANCE = 0.05
DEFAULT_COMPARISON_TOLERANCE = 1e-9


def normalize_session_date(raw_date: Any) -> Optional[str]:
    """Parse common NSE date formats into ISO YYYY-MM-DD, or return None if invalid."""
    if not isinstance(raw_date, str):
        return None
    clean = raw_date.strip()
    if not clean:
        return None
    if _ISO_DATE_RE.match(clean):
        try:
            return datetime.strptime(clean, "%Y-%m-%d").date().isoformat()
        except ValueError:
            return None
    for fmt in _DATE_FORMATS[1:]:
        try:
            return datetime.strptime(clean, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_optional_int(raw_val: Any) -> Tuple[Optional[int], str]:
    """Parse a non-boolean integer quantity, returning (value, status)."""
    if raw_val is None or isinstance(raw_val, bool):
        return None, "MISSING"
    if isinstance(raw_val, int):
        return raw_val, "OK"
    if isinstance(raw_val, float):
        if math.isnan(raw_val) or math.isinf(raw_val):
            return None, "INVALID"
        if raw_val.is_integer():
            return int(raw_val), "OK"
        return None, "INVALID"
    s = str(raw_val).strip().replace(",", "")
    if s.lower() in _NULL_TOKENS:
        return None, "MISSING"
    try:
        f = float(s)
        if math.isnan(f) or math.isinf(f):
            return None, "INVALID"
        if f.is_integer():
            return int(f), "OK"
        return None, "INVALID"
    except ValueError:
        return None, "INVALID"


def _parse_optional_float(raw_val: Any) -> Tuple[Optional[float], str]:
    """Parse a non-boolean finite float value, returning (value, status)."""
    if raw_val is None or isinstance(raw_val, bool):
        return None, "MISSING"
    if isinstance(raw_val, (int, float)):
        f = float(raw_val)
        return (None, "INVALID") if (math.isnan(f) or math.isinf(f)) else (f, "OK")
    s = str(raw_val).strip().replace(",", "").rstrip("%")
    if s.lower() in _NULL_TOKENS:
        return None, "MISSING"
    try:
        f = float(s)
        return (None, "INVALID") if (math.isnan(f) or math.isinf(f)) else (f, "OK")
    except ValueError:
        return None, "INVALID"


def resolve_symbol_isin_mapping(
    symbol: Optional[str],
    symbol_to_isin: Optional[Mapping[str, Any]],
) -> Tuple[Optional[str], str]:
    """Resolve symbol -> ISIN safely; reject ambiguous 1-to-many mappings instead of guessing."""
    if not symbol or not symbol_to_isin:
        return None, "UNAVAILABLE"
    mapped = symbol_to_isin.get(symbol)
    if mapped is None:
        return None, "UNAVAILABLE"
    if isinstance(mapped, str):
        candidates = [tok.strip() for tok in mapped.split(",") if tok.strip()]
    elif isinstance(mapped, (list, tuple, set, frozenset)):
        candidates = sorted({str(tok).strip() for tok in mapped if str(tok).strip()})
    else:
        return None, "UNAVAILABLE"
    unique_candidates = sorted(set(candidates))
    if not unique_candidates:
        return None, "UNAVAILABLE"
    if len(unique_candidates) > 1:
        return None, "AMBIGUOUS"
    return unique_candidates[0], "OK"


def parse_sec_bhavdata_full_csv(
    csv_text: str,
    *,
    source_file: Optional[str] = None,
    symbol_to_isin: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Parse NSE sec_bhavdata_full CSV text into raw delivery records preserving provenance."""
    records: List[Dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(csv_text))
    for row in reader:
        norm_row = {(k or "").strip().upper(): (v or "").strip() for k, v in row.items()}
        sym = norm_row.get("SYMBOL", "")
        series = norm_row.get("SERIES", "")
        raw_date = norm_row.get("DATE1") or norm_row.get("TRADDT") or norm_row.get("DATE") or ""
        csv_isin = norm_row.get("ISIN")
        if csv_isin:
            isin: Optional[str] = csv_isin
            isin_status = "OK"
        else:
            isin, isin_status = resolve_symbol_isin_mapping(sym or None, symbol_to_isin)
        records.append({
            "date": raw_date,
            "isin": isin,
            "isin_mapping_status": isin_status,
            "symbol": sym or None,
            "series": series or None,
            "traded_qty": norm_row.get("TTL_TRD_QNTY", ""),
            "deliverable_qty": norm_row.get("DELIV_QTY", ""),
            "source_delivery_pct": norm_row.get("DELIV_PER", "") or None,
            "source_file": source_file,
            "source_format": "NSE_SEC_BHAVDATA_FULL_CSV",
        })
    return records


def parse_nse_mto_dat_with_diagnostics(
    dat_text: str,
    *,
    session_date: Optional[str] = None,
    source_file: Optional[str] = None,
    symbol_to_isin: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Parse NSE MTO_*.DAT text into records plus line-level diagnostics."""
    records: List[Dict[str, Any]] = []
    diagnostics: List[Dict[str, Any]] = []
    blank_lines = 0
    inferred_date = session_date

    for lineno, line in enumerate(dat_text.splitlines(), start=1):
        if not line.strip():
            blank_lines += 1
            continue
        parts = [p.strip() for p in line.split(",")]
        rec_type = parts[0]

        if rec_type == "10":
            found_dt = None
            for tok in parts[1:4]:
                if normalize_session_date(tok) is not None:
                    found_dt = tok
                    break
            if inferred_date is None and found_dt is not None:
                inferred_date = found_dt
            elif found_dt is None and session_date is None:
                diagnostics.append({
                    "line_number": lineno,
                    "record_type": "10",
                    "reason": "MALFORMED_HEADER_DATE",
                })
            continue

        if rec_type == "30":
            continue

        if rec_type != "20":
            diagnostics.append({
                "line_number": lineno,
                "record_type": rec_type or "EMPTY",
                "reason": "UNKNOWN_RECORD_TYPE",
            })
            continue

        if len(parts) < 7:
            diagnostics.append({
                "line_number": lineno,
                "record_type": "20",
                "reason": "TRUNCATED_TYPE_20_ROW",
                "field_count": len(parts),
            })
            continue

        if len(parts) > 7:
            diagnostics.append({
                "line_number": lineno,
                "record_type": "20",
                "reason": "EXTRA_FIELDS_IGNORED",
                "extra_field_count": len(parts) - 7,
            })

        sym = parts[2]
        series = parts[3]
        raw_trd = parts[4]
        raw_deliv = parts[5]
        raw_pct = parts[6]

        row_issues: List[str] = []
        if not sym:
            row_issues.append("MISSING_SYMBOL")
        if not series:
            row_issues.append("MISSING_SERIES")
        _, trd_st = _parse_optional_int(raw_trd)
        _, deliv_st = _parse_optional_int(raw_deliv)
        if trd_st == "INVALID" or deliv_st == "INVALID":
            row_issues.append("INVALID_NUMERIC_FIELD")

        if row_issues:
            diagnostics.append({
                "line_number": lineno,
                "record_type": "20",
                "reason": ",".join(row_issues),
                "symbol": sym or None,
            })

        isin, isin_status = resolve_symbol_isin_mapping(sym or None, symbol_to_isin)
        records.append({
            "date": inferred_date,
            "isin": isin,
            "isin_mapping_status": isin_status,
            "symbol": sym or None,
            "series": series or None,
            "traded_qty": raw_trd,
            "deliverable_qty": raw_deliv,
            "source_delivery_pct": raw_pct or None,
            "source_file": source_file,
            "source_format": "NSE_MTO_DAT",
            "line_number": lineno,
        })

    return {
        "records": records,
        "diagnostics": diagnostics,
        "blank_lines": blank_lines,
        "session_date": normalize_session_date(inferred_date),
        "source_file": source_file or "UNAVAILABLE",
        "source_format": "NSE_MTO_DAT",
    }


def parse_nse_mto_dat(
    dat_text: str,
    *,
    session_date: Optional[str] = None,
    source_file: Optional[str] = None,
    symbol_to_isin: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Backward-compatible wrapper returning parsed MTO records list."""
    return parse_nse_mto_dat_with_diagnostics(
        dat_text,
        session_date=session_date,
        source_file=source_file,
        symbol_to_isin=symbol_to_isin,
    )["records"]


def validate_and_compute_delivery_record(
    record: Mapping[str, Any],
    *,
    source_pct_tolerance: float = DEFAULT_SOURCE_PCT_TOLERANCE,
) -> Dict[str, Any]:
    """Validate one raw delivery record, compute full-precision delivery ratio, and verify source percentage."""
    raw_date = record.get("date")
    iso_date = normalize_session_date(raw_date)
    isin = str(record["isin"]).strip() if record.get("isin") else None
    isin_mapping_status = str(record.get("isin_mapping_status") or ("OK" if isin else "UNAVAILABLE"))
    symbol = str(record["symbol"]).strip() if record.get("symbol") else None
    series = str(record["series"]).strip() if record.get("series") else None
    source_file = str(record["source_file"]).strip() if record.get("source_file") else "UNAVAILABLE"
    source_format = str(record.get("source_format") or "NORMALIZED_DELIVERY_RECORD")

    traded_qty, traded_st = _parse_optional_int(record.get("traded_qty"))
    deliv_qty, deliv_st = _parse_optional_int(record.get("deliverable_qty"))
    raw_source_pct = record.get("source_delivery_pct")
    parsed_src_pct, src_pct_parse_st = _parse_optional_float(raw_source_pct)

    missing_reasons: List[str] = []
    quality_flags: List[str] = []

    if iso_date is None:
        missing_reasons.append("INVALID_OR_MISSING_DATE")
    if isin_mapping_status == "AMBIGUOUS":
        quality_flags.append("AMBIGUOUS_SYMBOL_TO_ISIN")
        quality_flags.append("ISIN_UNAVAILABLE")
    elif not isin:
        quality_flags.append("ISIN_UNAVAILABLE")
    if not isin and not symbol:
        missing_reasons.append("MISSING_SECURITY_IDENTITY")
    if traded_st == "MISSING":
        missing_reasons.append("MISSING_TRADED_QTY")
    elif traded_st == "INVALID":
        missing_reasons.append("INVALID_TRADED_QTY")
    if deliv_st == "MISSING":
        missing_reasons.append("MISSING_DELIVERABLE_QTY")
    elif deliv_st == "INVALID":
        missing_reasons.append("INVALID_DELIVERABLE_QTY")

    raw_delivery_pct: Optional[float] = None
    delivery_pct: Optional[float] = None
    validation_status = "VALID"

    if missing_reasons:
        validation_status = "INVALID_RECORD"
    elif traded_qty is not None and traded_qty < 0:
        quality_flags.append("NEGATIVE_TRADED_QTY")
        validation_status = "INVALID_NEGATIVE_QUANTITY"
    elif deliv_qty is not None and deliv_qty < 0:
        quality_flags.append("NEGATIVE_DELIVERABLE_QTY")
        validation_status = "INVALID_NEGATIVE_QUANTITY"
    elif traded_qty == 0:
        quality_flags.append("ZERO_TRADED_QTY")
        validation_status = "UNAVAILABLE_ZERO_TRADED_QTY"
    elif traded_qty is not None and deliv_qty is not None and deliv_qty > traded_qty:
        quality_flags.append("DELIVERABLE_EXCEEDS_TRADED")
        validation_status = "INVALID_DELIVERABLE_EXCEEDS_TRADED"
    elif traded_qty is not None and deliv_qty is not None:
        raw_delivery_pct = (deliv_qty / traded_qty) * 100.0
        delivery_pct = round(raw_delivery_pct, 4)

    # Compare source-reported percentage against full-precision calculated percentage
    src_pct_diff: Optional[float] = None
    if src_pct_parse_st == "MISSING":
        src_pct_status = "UNAVAILABLE"
    elif src_pct_parse_st == "INVALID":
        src_pct_status = "INVALID"
        quality_flags.append("INVALID_SOURCE_DELIVERY_PCT")
    elif raw_delivery_pct is None or parsed_src_pct is None:
        src_pct_status = "UNVERIFIABLE_NO_CALCULATED_PCT"
    else:
        src_pct_diff = round(abs(parsed_src_pct - raw_delivery_pct), 6)
        if src_pct_diff <= source_pct_tolerance:
            src_pct_status = "MATCH"
        else:
            src_pct_status = "DISCREPANCY"
            quality_flags.append("SOURCE_DELIVERY_PCT_DISCREPANCY")

    limitations: List[str] = []
    if isin_mapping_status == "AMBIGUOUS":
        limitations.append("Ambiguous symbol-to-ISIN mapping rejected; static mapping cannot disambiguate.")
    elif not isin:
        limitations.append("ISIN unavailable; matched by symbol only (static mapping limitation for symbol renames).")

    identity_key = f"ISIN:{isin}" if isin else (f"SYMBOL:{symbol}" if symbol else "UNKNOWN")
    return {
        "identity_key": identity_key,
        "isin": isin,
        "isin_mapping_status": isin_mapping_status,
        "symbol": symbol,
        "series": series,
        "session_date": iso_date,
        "traded_qty": traded_qty,
        "deliverable_qty": deliv_qty,
        "raw_delivery_pct": raw_delivery_pct,
        "delivery_percentage": delivery_pct,
        "source_delivery_pct_status": src_pct_status,
        "source_delivery_pct_diff": src_pct_diff,
        "validation_status": validation_status,
        "missing_field_reasons": sorted(set(missing_reasons)),
        "duplicate_record_status": "UNIQUE",
        "quality_flags": sorted(set(quality_flags)),
        "provenance": {
            "source_file": source_file,
            "source_format": source_format,
            "source_delivery_pct": raw_source_pct,
            "secondary_sources": [],
            "limitations": limitations,
        },
    }


def consolidate_delivery_records(
    records: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[Tuple[str, str, str], Dict[str, Any]], List[Dict[str, Any]]]:
    """Validate and deduplicate records keyed by (identity_key, session_date, series) with permanent conflict tracking."""
    accepted: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    conflicted_keys: set[Tuple[str, str, str]] = set()
    excluded: List[Dict[str, Any]] = []

    for raw in records:
        rec = validate_and_compute_delivery_record(raw)
        if rec["validation_status"] != "VALID" or rec["session_date"] is None:
            excluded.append(rec)
            continue

        key = (rec["identity_key"], rec["session_date"], str(rec["series"] or ""))
        if key in conflicted_keys:
            rec["validation_status"] = "CONFLICTING_DUPLICATES"
            rec["raw_delivery_pct"] = None
            rec["delivery_percentage"] = None
            rec["duplicate_record_status"] = "CONFLICTING_DUPLICATES"
            rec["quality_flags"] = sorted(set(rec["quality_flags"] + ["CONFLICTING_DUPLICATES"]))
            excluded.append(rec)
            continue

        if key not in accepted:
            accepted[key] = rec
            continue

        existing = accepted[key]
        if existing["traded_qty"] == rec["traded_qty"] and existing["deliverable_qty"] == rec["deliverable_qty"]:
            existing["duplicate_record_status"] = "EXACT_DUPLICATE_DEDUPLICATED"
            if "EXACT_DUPLICATE_DEDUPLICATED" not in existing["quality_flags"]:
                existing["quality_flags"] = sorted(set(existing["quality_flags"] + ["EXACT_DUPLICATE_DEDUPLICATED"]))
            sec_src = rec["provenance"]["source_file"]
            prim_src = existing["provenance"]["source_file"]
            if sec_src and sec_src != prim_src and sec_src not in existing["provenance"]["secondary_sources"]:
                existing["provenance"]["secondary_sources"].append(sec_src)
        else:
            conflicted_keys.add(key)
            existing["validation_status"] = "CONFLICTING_DUPLICATES"
            existing["raw_delivery_pct"] = None
            existing["delivery_percentage"] = None
            existing["duplicate_record_status"] = "CONFLICTING_DUPLICATES"
            existing["quality_flags"] = sorted(set(existing["quality_flags"] + ["CONFLICTING_DUPLICATES"]))
            excluded.append(accepted.pop(key))

            rec["validation_status"] = "CONFLICTING_DUPLICATES"
            rec["raw_delivery_pct"] = None
            rec["delivery_percentage"] = None
            rec["duplicate_record_status"] = "CONFLICTING_DUPLICATES"
            rec["quality_flags"] = sorted(set(rec["quality_flags"] + ["CONFLICTING_DUPLICATES"]))
            excluded.append(rec)

    return accepted, excluded


def evaluate_delivery_history(
    identity_key: str,
    records: Sequence[Mapping[str, Any]],
    session_date: str,
    *,
    series: str = "EQ",
    trailing_window: int = 20,
    expected_session_dates: Optional[Sequence[str]] = None,
    comparison_tolerance: float = DEFAULT_COMPARISON_TOLERANCE,
) -> Dict[str, Any]:
    """Compute causal delivery participation measurements, full-precision comparisons, and neutral labels."""
    target_date = normalize_session_date(session_date)
    if target_date is None:
        return {
            "identity_key": identity_key,
            "session_date": None,
            "series": series,
            "raw_measurements": {"valid_observations": 0, "excluded_observations": len(records)},
            "derived_comparisons": {},
            "interpretation_labels": ["INVALID_SESSION_DATE"],
            "data_quality_flags": ["INVALID_OR_MISSING_DATE"],
            "provenance": {"source_file": "UNAVAILABLE"},
        }

    accepted, excluded = consolidate_delivery_records(records)
    matching_valid = sorted(
        (
            rec
            for (idk, dt, ser), rec in accepted.items()
            if idk == identity_key and ser == series and dt <= target_date
        ),
        key=lambda r: r["session_date"],
    )
    matching_excluded = [
        rec
        for rec in excluded
        if rec["identity_key"] == identity_key
        and str(rec["series"] or "") == series
        and (rec["session_date"] is None or rec["session_date"] <= target_date)
    ]

    dq_flags: List[str] = []
    if matching_excluded:
        dq_flags.extend(f for rec in matching_excluded for f in rec["quality_flags"] + [rec["validation_status"]])

    calendar_verified = expected_session_dates is not None
    if expected_session_dates is not None:
        causal_cal = sorted({d for d in expected_session_dates if d <= target_date})
        present_dates = {r["session_date"] for r in matching_valid}
        if any(d not in present_dates for d in causal_cal[-trailing_window:]):
            dq_flags.append("MISSING_EXPECTED_SESSIONS")
    else:
        dq_flags.append("UNVERIFIED_SESSION_CONTINUITY")

    current_rec = next((r for r in matching_valid if r["session_date"] == target_date), None)
    prior_recs = [r for r in matching_valid if r["session_date"] < target_date]

    if current_rec is None:
        return {
            "identity_key": identity_key,
            "session_date": target_date,
            "series": series,
            "raw_measurements": {
                "current_traded_qty": None,
                "current_deliverable_qty": None,
                "current_delivery_pct": None,
                "previous_date": prior_recs[-1]["session_date"] if prior_recs else None,
                "previous_delivery_pct": prior_recs[-1]["delivery_percentage"] if prior_recs else None,
                "valid_observations": len(matching_valid),
                "excluded_observations": len(matching_excluded),
            },
            "derived_comparisons": {
                "abs_pct_point_change": None,
                "trailing_avg_delivery_pct": None,
                "vs_trailing_avg_pct_points": None,
                "trailing_window": trailing_window,
            },
            "interpretation_labels": ["DELIVERY_DATA_UNAVAILABLE"],
            "data_quality_flags": sorted(set(dq_flags + ["MISSING_SESSION_DELIVERY_RECORD"])),
            "provenance": {
                "calendar_verified": calendar_verified,
                "source_file": "UNAVAILABLE",
            },
        }

    curr_raw = current_rec["raw_delivery_pct"]
    curr_pct = current_rec["delivery_percentage"]
    prev_rec = prior_recs[-1] if prior_recs else None
    prev_raw = prev_rec["raw_delivery_pct"] if prev_rec else None
    prev_pct = prev_rec["delivery_percentage"] if prev_rec else None
    abs_change = round(curr_raw - prev_raw, 4) if (curr_raw is not None and prev_raw is not None) else None

    has_missing_expected = "MISSING_EXPECTED_SESSIONS" in dq_flags
    vs_avg_raw: Optional[float] = None
    if len(prior_recs) >= trailing_window and not has_missing_expected:
        window_recs = prior_recs[-trailing_window:]
        trailing_avg_raw = sum(r["raw_delivery_pct"] for r in window_recs) / len(window_recs)
        trailing_avg: Optional[float] = round(trailing_avg_raw, 4)
        if curr_raw is not None:
            vs_avg_raw = curr_raw - trailing_avg_raw
            vs_avg: Optional[float] = round(vs_avg_raw, 4)
        else:
            vs_avg = None
    else:
        trailing_avg = None
        vs_avg = None
        dq_flags.append("INSUFFICIENT_HISTORY_FOR_TRAILING_AVG")

    labels: List[str] = []
    if vs_avg_raw is not None:
        if vs_avg_raw > comparison_tolerance:
            labels.append("ABOVE_RECENT_AVERAGE")
        elif vs_avg_raw < -comparison_tolerance:
            labels.append("BELOW_RECENT_AVERAGE")
        else:
            labels.append("AT_RECENT_AVERAGE")
    else:
        labels.append("INSUFFICIENT_HISTORY")

    dq_flags.extend(current_rec["quality_flags"])

    return {
        "identity_key": identity_key,
        "isin": current_rec["isin"],
        "symbol": current_rec["symbol"],
        "session_date": target_date,
        "series": series,
        "raw_measurements": {
            "current_traded_qty": current_rec["traded_qty"],
            "current_deliverable_qty": current_rec["deliverable_qty"],
            "current_delivery_pct": curr_pct,
            "previous_date": prev_rec["session_date"] if prev_rec else None,
            "previous_delivery_pct": prev_pct,
            "valid_observations": len(matching_valid),
            "excluded_observations": len(matching_excluded),
        },
        "derived_comparisons": {
            "abs_pct_point_change": abs_change,
            "trailing_avg_delivery_pct": trailing_avg,
            "vs_trailing_avg_pct_points": vs_avg,
            "trailing_window": trailing_window,
            "comparison_tolerance": comparison_tolerance,
        },
        "interpretation_labels": labels,
        "data_quality_flags": sorted(set(dq_flags)),
        "provenance": {
            "calendar_verified": calendar_verified,
            **current_rec["provenance"],
        },
    }


def combine_delivery_with_market_context(
    delivery_report: Mapping[str, Any],
    *,
    ohlcv_bar: Optional[Mapping[str, Any]] = None,
    prev_close: Optional[float] = None,
    breakout_candidate: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Produce neutral descriptive observations combining delivery participation with price/breakout context."""
    raw = delivery_report.get("raw_measurements") or {}
    comp = delivery_report.get("derived_comparisons") or {}
    labels = set(delivery_report.get("interpretation_labels") or [])

    curr_pct = raw.get("current_delivery_pct")
    abs_change = comp.get("abs_pct_point_change")

    price_direction = "UNAVAILABLE"
    if isinstance(ohlcv_bar, Mapping) and prev_close is not None and prev_close > 0:
        try:
            c = float(ohlcv_bar["close"])
            if c > prev_close:
                price_direction = "RISING"
            elif c < prev_close:
                price_direction = "FALLING"
            else:
                price_direction = "UNCHANGED"
        except (KeyError, TypeError, ValueError):
            price_direction = "UNAVAILABLE"

    breakout_state = (
        str(breakout_candidate.get("breakout_state") or "UNAVAILABLE")
        if isinstance(breakout_candidate, Mapping)
        else "UNAVAILABLE"
    )

    observations: List[str] = []
    if curr_pct is None:
        if breakout_state == "CONFIRMED_BREAKOUT":
            observations.append("BREAKOUT_PRESENT_DELIVERY_UNAVAILABLE")
        else:
            observations.append("DELIVERY_DATA_UNAVAILABLE")
    else:
        if price_direction == "RISING":
            if "ABOVE_RECENT_AVERAGE" in labels:
                observations.append("PRICE_RISING_WITH_ABOVE_AVG_DELIVERY")
            elif "BELOW_RECENT_AVERAGE" in labels:
                observations.append("PRICE_RISING_WITH_BELOW_AVG_DELIVERY")
        elif price_direction == "FALLING" and abs_change is not None and abs_change > 0:
            observations.append("PRICE_FALLING_WITH_INCREASING_DELIVERY")

        if breakout_state == "CONFIRMED_BREAKOUT":
            if "ABOVE_RECENT_AVERAGE" in labels:
                observations.append("CONFIRMED_BREAKOUT_WITH_ABOVE_AVG_DELIVERY")
            elif "BELOW_RECENT_AVERAGE" in labels:
                observations.append("CONFIRMED_BREAKOUT_WITH_BELOW_AVG_DELIVERY")

    return {
        "identity_key": delivery_report.get("identity_key"),
        "session_date": delivery_report.get("session_date"),
        "price_direction": price_direction,
        "breakout_state": breakout_state,
        "delivery_percentage": curr_pct,
        "descriptive_observations": observations,
        "limitations": [
            "Delivery percentage measures settled-vs-traded share ratio only; it does not identify buyer/seller identity, order flow, or institutional intent.",
        ],
    }
