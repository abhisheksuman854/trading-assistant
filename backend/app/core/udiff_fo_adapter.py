"""Lossless adapter from raw NSE F&O UDiFF records to fo_oi_intelligence contracts.

Preserves all instrument types (IDF, STF, IDO, STO) and underlying symbols without
filtering, and strictly distinguishes missing/blank values from explicit numeric zero.
Python standard library only.
"""

from __future__ import annotations

import csv
import io
import math
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple


SOURCE_FORMAT_UDIFF = "NSE_FO_UDIFF"
_MISSING_TOKENS = frozenset({"", "-", "na", "n/a", "null", "none"})


def _clean_str(raw_val: Any) -> Optional[str]:
    if raw_val is None or isinstance(raw_val, bool):
        return None
    s = str(raw_val).strip()
    return s if s else None


def _normalize_udiff_date(raw_val: Any) -> Optional[str]:
    if isinstance(raw_val, date) and not isinstance(raw_val, datetime):
        return raw_val.isoformat()
    s = _clean_str(raw_val)
    if s is None or s.lower() in _MISSING_TOKENS:
        return None
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return s


def _parse_lossless_int(raw_val: Any) -> Tuple[Any, str]:
    """Return (parsed_int_or_raw_or_None, status) without coercing missing/invalid to 0."""
    if raw_val is None or isinstance(raw_val, bool):
        return None, "MISSING"
    if isinstance(raw_val, int):
        return raw_val, "OK"
    if isinstance(raw_val, float):
        if math.isnan(raw_val) or math.isinf(raw_val) or not raw_val.is_integer():
            return raw_val, "INVALID"
        return int(raw_val), "OK"
    s = str(raw_val).strip().replace(",", "")
    if not s or s.lower() in _MISSING_TOKENS:
        return None, "MISSING"
    try:
        f = float(s)
        if math.isnan(f) or math.isinf(f) or not f.is_integer():
            return str(raw_val).strip(), "INVALID"
        return int(f), "OK"
    except ValueError:
        return str(raw_val).strip(), "INVALID"


def _parse_lossless_float(raw_val: Any) -> Tuple[Any, str]:
    """Return (parsed_float_or_raw_or_None, status) without coercing missing/invalid to 0.0."""
    if raw_val is None or isinstance(raw_val, bool):
        return None, "MISSING"
    if isinstance(raw_val, (int, float)):
        f = float(raw_val)
        if math.isnan(f) or math.isinf(f):
            return raw_val, "INVALID"
        return f, "OK"
    s = str(raw_val).strip().replace(",", "")
    if not s or s.lower() in _MISSING_TOKENS:
        return None, "MISSING"
    try:
        f = float(s)
        if math.isnan(f) or math.isinf(f):
            return str(raw_val).strip(), "INVALID"
        return f, "OK"
    except ValueError:
        return str(raw_val).strip(), "INVALID"


def _select_futures_price(
    settle_val: Any,
    settle_st: str,
    close_val: Any,
    close_st: str,
) -> Tuple[Optional[float], str]:
    """Select futures_price deterministically: positive SttlmPric > positive ClsPric > None."""
    if settle_st == "OK" and isinstance(settle_val, (int, float)) and settle_val > 0:
        return float(settle_val), "SttlmPric"
    if close_st == "OK" and isinstance(close_val, (int, float)) and close_val > 0:
        return float(close_val), "ClsPric"
    return None, "UNAVAILABLE"


