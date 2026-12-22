"""Public NSE EOD Research Service with Unified Observation Provenance (stdlib only).

Reads verified normalized NSE EOD datasets under ``TRADELENS_RESEARCH_DATA_ROOT``
(``prospective/archive/normalized/``) without requiring Angel One authentication.
Strictly separates 1D EOD observations from intraday candles and never fabricates
missing bars, delivery records, or F&O OI units.
"""

from __future__ import annotations

import csv
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from app.data.session_clock import IndianMarketSessionClock
from backend.app.runtime.research_exports import resolve_research_data_root


PROVENANCE_EXCHANGE_OBSERVED = "EXCHANGE_OBSERVED"
PROVENANCE_CALCULATED = "CALCULATED"
PROVENANCE_SIMULATED = "SIMULATED"
PROVENANCE_IMAGE_EXTRACTED = "IMAGE_EXTRACTED"  # Future-compatible category for screenshot mode

SUPPORTED_PROVENANCE_CATEGORIES: Tuple[str, ...] = (
    PROVENANCE_EXCHANGE_OBSERVED,
    PROVENANCE_CALCULATED,
    PROVENANCE_SIMULATED,
    PROVENANCE_IMAGE_EXTRACTED,
)


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip().replace(",", "")
    if not s or s.lower() in {"-", "na", "n/a", "null", "none"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _safe_int(val: Any) -> Optional[int]:
    f = _safe_float(val)
    if f is None or not f.is_integer():
        return None
    return int(f)


class PublicNseEodService:
    """Read-only Public NSE EOD Research service for Daily EOD Charts & EOD Watchlist."""

    ALLOWED_ARCHIVE_SUBDIRS = {"normalized", "normalized_candidate_30", "normalized_candidate_32"}

    def __init__(
        self,
        *,
        data_root: Optional[Path] = None,
        environ: Optional[Mapping[str, str]] = None,
        archive_subdir: str = "normalized",
    ) -> None:
        if archive_subdir not in self.ALLOWED_ARCHIVE_SUBDIRS:
            raise ValueError(f"Unsupported archive_subdir: {archive_subdir!r}")
        self.data_root = Path(data_root) if data_root is not None else resolve_research_data_root(environ)
        self.archive_subdir = archive_subdir
        self.norm_dir = self.data_root / "prospective" / "archive" / archive_subdir
        self.sessions_dir = self.data_root / "prospective" / "sessions"
        self.clock = IndianMarketSessionClock()

    def _paths(self) -> Tuple[Path, Path, Path]:
        return (
            self.norm_dir / "indices_daily.csv",
            self.norm_dir / "cm_eq_isin_prospective.csv",
            self.norm_dir / "delivery_prospective.csv",
        )

    def _load_indices_rows(self) -> List[Dict[str, Any]]:
        idx_path, _, _ = self._paths()
        if not idx_path.exists():
            return []
        with idx_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            return list(csv.DictReader(f))

    def _load_cm_rows(self) -> List[Dict[str, Any]]:
        _, cm_path, _ = self._paths()
        if not cm_path.exists():
            return []
        with cm_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            return list(csv.DictReader(f))

    def _load_delivery_index(self) -> Tuple[Dict[Tuple[str, str, str], Dict[str, Any]], set[Tuple[str, str, str]]]:
        """Load delivery rows keyed by (session_date, symbol, series); track ambiguous duplicate keys."""
        _, _, deliv_path = self._paths()
        by_key: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        ambiguous: set[Tuple[str, str, str]] = set()
        if not deliv_path.exists():
            return by_key, ambiguous
        with deliv_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            for row in csv.DictReader(f):
                sdt = str(row.get("session_date") or "").strip()
                sym = str(row.get("symbol") or "").strip().upper()
                ser = str(row.get("series") or "").strip().upper()
                if not sdt or not sym:
                    continue
                key = (sdt, sym, ser)
                if key in ambiguous:
                    continue
                if key in by_key:
                    ambiguous.add(key)
                    by_key.pop(key, None)
                    continue
                by_key[key] = row
        return by_key, ambiguous

    def get_status(self) -> Dict[str, Any]:
        idx_path, cm_path, deliv_path = self._paths()
        idx_rows = self._load_indices_rows()
        cm_rows = self._load_cm_rows()

        idx_dates = sorted({str(r.get("date") or "").strip() for r in idx_rows if r.get("date")})
        cm_dates = sorted({str(r.get("date") or "").strip() for r in cm_rows if r.get("date")})
        common_dates = sorted(set(idx_dates) & set(cm_dates))

        if common_dates:
            status = "AVAILABLE"
        elif idx_rows or cm_rows:
            status = "PARTIAL_OR_INCOMPLETE"
        else:
            status = "UNAVAILABLE"

        indices_available = sorted({str(r.get("index_name") or "").strip() for r in idx_rows if r.get("index_name")})
        equities_sample = sorted({str(r.get("symbol") or "").strip().upper() for r in cm_rows if r.get("symbol")})

        return {
            "status": status,
            "data_source": "PUBLIC_NSE_EOD",
            "requires_broker_auth": False,
            "timeframe": "1D_EOD",
            "is_intraday": False,
            "timezone": "Asia/Kolkata",
            "earliest_date": common_dates[0] if common_dates else None,
            "latest_date": common_dates[-1] if common_dates else None,
            "available_dates": common_dates,
            "session_count": len(common_dates),
            "indices_count": len(indices_available),
            "equities_count": len(equities_sample),
            "datasets": {
                "indices_daily": {"available": idx_path.exists(), "rows": len(idx_rows)},
                "cm_eq_isin_prospective": {"available": cm_path.exists(), "rows": len(cm_rows)},
                "delivery_prospective": {"available": deliv_path.exists()},
            },
            "fo_oi_unit_status": "UNAVAILABLE_UNVERIFIED_UNITS",
            "supported_provenance_categories": list(SUPPORTED_PROVENANCE_CATEGORIES),
        }

    def list_instruments(self) -> Dict[str, Any]:
        idx_rows = self._load_indices_rows()
        cm_rows = self._load_cm_rows()
        idx_names = sorted({str(r.get("index_name") or "").strip() for r in idx_rows if r.get("index_name")})
        eq_syms = sorted({str(r.get("symbol") or "").strip().upper() for r in cm_rows if r.get("symbol")})
        return {
            "data_source": "PUBLIC_NSE_EOD",
            "timeframe": "1D_EOD",
            "indices": idx_names,
            "equities": eq_syms,
        }

    def _missing_trading_days(self, observed_dates: List[str]) -> List[str]:
        if len(observed_dates) < 2:
            return []
        obs_set = set(observed_dates)
        cur = date.fromisoformat(observed_dates[0])
        end = date.fromisoformat(observed_dates[-1])
        missing: List[str] = []
        while cur <= end:
            if cur.weekday() < 5 and self.clock.is_trading_day(cur):
                iso = cur.isoformat()
                if iso not in obs_set:
                    missing.append(iso)
            cur += timedelta(days=1)
        return missing

    def get_daily_chart(self, *, symbol: str = "Nifty 50", limit: int = 60) -> Dict[str, Any]:
        clean_sym = (symbol or "Nifty 50").strip()
        idx_rows = self._load_indices_rows()
        cm_rows = self._load_cm_rows()

        matched_idx = [r for r in idx_rows if str(r.get("index_name") or "").strip().lower() == clean_sym.lower()]
        is_index = len(matched_idx) > 0

        bars: List[Dict[str, Any]] = []
        if is_index:
            canonical_sym = str(matched_idx[0]["index_name"]).strip()
            ordered = sorted(matched_idx, key=lambda r: str(r.get("date") or ""))
            prev_close: Optional[float] = None
            for r in ordered[-max(1, min(limit, 500)):]:
                sdt = str(r.get("date") or "").strip()
                o, h, l, c = _safe_float(r.get("open")), _safe_float(r.get("high")), _safe_float(r.get("low")), _safe_float(r.get("close"))
                vol = _safe_int(r.get("volume"))
                if None in (o, h, l, c) or not sdt:
                    prev_close = c if c is not None else prev_close
                    continue
                chg_pct = round(((c - prev_close) / prev_close) * 100.0, 4) if (prev_close is not None and prev_close > 0) else None
                prev_close = c
                bars.append({
                    "session_date": sdt,
                    "timestamp": f"{sdt}T15:30:00+05:30",
                    "timeframe": "1D_EOD",
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "volume": vol,
                    "daily_change_pct": chg_pct,
                    "source_file": str(r.get("source_file") or "UNAVAILABLE"),
                    "provenance": {
                        "ohlcv": PROVENANCE_EXCHANGE_OBSERVED,
                        "daily_change_pct": PROVENANCE_CALCULATED if chg_pct is not None else "UNAVAILABLE",
                    },
                })
            instrument_kind = "INDEX"
            isin = None
        else:
            sym_u = clean_sym.upper()
            matched_cm = [r for r in cm_rows if str(r.get("symbol") or "").strip().upper() == sym_u]
            canonical_sym = sym_u
            instrument_kind = "EQUITY"
            isin = str(matched_cm[0].get("isin") or "").strip() if matched_cm else None
            ordered = sorted(matched_cm, key=lambda r: str(r.get("date") or ""))
            for r in ordered[-max(1, min(limit, 500)):]:
                sdt = str(r.get("date") or "").strip()
                o, h, l, c = _safe_float(r.get("open")), _safe_float(r.get("high")), _safe_float(r.get("low")), _safe_float(r.get("close"))
                pc = _safe_float(r.get("prev_close"))
                vol = _safe_int(r.get("volume"))
                if None in (o, h, l, c) or not sdt:
                    continue
                chg_pct = round(((c - pc) / pc) * 100.0, 4) if (pc is not None and pc > 0) else None
                bars.append({
                    "session_date": sdt,
                    "timestamp": f"{sdt}T15:30:00+05:30",
                    "timeframe": "1D_EOD",
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "prev_close": pc,
                    "volume": vol,
                    "daily_change_pct": chg_pct,
                    "source_file": str(r.get("source_file") or "UNAVAILABLE"),
                    "provenance": {
                        "ohlcv": PROVENANCE_EXCHANGE_OBSERVED,
                        "daily_change_pct": PROVENANCE_CALCULATED if chg_pct is not None else "UNAVAILABLE",
                    },
                })

        observed_dates = [b["session_date"] for b in bars]
        missing_days = self._missing_trading_days(observed_dates)
        status = "AVAILABLE" if bars else "UNAVAILABLE"
        return {
            "status": status,
            "symbol": canonical_sym,
            "isin": isin,
            "instrument_kind": instrument_kind,
            "exchange": "NSE",
            "timeframe": "1D_EOD",
            "is_intraday": False,
            "timezone": "Asia/Kolkata",
            "data_source": "PUBLIC_NSE_EOD",
            "provenance_category": PROVENANCE_EXCHANGE_OBSERVED,
            "freshness_status": "HISTORICAL_EOD" if bars else "UNAVAILABLE",
            "requires_broker_auth": False,
            "earliest_session": observed_dates[0] if observed_dates else None,
            "latest_available_session": observed_dates[-1] if observed_dates else None,
            "bar_count": len(bars),
            "missing_calendar_sessions": missing_days,
            "has_gaps": len(missing_days) > 0,
            "bars": bars,
        }

    def get_watchlist(
        self,
        *,
        session_date: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        effective_limit = max(1, min(int(limit), 250))
        effective_offset = max(0, int(offset))
        cm_rows = self._load_cm_rows()
        if not cm_rows:
            return {
                "status": "UNAVAILABLE",
                "reason": "NORMALIZED_CM_EOD_UNAVAILABLE",
                "data_source": "PUBLIC_NSE_EOD",
                "timeframe": "1D_EOD",
                "requires_broker_auth": False,
                "session_date": None,
                "latest_available_session": None,
                "total_session_rows": 0,
                "matched_rows": 0,
                "limit": effective_limit,
                "offset": effective_offset,
                "returned_rows": 0,
                "has_more": False,
                "next_offset": None,
                "rows": [],
            }

        all_dates = sorted({str(r.get("date") or "").strip() for r in cm_rows if r.get("date")})
        latest_date = all_dates[-1] if all_dates else None
        target_date = (session_date or "").strip() or latest_date
        if not target_date or target_date not in all_dates:
            return {
                "status": "UNAVAILABLE",
                "reason": f"SESSION_DATE_UNAVAILABLE:{target_date}",
                "data_source": "PUBLIC_NSE_EOD",
                "timeframe": "1D_EOD",
                "requires_broker_auth": False,
                "session_date": target_date,
                "latest_available_session": latest_date,
                "available_dates": all_dates,
                "total_session_rows": 0,
                "matched_rows": 0,
                "limit": effective_limit,
                "offset": effective_offset,
                "returned_rows": 0,
                "has_more": False,
                "next_offset": None,
                "rows": [],
            }

        deliv_by_key, deliv_ambiguous = self._load_delivery_index()
        q = (search or "").strip().upper()
        day_rows = [r for r in cm_rows if str(r.get("date") or "").strip() == target_date]
        total_session_rows = len(day_rows)
        if q:
            matched_rows_list = [
                r for r in day_rows
                if q in str(r.get("symbol") or "").upper() or q in str(r.get("isin") or "").upper()
            ]
        else:
            matched_rows_list = day_rows

        matched_rows_list = sorted(
            matched_rows_list,
            key=lambda r: (
                -(_safe_float(r.get("turnover")) or 0.0),
                str(r.get("symbol") or "").upper(),
                str(r.get("series") or "").upper(),
            ),
        )
        matched_rows = len(matched_rows_list)
        page_rows = matched_rows_list[effective_offset:effective_offset + effective_limit]

        items: List[Dict[str, Any]] = []
        for r in page_rows:
            sym = str(r.get("symbol") or "").strip().upper()
            ser = str(r.get("series") or "EQ").strip().upper()
            isin = str(r.get("isin") or "").strip() or None
            o, h, l, c = _safe_float(r.get("open")), _safe_float(r.get("high")), _safe_float(r.get("low")), _safe_float(r.get("close"))
            pc = _safe_float(r.get("prev_close"))
            vol = _safe_int(r.get("volume"))

            ohlc_valid = None not in (o, h, l, c)
            chg_pct = round(((c - pc) / pc) * 100.0, 4) if (c is not None and pc is not None and pc > 0) else None

            dkey = (target_date, sym, ser)
            deliv_qty: Optional[int] = None
            deliv_pct: Optional[float] = None
            src_deliv_pct: Optional[float] = None
            if dkey in deliv_ambiguous:
                deliv_status = "AMBIGUOUS_DELIVERY_JOIN"
            elif dkey in deliv_by_key:
                drow = deliv_by_key[dkey]
                if str(drow.get("validation_status") or "") == "VALID":
                    deliv_qty = _safe_int(drow.get("deliverable_qty"))
                    deliv_pct = _safe_float(drow.get("delivery_pct"))
                    src_deliv_pct = _safe_float(drow.get("source_delivery_pct"))
                    deliv_status = "AVAILABLE" if (deliv_qty is not None and deliv_pct is not None) else "INCOMPLETE"
                else:
                    deliv_status = f"UNVERIFIED:{drow.get('validation_status') or 'INVALID'}"
            else:
                deliv_status = "MISSING"

            availability_status = "AVAILABLE" if (ohlc_valid and isin is not None) else "INCOMPLETE"
            items.append({
                "symbol": sym,
                "isin": isin,
                "series": ser,
                "session_date": target_date,
                "exchange": "NSE",
                "prev_close": pc,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": vol,
                "daily_change_pct": chg_pct,
                "daily_change_formula": "((close - prev_close) / prev_close) * 100",
                "deliverable_qty": deliv_qty,
                "delivery_pct": deliv_pct,
                "source_delivery_pct": src_deliv_pct,
                "delivery_status": deliv_status,
                "availability_status": availability_status,
                "freshness_status": "HISTORICAL_EOD",
                "source_file": str(r.get("source_file") or "UNAVAILABLE"),
                "field_provenance": {
                    "open": PROVENANCE_EXCHANGE_OBSERVED,
                    "high": PROVENANCE_EXCHANGE_OBSERVED,
                    "low": PROVENANCE_EXCHANGE_OBSERVED,
                    "close": PROVENANCE_EXCHANGE_OBSERVED,
                    "prev_close": PROVENANCE_EXCHANGE_OBSERVED,
                    "volume": PROVENANCE_EXCHANGE_OBSERVED,
                    "deliverable_qty": PROVENANCE_EXCHANGE_OBSERVED if deliv_qty is not None else "UNAVAILABLE",
                    "daily_change_pct": PROVENANCE_CALCULATED if chg_pct is not None else "UNAVAILABLE",
                    "delivery_pct": PROVENANCE_CALCULATED if deliv_pct is not None else "UNAVAILABLE",
                    "source_delivery_pct": PROVENANCE_EXCHANGE_OBSERVED if src_deliv_pct is not None else "UNAVAILABLE",
                },
            })

        has_more = (effective_offset + len(items)) < matched_rows
        next_offset = (effective_offset + len(items)) if has_more else None
        return {
            "status": "AVAILABLE" if items else "UNAVAILABLE",
            "data_source": "PUBLIC_NSE_EOD",
            "timeframe": "1D_EOD",
            "is_intraday": False,
            "timezone": "Asia/Kolkata",
            "requires_broker_auth": False,
            "session_date": target_date,
            "latest_available_session": latest_date,
            "available_dates": all_dates,
            "total_session_rows": total_session_rows,
            "matched_rows": matched_rows,
            "limit": effective_limit,
            "offset": effective_offset,
            "returned_rows": len(items),
            "has_more": has_more,
            "next_offset": next_offset,
            "rows": items,
        }
