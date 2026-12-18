"""Read-only, deterministic Historical F&O Open Interest Intelligence Engine.

Operates on NSE FO UDiFF-compatible contract records using Python standard library only.
Strictly separates futures (IDF/STF) from options (IDO/STO) and isolates expiries.
Does not infer institutional intent or alter trading decisions, shortlist, or setup scoring.
"""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


FUTURES_TYPES = frozenset({"IDF", "STF"})
OPTIONS_TYPES = frozenset({"IDO", "STO"})
SUPPORTED_INSTRUMENT_TYPES = FUTURES_TYPES | OPTIONS_TYPES
SUPPORTED_OPTION_TYPES = frozenset({"CE", "PE"})
KNOWN_OI_UNITS = frozenset({"SHARES", "UNITS", "CONTRACTS", "LOTS"})
ROLLOVER_WINDOW_DAYS = 3

NEUTRAL_DISCLOSURES: Tuple[str, ...] = (
    "Open interest measures outstanding contracts; every open contract has both a long and a short side.",
    "Rising OI alone does not establish bullish or bearish trader intent.",
    "Price/OI quadrants are descriptive heuristics, not verified participant positioning.",
    "PCR and strike OI concentrations are descriptive only, not standalone directional predictions or guaranteed support/resistance.",
    "Expiry and rollover windows can distort individual contract OI; missing data is never treated as zero.",
)


def _parse_iso_date(raw_val: Any) -> Optional[date]:
    if isinstance(raw_val, date) and not isinstance(raw_val, datetime):
        return raw_val
    if not isinstance(raw_val, str):
        return None
    clean = raw_val.strip()
    if not clean:
        return None
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(clean, fmt).date()
        except ValueError:
            continue
    return None


def _parse_optional_int(raw_val: Any) -> Tuple[Optional[int], str]:
    if raw_val is None or isinstance(raw_val, bool):
        return None, "MISSING"
    if isinstance(raw_val, int):
        return raw_val, "OK"
    if isinstance(raw_val, float):
        if math.isnan(raw_val) or math.isinf(raw_val) or not raw_val.is_integer():
            return None, "INVALID"
        return int(raw_val), "OK"
    s = str(raw_val).strip().replace(",", "")
    if not s or s.lower() in {"-", "na", "n/a", "null", "none"}:
        return None, "MISSING"
    try:
        f = float(s)
        if math.isnan(f) or math.isinf(f) or not f.is_integer():
            return None, "INVALID"
        return int(f), "OK"
    except ValueError:
        return None, "INVALID"


def _parse_optional_float(raw_val: Any) -> Tuple[Optional[float], str]:
    if raw_val is None or isinstance(raw_val, bool):
        return None, "MISSING"
    if isinstance(raw_val, (int, float)):
        f = float(raw_val)
        return (None, "INVALID") if (math.isnan(f) or math.isinf(f)) else (f, "OK")
    s = str(raw_val).strip().replace(",", "")
    if not s or s.lower() in {"-", "na", "n/a", "null", "none"}:
        return None, "MISSING"
    try:
        f = float(s)
        return (None, "INVALID") if (math.isnan(f) or math.isinf(f)) else (f, "OK")
    except ValueError:
        return None, "INVALID"