def adapt_udiff_fo_row(
    row: Mapping[str, Any],
    *,
    source_file: Optional[str] = None,
    source_format: str = SOURCE_FORMAT_UDIFF,
    source_exchange: Optional[str] = None,
    source_oi_unit: Optional[str] = None,
    row_number: Optional[int] = None,
) -> Dict[str, Any]:
    """Convert one raw NSE F&O UDiFF row into a lossless record for validate_and_normalize_fo_record()."""
    raw_exch = _clean_str(row.get("Exch") or row.get("Xchg") or source_exchange)
    exchange = raw_exch.upper() if raw_exch else None

    raw_sym = _clean_str(row.get("TckrSymb"))
    underlying_symbol = raw_sym.upper() if raw_sym else None

    raw_inst = _clean_str(row.get("FinInstrmTp"))
    instrument_type = raw_inst.upper() if raw_inst else None

    expiry_date = _normalize_udiff_date(row.get("XpryDt"))
    session_date = _normalize_udiff_date(row.get("TradDt"))

    strike_val, _ = _parse_lossless_float(row.get("StrkPric"))
    raw_opt = _clean_str(row.get("OptnTp"))
    option_type = raw_opt.upper() if raw_opt else None

    open_val, _ = _parse_lossless_float(row.get("OpnPric"))
    high_val, _ = _parse_lossless_float(row.get("HghPric"))
    low_val, _ = _parse_lossless_float(row.get("LwPric"))
    close_val, close_st = _parse_lossless_float(row.get("ClsPric"))
    settle_val, settle_st = _parse_lossless_float(row.get("SttlmPric"))
    und_val, _ = _parse_lossless_float(row.get("UndrlygPric"))

    futures_price, futures_price_source = _select_futures_price(
        settle_val, settle_st, close_val, close_st
    )

    vol_val, _ = _parse_lossless_int(row.get("TtlTradgVol"))
    oi_val, _ = _parse_lossless_int(row.get("OpnIntrst"))
    coi_val, _ = _parse_lossless_int(row.get("ChngInOpnIntrst"))

    raw_unit = _clean_str(row.get("OiUnit") or row.get("oi_unit") or source_oi_unit)
    oi_unit = raw_unit.upper() if raw_unit else None

    lot_raw = row.get("NewBrdLotQty") or row.get("BrdLotQty") or row.get("LotSz") or row.get("lot_size")
    lot_val, lot_st = _parse_lossless_int(lot_raw)
    lot_size = lot_val if (lot_st == "OK" and isinstance(lot_val, int) and lot_val > 0) else None

    token_raw = row.get("FinInstrmId") or row.get("InstrmId") or row.get("instrument_token")
    instrument_token = _clean_str(token_raw)

    src_file = _clean_str(source_file) or "UNAVAILABLE"
    src_fmt = _clean_str(source_format) or SOURCE_FORMAT_UDIFF

    return {
        "exchange": exchange,
        "exchange_status": "KNOWN" if exchange else "UNAVAILABLE",
        "underlying_symbol": underlying_symbol,
        "instrument_type": instrument_type,
        "expiry_date": expiry_date,
        "strike_price": strike_val,
        "option_type": option_type,
        "session_date": session_date,
        "open_price": open_val,
        "high_price": high_val,
        "low_price": low_val,
        "close_price": close_val,
        "settle_price": settle_val,
        "futures_price": futures_price,
        "futures_price_source": futures_price_source,
        "underlying_price": und_val,
        "volume": vol_val,
        "oi": oi_val,
        "change_in_oi": coi_val,
        "oi_unit": oi_unit,
        "oi_unit_status": "KNOWN" if oi_unit else "UNAVAILABLE",
        "lot_size": lot_size,
        "lot_size_status": "KNOWN" if lot_size is not None else "UNAVAILABLE",
        "instrument_token": instrument_token,
        "instrument_token_status": "KNOWN" if instrument_token is not None else "UNAVAILABLE",
        "source_file": src_file,
        "source_format": src_fmt,
        "source_row_number": row_number,
        "price_provenance": {
            "open_price": open_val,
            "high_price": high_val,
            "low_price": low_val,
            "close_price": close_val,
            "settle_price": settle_val,
            "underlying_price": und_val,
            "futures_price_source": futures_price_source,
        },
    }


def adapt_udiff_fo_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    source_file: Optional[str] = None,
    source_format: str = SOURCE_FORMAT_UDIFF,
    source_exchange: Optional[str] = None,
    source_oi_unit: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Adapt an iterable of raw UDiFF F&O rows without filtering symbols or instrument types."""
    return [
        adapt_udiff_fo_row(
            row,
            source_file=source_file,
            source_format=source_format,
            source_exchange=source_exchange,
            source_oi_unit=source_oi_unit,
            row_number=idx,
        )
        for idx, row in enumerate(rows, start=1)
    ]


def parse_udiff_fo_csv_text(
    csv_text: str,
    *,
    source_file: Optional[str] = None,
    source_format: str = SOURCE_FORMAT_UDIFF,
    source_exchange: Optional[str] = None,
    source_oi_unit: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Parse raw NSE F&O UDiFF CSV text losslessly into fo_oi_intelligence-compatible records."""
    reader = csv.DictReader(io.StringIO(csv_text))
    return adapt_udiff_fo_rows(
        reader,
        source_file=source_file,
        source_format=source_format,
        source_exchange=source_exchange,
        source_oi_unit=source_oi_unit,
    )


def read_udiff_fo_zip(
    path: Path,
    *,
    source_file: Optional[str] = None,
    source_format: str = SOURCE_FORMAT_UDIFF,
    source_exchange: Optional[str] = None,
    source_oi_unit: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Read an NSE F&O UDiFF CSV ZIP file losslessly without altering legacy validate_fo_zip()."""
    zip_path = Path(path)
    src_name = source_file or zip_path.name
    with zipfile.ZipFile(zip_path, "r") as zf:
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")] or zf.namelist()
        with zf.open(csv_names[0]) as raw_f:
            text = io.TextIOWrapper(raw_f, encoding="utf-8", errors="replace").read()
    return parse_udiff_fo_csv_text(
        text,
        source_file=src_name,
        source_format=source_format,
        source_exchange=source_exchange,
        source_oi_unit=source_oi_unit,
    )