def validate_and_normalize_fo_record(record: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate and normalize one historical F&O contract record without fabricating missing fields."""
    raw_exchange = record.get("exchange")
    if raw_exchange is None or isinstance(raw_exchange, bool):
        exchange: Optional[str] = None
    else:
        ex_clean = str(raw_exchange).strip().upper()
        exchange = ex_clean if ex_clean else None
    underlying = str(record.get("underlying_symbol") or record.get("symbol") or "").strip().upper()
    inst_type = str(record.get("instrument_type") or record.get("inst_type") or "").strip().upper()

    sess_d = _parse_iso_date(record.get("session_date") or record.get("date"))
    exp_d = _parse_iso_date(record.get("expiry_date") or record.get("expiry"))

    raw_strike = record.get("strike_price") if "strike_price" in record else record.get("strike")
    strike_val, strike_st = _parse_optional_float(raw_strike)
    opt_raw = record.get("option_type")
    opt_type = str(opt_raw).strip().upper() if opt_raw not in (None, "") else None

    oi_val, oi_st = _parse_optional_int(record.get("oi"))
    coi_val, coi_st = _parse_optional_int(record.get("change_in_oi"))
    vol_val, vol_st = _parse_optional_int(record.get("volume"))

    fut_price, fut_price_st = _parse_optional_float(
        record.get("futures_price") if "futures_price" in record else (record.get("settle_price") or record.get("close"))
    )
    und_price, und_price_st = _parse_optional_float(record.get("underlying_price"))

    raw_unit = record.get("oi_unit")
    if raw_unit is None or str(raw_unit).strip() == "":
        oi_unit = "UNKNOWN"
        oi_unit_status = "UNAVAILABLE"
    else:
        u_norm = str(raw_unit).strip().upper()
        if u_norm in KNOWN_OI_UNITS:
            oi_unit = u_norm
            oi_unit_status = "KNOWN"
        else:
            oi_unit = u_norm
            oi_unit_status = "UNKNOWN"

    lot_size, lot_st = _parse_optional_int(record.get("lot_size"))
    if lot_st != "OK" or (lot_size is not None and lot_size <= 0):
        lot_size = None
    token_raw = record.get("instrument_token") or record.get("token")
    instrument_token = str(token_raw).strip() if token_raw not in (None, "") else None

    source_file = str(record.get("source_file") or "").strip() or "UNAVAILABLE"
    source_format = str(record.get("source_format") or "NORMALIZED_FO_RECORD").strip()

    errors: List[str] = []
    quality_flags: List[str] = []

    if not exchange or record.get("exchange_status") == "UNAVAILABLE":
        errors.append("MISSING_EXCHANGE")
    if not underlying:
        errors.append("MISSING_UNDERLYING_SYMBOL")
    if inst_type not in SUPPORTED_INSTRUMENT_TYPES:
        errors.append("INVALID_INSTRUMENT_TYPE")
    if sess_d is None:
        errors.append("INVALID_OR_MISSING_SESSION_DATE")
    if exp_d is None:
        errors.append("INVALID_OR_MISSING_EXPIRY_DATE")
    if sess_d is not None and exp_d is not None and exp_d < sess_d:
        errors.append("EXPIRED_CONTRACT")

    if inst_type in FUTURES_TYPES:
        if strike_st != "MISSING" or opt_type is not None:
            errors.append("FUTURES_MUST_NOT_HAVE_STRIKE_OR_OPTION_TYPE")
    elif inst_type in OPTIONS_TYPES:
        if strike_st != "OK" or strike_val is None or strike_val <= 0:
            errors.append("INVALID_OR_MISSING_OPTION_STRIKE")
        if opt_type not in SUPPORTED_OPTION_TYPES:
            errors.append("INVALID_OR_MISSING_OPTION_TYPE")

    if oi_st == "MISSING":
        errors.append("MISSING_OI")
    elif oi_st == "INVALID":
        errors.append("INVALID_OI")
    elif oi_val is not None and oi_val < 0:
        errors.append("NEGATIVE_OI")

    if coi_st == "INVALID":
        errors.append("INVALID_CHANGE_IN_OI")
    elif coi_st == "MISSING":
        quality_flags.append("MISSING_CHANGE_IN_OI")

    if vol_st == "INVALID":
        errors.append("INVALID_VOLUME")
    elif vol_st == "MISSING":
        quality_flags.append("MISSING_VOLUME")
    elif vol_val is not None and vol_val < 0:
        errors.append("NEGATIVE_VOLUME")

    if oi_unit_status != "KNOWN":
        quality_flags.append("OI_UNIT_UNVERIFIED")

    if fut_price_st == "INVALID":
        errors.append("INVALID_FUTURES_PRICE")
    elif fut_price_st == "OK" and fut_price is not None and fut_price < 0:
        errors.append("NEGATIVE_FUTURES_PRICE")

    validation_status = "VALID" if not errors else errors[0]
    sess_iso = sess_d.isoformat() if sess_d else None
    exp_iso = exp_d.isoformat() if exp_d else None
    canonical_id = (
        (
            exchange,
            underlying,
            inst_type,
            exp_iso or "",
            float(strike_val) if (inst_type in OPTIONS_TYPES and strike_val is not None) else None,
            opt_type if inst_type in OPTIONS_TYPES else None,
        )
        if not errors
        else None
    )

    return {
        "canonical_contract_id": canonical_id,
        "exchange": exchange,
        "underlying_symbol": underlying or None,
        "instrument_type": inst_type or None,
        "expiry_date": exp_iso,
        "strike_price": float(strike_val) if (inst_type in OPTIONS_TYPES and strike_val is not None) else None,
        "option_type": opt_type if inst_type in OPTIONS_TYPES else None,
        "session_date": sess_iso,
        "oi": oi_val if validation_status == "VALID" else None,
        "raw_oi": oi_val,
        "oi_unit": oi_unit,
        "oi_unit_status": oi_unit_status,
        "change_in_oi": coi_val,
        "volume": vol_val,
        "futures_price": fut_price if (fut_price_st == "OK" and (fut_price is None or fut_price >= 0)) else None,
        "underlying_price": und_price if und_price_st == "OK" else None,
        "validation_status": validation_status,
        "validation_errors": errors,
        "quality_flags": sorted(set(quality_flags)),
        "duplicate_record_status": "UNIQUE",
        "provenance": {
            "source_file": source_file,
            "source_format": source_format,
            "lot_size": lot_size,
            "instrument_token": instrument_token,
            "secondary_sources": [],
        },
    }


def consolidate_fo_records(
    records: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[Tuple[Any, ...], Dict[str, Any]], List[Dict[str, Any]]]:
    """Deduplicate F&O records by (canonical_contract_id, session_date) with permanent conflict tracking."""
    accepted: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    conflicted_keys: set[Tuple[Any, ...]] = set()
    excluded: List[Dict[str, Any]] = []

    for raw in records:
        rec = validate_and_normalize_fo_record(raw)
        if rec["validation_status"] != "VALID" or rec["session_date"] is None:
            excluded.append(rec)
            continue

        key = (rec["canonical_contract_id"], rec["session_date"])
        if key in conflicted_keys:
            rec["validation_status"] = "CONFLICTING_DUPLICATES"
            rec["oi"] = None
            rec["duplicate_record_status"] = "CONFLICTING_DUPLICATES"
            rec["quality_flags"] = sorted(set(rec["quality_flags"] + ["CONFLICTING_DUPLICATES"]))
            excluded.append(rec)
            continue

        if key not in accepted:
            accepted[key] = rec
            continue

        existing = accepted[key]
        same_values = (
            existing["oi"] == rec["oi"]
            and existing["change_in_oi"] == rec["change_in_oi"]
            and existing["volume"] == rec["volume"]
            and existing["futures_price"] == rec["futures_price"]
            and existing["underlying_price"] == rec["underlying_price"]
        )
        same_metadata = (
            existing["oi_unit"] == rec["oi_unit"]
            and existing["oi_unit_status"] == rec["oi_unit_status"]
            and existing["provenance"]["lot_size"] == rec["provenance"]["lot_size"]
            and existing["provenance"]["instrument_token"] == rec["provenance"]["instrument_token"]
        )
        if same_values and same_metadata:
            existing["duplicate_record_status"] = "EXACT_DUPLICATE_DEDUPLICATED"
            if "EXACT_DUPLICATE_DEDUPLICATED" not in existing["quality_flags"]:
                existing["quality_flags"] = sorted(set(existing["quality_flags"] + ["EXACT_DUPLICATE_DEDUPLICATED"]))
            sec_src = rec["provenance"]["source_file"]
            prim_src = existing["provenance"]["source_file"]
            if sec_src and sec_src != prim_src and sec_src not in existing["provenance"]["secondary_sources"]:
                existing["provenance"]["secondary_sources"].append(sec_src)
        else:
            conflict_flags = ["CONFLICTING_DUPLICATES"]
            if same_values and not same_metadata:
                conflict_flags.append("CONFLICTING_METADATA")
            conflicted_keys.add(key)
            existing["validation_status"] = "CONFLICTING_DUPLICATES"
            existing["oi"] = None
            existing["duplicate_record_status"] = "CONFLICTING_DUPLICATES"
            existing["quality_flags"] = sorted(set(existing["quality_flags"] + conflict_flags))
            excluded.append(accepted.pop(key))

            rec["validation_status"] = "CONFLICTING_DUPLICATES"
            rec["oi"] = None
            rec["duplicate_record_status"] = "CONFLICTING_DUPLICATES"
            rec["quality_flags"] = sorted(set(rec["quality_flags"] + conflict_flags))
            excluded.append(rec)

    return accepted, excluded


def _classify_price_oi_quadrant(
    price_change: Optional[float],
    oi_change: Optional[int],
) -> str:
    if price_change is None or oi_change is None or price_change == 0 or oi_change == 0:
        return "NEUTRAL_OR_UNAVAILABLE"
    if price_change > 0 and oi_change > 0:
        return "PRICE_UP_OI_UP"
    if price_change < 0 and oi_change > 0:
        return "PRICE_DOWN_OI_UP"
    if price_change > 0 and oi_change < 0:
        return "PRICE_UP_OI_DOWN"
    return "PRICE_DOWN_OI_DOWN"


def evaluate_futures_oi(
    records: Sequence[Mapping[str, Any]],
    target_session_date: str,
    *,
    underlying_symbol: Optional[str] = None,
    exchange: str = "NSE",
    rollover_window_days: int = ROLLOVER_WINDOW_DAYS,
) -> Dict[str, Any]:
    """Compute causal, expiry-separated futures OI, basis, quadrant, and rollover observations.

    Note: ``excluded_count`` reports dataset-wide exclusions across all supplied ``records``
    (including invalid or conflicting records dated after ``target_session_date``).
    """
    target_d = _parse_iso_date(target_session_date)
    if target_d is None:
        return {"status": "INVALID_SESSION_DATE", "contracts": [], "excluded_count": len(records), "disclosures": list(NEUTRAL_DISCLOSURES)}

    target_iso = target_d.isoformat()
    accepted, excluded = consolidate_fo_records(records)

    by_contract: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
    for (_, sess_dt), rec in accepted.items():
        if sess_dt > target_iso:
            continue
        if rec["instrument_type"] not in FUTURES_TYPES:
            continue
        if rec["exchange"] != exchange.upper():
            continue
        if underlying_symbol and rec["underlying_symbol"] != underlying_symbol.strip().upper():
            continue
        by_contract.setdefault(rec["canonical_contract_id"], []).append(rec)

    contracts_out: List[Dict[str, Any]] = []
    for cid in sorted(by_contract.keys()):
        series = sorted(by_contract[cid], key=lambda r: r["session_date"])
        curr = next((r for r in series if r["session_date"] == target_iso), None)
        if curr is None:
            continue
        prior = [r for r in series if r["session_date"] < target_iso]
        prev = prior[-1] if prior else None

        curr_oi = curr["oi"]
        prev_oi = prev["oi"] if prev else None
        oi_change = (curr_oi - prev_oi) if (curr_oi is not None and prev_oi is not None) else None

        curr_px = curr["futures_price"]
        prev_px = prev["futures_price"] if prev else None
        price_change = round(curr_px - prev_px, 4) if (curr_px is not None and prev_px is not None) else None

        exp_d = _parse_iso_date(curr["expiry_date"])
        days_to_expiry = (exp_d - target_d).days if exp_d is not None else None
        is_rollover = days_to_expiry is not None and 0 <= days_to_expiry <= rollover_window_days

        und_px = curr["underlying_price"]
        if curr_px is not None and und_px is not None and curr_px > 0 and und_px > 0:
            basis: Optional[float] = round(curr_px - und_px, 4)
            basis_status = "OK"
        else:
            basis = None
            basis_status = "UNAVAILABLE"

        contracts_out.append({
            "canonical_contract_id": cid,
            "exchange": curr["exchange"],
            "underlying_symbol": curr["underlying_symbol"],
            "instrument_type": curr["instrument_type"],
            "expiry_date": curr["expiry_date"],
            "session_date": target_iso,
            "current_oi": curr_oi,
            "previous_oi": prev_oi,
            "oi_change": oi_change,
            "oi_unit": curr["oi_unit"],
            "oi_unit_status": curr["oi_unit_status"],
            "futures_price": curr_px,
            "previous_futures_price": prev_px,
            "price_change": price_change,
            "price_oi_quadrant": _classify_price_oi_quadrant(price_change, oi_change),
            "underlying_price": und_px,
            "basis": basis,
            "basis_status": basis_status,
            "days_to_expiry": days_to_expiry,
            "is_rollover_window": is_rollover,
            "volume": curr["volume"],
            "quality_flags": curr["quality_flags"],
            "provenance": curr["provenance"],
        })

    return {
        "session_date": target_iso,
        "status": "OK" if contracts_out else "NO_ELIGIBLE_FUTURES_CONTRACTS",
        "contracts": contracts_out,
        "excluded_count": len(excluded),
        "excluded_count_scope": "ALL_SUPPLIED_RECORDS",
        "disclosures": list(NEUTRAL_DISCLOSURES),
    }


def evaluate_options_oi_distribution(
    records: Sequence[Mapping[str, Any]],
    target_session_date: str,
    *,
    underlying_symbol: Optional[str] = None,
    exchange: str = "NSE",
    top_n_strikes: int = 3,
) -> Dict[str, Any]:
    """Compute causal, expiry-isolated options Call/Put OI by strike and PCR.

    Note: ``excluded_count`` reports dataset-wide exclusions across all supplied ``records``
    (including invalid or conflicting records dated after ``target_session_date``).
    """
    target_d = _parse_iso_date(target_session_date)
    if target_d is None:
        return {"status": "INVALID_SESSION_DATE", "expiries": {}, "excluded_count": len(records), "disclosures": list(NEUTRAL_DISCLOSURES)}

    target_iso = target_d.isoformat()
    accepted, excluded = consolidate_fo_records(records)

    groups: Dict[Tuple[str, str, str, str], List[Dict[str, Any]]] = {}
    for (_, sess_dt), rec in accepted.items():
        if sess_dt != target_iso:
            continue
        if rec["instrument_type"] not in OPTIONS_TYPES:
            continue
        if rec["exchange"] != exchange.upper():
            continue
        if underlying_symbol and rec["underlying_symbol"] != underlying_symbol.strip().upper():
            continue
        gkey = (rec["exchange"], str(rec["underlying_symbol"]), target_iso, str(rec["expiry_date"]))
        groups.setdefault(gkey, []).append(rec)

    expiries_out: Dict[str, Dict[str, Any]] = {}
    for (exch, und, sdt, exp_dt), rows in sorted(groups.items()):
        units = {r["oi_unit"] for r in rows}
        unit_statuses = {r["oi_unit_status"] for r in rows}
        group_quality_flags = sorted({f for r in rows for f in r.get("quality_flags", [])})

        call_contracts = sum(1 for r in rows if r["option_type"] == "CE")
        put_contracts = sum(1 for r in rows if r["option_type"] == "PE")

        unit_mixed = len(units) > 1 or len(unit_statuses) > 1
        single_unit = "MIXED_UNITS" if unit_mixed else next(iter(units))
        single_unit_status = "MIXED" if unit_mixed else next(iter(unit_statuses))

        if unit_mixed:
            aggregation_status = "UNAVAILABLE_MIXED_UNITS"
            pcr: Optional[float] = None
            pcr_status = "UNAVAILABLE_MIXED_UNITS"
            total_call_oi: Optional[int] = None
            total_put_oi: Optional[int] = None
            call_by_strike: Dict[float, int] = {}
            put_by_strike: Dict[float, int] = {}
            top_call: List[Tuple[float, int]] = []
            top_put: List[Tuple[float, int]] = []
            out_flags = sorted(set(group_quality_flags + ["MIXED_OI_UNITS"]))
        elif single_unit_status != "KNOWN":
            aggregation_status = "UNAVAILABLE_UNVERIFIED_UNITS"
            pcr = None
            pcr_status = "UNAVAILABLE_UNVERIFIED_UNITS"
            total_call_oi = None
            total_put_oi = None
            call_by_strike = {}
            put_by_strike = {}
            top_call = []
            top_put = []
            out_flags = sorted(set(group_quality_flags + ["OI_UNIT_UNVERIFIED"]))
        else:
            aggregation_status = "OK"
            out_flags = group_quality_flags
            call_by_strike = {}
            put_by_strike = {}
            for r in rows:
                strike = float(r["strike_price"])
                oi = int(r["oi"])
                if r["option_type"] == "CE":
                    call_by_strike[strike] = call_by_strike.get(strike, 0) + oi
                elif r["option_type"] == "PE":
                    put_by_strike[strike] = put_by_strike.get(strike, 0) + oi

            total_call_oi = sum(call_by_strike.values()) if call_contracts > 0 else None
            total_put_oi = sum(put_by_strike.values()) if put_contracts > 0 else None

            if total_call_oi is None and total_put_oi is None:
                pcr = None
                pcr_status = "UNAVAILABLE_MISSING_BOTH_SIDES"
            elif total_call_oi is None:
                pcr = None
                pcr_status = "UNAVAILABLE_MISSING_CALL_SIDE"
            elif total_put_oi is None:
                pcr = None
                pcr_status = "UNAVAILABLE_MISSING_PUT_SIDE"
            elif total_call_oi == 0 and total_put_oi == 0:
                pcr = None
                pcr_status = "UNAVAILABLE_ZERO_BOTH_OI"
            elif total_call_oi == 0:
                pcr = None
                pcr_status = "UNAVAILABLE_ZERO_CALL_OI"
            else:
                pcr = round(total_put_oi / total_call_oi, 4)
                pcr_status = "OK"

            top_call = sorted(call_by_strike.items(), key=lambda kv: (-kv[1], kv[0]))[:top_n_strikes]
            top_put = sorted(put_by_strike.items(), key=lambda kv: (-kv[1], kv[0]))[:top_n_strikes]

        group_label = f"{exch}:{und}:{exp_dt}"
        expiries_out[group_label] = {
            "exchange": exch,
            "underlying_symbol": und,
            "session_date": sdt,
            "expiry_date": exp_dt,
            "oi_unit": single_unit,
            "oi_unit_status": single_unit_status,
            "aggregation_status": aggregation_status,
            "quality_flags": out_flags,
            "incompatible_units": sorted(units) if unit_mixed else [],
            "unit_statuses_present": sorted(unit_statuses),
            "call_contracts_count": call_contracts,
            "put_contracts_count": put_contracts,
            "total_call_oi": total_call_oi,
            "total_put_oi": total_put_oi,
            "pcr": pcr,
            "pcr_status": pcr_status,
            "call_oi_by_strike": {str(k): v for k, v in sorted(call_by_strike.items())},
            "put_oi_by_strike": {str(k): v for k, v in sorted(put_by_strike.items())},
            "top_call_oi_strikes": [{"strike": k, "oi": v} for k, v in top_call],
            "top_put_oi_strikes": [{"strike": k, "oi": v} for k, v in top_put],
        }

    return {
        "session_date": target_iso,
        "status": "OK" if expiries_out else "NO_ELIGIBLE_OPTIONS_CONTRACTS",
        "expiries": expiries_out,
        "excluded_count": len(excluded),
        "excluded_count_scope": "ALL_SUPPLIED_RECORDS",
        "disclosures": list(NEUTRAL_DISCLOSURES),
    }
