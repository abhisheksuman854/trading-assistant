"""Public NSE EOD Research Service with Unified Observation Provenance (stdlib only).

Reads verified normalized NSE EOD datasets under ``TRADELENS_RESEARCH_DATA_ROOT``
(``prospective/archive/normalized/``) without requiring Angel One authentication.
Strictly separates 1D EOD observations from intraday candles and never fabricates
missing bars, delivery records, or F&O OI units.
"""

from __future__ import annotations

import csv
import json
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.data.session_clock import IST_ZONE, IndianMarketSessionClock
from backend.app.config.paths import resolve_research_data_root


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

    ALLOWED_ARCHIVE_SUBDIRS = {"normalized", "normalized_candidate_30", "normalized_candidate_32", "normalized_candidate_34"}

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

    DEFAULT_TERMINAL_INDICES: Tuple[Tuple[str, str], ...] = (
        ("NIFTY 50", "Nifty 50"),
        ("BANKNIFTY", "Nifty Bank"),
        ("FINNIFTY", "Nifty Financial Services"),
        ("MIDCPNIFTY", "Nifty Midcap Select"),
        ("INDIA VIX", "India VIX"),
    )

    SECTOR_TERMINAL_INDICES: Tuple[Tuple[str, str], ...] = (
        ("NIFTY IT", "Nifty IT"),
        ("NIFTY PHARMA", "Nifty Pharma"),
        ("NIFTY FMCG", "Nifty FMCG"),
        ("NIFTY AUTO", "Nifty Auto"),
        ("NIFTY METAL", "Nifty Metal"),
    )

    def get_market_movers(
        self,
        *,
        session_date: Optional[str] = None,
        liquidity_threshold: float = 2_500_000.0,
        top_n: int = 5,
        heatmap_limit: int = 24,
    ) -> Dict[str, Any]:
        """
        Compute deterministic EQ-series historical EOD top gainers, top losers, and
        top-N-by-turnover heatmap tiles from cm_eq_isin_prospective.csv.
        Never labels EOD values as LIVE and never invents sector or market-cap weights.
        """
        _, cm_path, _ = self._paths()
        empty: Dict[str, Any] = {
            "top_gainers": [],
            "top_losers": [],
            "heatmap_tiles": [],
            "liquidity_threshold": float(liquidity_threshold),
            "session_date": session_date,
            "previous_session_date": None,
            "data_status": "UNAVAILABLE",
            "source": "PUBLIC_NSE_EOD",
            "is_live": False,
        }
        if not cm_path.exists():
            return empty

        seen: set[Tuple[str, str, str]] = set()
        dates_set: set[str] = set()
        by_isin: Dict[str, Dict[str, Dict[str, Any]]] = {}

        with cm_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                dt = str(row.get("date") or row.get("session_date") or "").strip()
                isin = str(row.get("isin") or "").strip().upper()
                series = str(row.get("series") or "").strip().upper()
                symbol = str(row.get("symbol") or "").strip().upper()
                if not dt or not isin or not symbol:
                    continue
                if series != "EQ":
                    continue
                key = (dt, isin, series)
                if key in seen:
                    continue
                seen.add(key)
                dates_set.add(dt)
                by_isin.setdefault(isin, {})[dt] = {
                    "symbol": symbol,
                    "isin": isin,
                    "close": _safe_float(row.get("close")),
                    "prev_close": _safe_float(row.get("prev_close")),
                    "turnover": _safe_float(row.get("turnover_inr") if "turnover_inr" in row else row.get("turnover")),
                    "volume": _safe_float(row.get("volume")),
                }

        sorted_dates = sorted(dates_set)
        if not sorted_dates:
            return empty

        target_dt = session_date if session_date and session_date in dates_set else sorted_dates[-1]
        target_idx = sorted_dates.index(target_dt)
        prev_dt = sorted_dates[target_idx - 1] if target_idx > 0 else None
        if prev_dt is None:
            empty["session_date"] = target_dt
            return empty

        eligible: List[Dict[str, Any]] = []
        for isin, dmap in by_isin.items():
            cur = dmap.get(target_dt)
            prev = dmap.get(prev_dt)
            if cur is None or prev is None:
                continue
            cur_close = cur["close"]
            prev_close = prev["close"]
            turn = cur["turnover"]
            if cur_close is None or cur_close <= 0:
                continue
            if prev_close is None or prev_close <= 0:
                continue
            if turn is None or turn < 0 or turn < float(liquidity_threshold):
                continue
            chg_pts = round(cur_close - prev_close, 2)
            chg_pct = round(((cur_close - prev_close) / prev_close) * 100.0, 2)
            vol = cur["volume"]
            eligible.append(
                {
                    "symbol": cur["symbol"],
                    "isin": isin,
                    "close": round(cur_close, 2),
                    "prev_close": round(prev_close, 2),
                    "change_pts": chg_pts,
                    "change_pct": chg_pct,
                    "turnover": round(turn, 2),
                    "volume": int(vol) if vol is not None and vol >= 0 else None,
                    "session_date": target_dt,
                    "previous_session_date": prev_dt,
                    "source": "PUBLIC_NSE_EOD",
                    "data_status": "HISTORICAL_EOD",
                }
            )

        top_gainers = sorted(
            eligible,
            key=lambda r: (-r["change_pct"], -r["turnover"], r["symbol"]),
        )[: max(0, int(top_n))]
        top_losers = sorted(
            eligible,
            key=lambda r: (r["change_pct"], -r["turnover"], r["symbol"]),
        )[: max(0, int(top_n))]
        heatmap_tiles = sorted(
            eligible,
            key=lambda r: (-r["turnover"], r["symbol"]),
        )[: max(0, min(24, int(heatmap_limit)))]

        return {
            "top_gainers": top_gainers,
            "top_losers": top_losers,
            "heatmap_tiles": heatmap_tiles,
            "liquidity_threshold": float(liquidity_threshold),
            "session_date": target_dt,
            "previous_session_date": prev_dt,
            "data_status": "HISTORICAL_EOD" if eligible else "UNAVAILABLE",
            "source": "PUBLIC_NSE_EOD",
            "is_live": False,
        }

    def get_latest_index_snapshots(
        self,
        symbols: Sequence[Tuple[str, str]] = DEFAULT_TERMINAL_INDICES,
        *,
        now_ist: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Return verified canonical HISTORICAL_EOD index snapshots from indices_daily.csv.
        Never labels EOD values as LIVE or DELAYED and never substitutes missing values with 0.
        Deduplicates by (index_name, session_date) and requires positive finite close values.
        """
        idx_rows = self._load_indices_rows()
        by_name: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for row in idx_rows:
            name = str(row.get("index_name") or "").strip()
            dt_str = str(row.get("date") or "").strip()
            if not name or not dt_str:
                continue
            bucket = by_name.setdefault(name.lower(), {})
            if dt_str not in bucket:
                bucket[dt_str] = row

        ref_now = IndianMarketSessionClock.to_ist(now_ist) if now_ist else IndianMarketSessionClock.now_ist()
        expected_latest = self.latest_expected_completed_session(now_ist=ref_now)
        out: List[Dict[str, Any]] = []

        for display_sym, csv_name in symbols:
            entries_map = by_name.get(csv_name.lower(), {})
            entries = sorted(entries_map.items(), key=lambda item: item[0])
            valid_entries = [
                (dt_str, row, c_val)
                for dt_str, row in entries
                if (c_val := _safe_float(row.get("close"))) is not None and c_val > 0
            ]
            if not valid_entries:
                reason = (
                    f"Verified EOD index data for {csv_name} is not available."
                    if not entries
                    else f"No valid positive closing value available for {csv_name}."
                )
                out.append(
                    {
                        "symbol": display_sym,
                        "index_name": csv_name,
                        "exchange": "NSE",
                        "value": None,
                        "previous_close": None,
                        "change_pts": None,
                        "change_pct": None,
                        "open": None,
                        "high": None,
                        "low": None,
                        "close": None,
                        "volume": None,
                        "turnover_cr": None,
                        "session_date": entries[-1][0] if entries else None,
                        "data_status": "UNAVAILABLE",
                        "presentation_status": "UNAVAILABLE",
                        "freshness_status": "UNAVAILABLE",
                        "source": "PUBLIC_NSE_EOD",
                        "data_source": "PUBLIC_NSE_EOD",
                        "is_live": False,
                        "reason": reason,
                    }
                )
                continue

            latest_dt, latest_row, close_val = valid_entries[-1]
            prev_close = valid_entries[-2][2] if len(valid_entries) >= 2 else None
            prev_session_date = valid_entries[-2][0] if len(valid_entries) >= 2 else None
            if prev_close is not None and prev_close > 0:
                chg_pts = round(close_val - prev_close, 2)
                chg_pct = round((chg_pts / prev_close) * 100.0, 2)
            else:
                chg_pts = None
                chg_pct = None

            open_val = _safe_float(latest_row.get("open"))
            high_val = _safe_float(latest_row.get("high"))
            low_val = _safe_float(latest_row.get("low"))
            vol_val = _safe_float(latest_row.get("volume"))
            turn_val = _safe_float(latest_row.get("turnover_cr"))

            missing_after = self.missing_sessions_between(latest_dt, expected_latest)
            is_stale = len(missing_after) > 5
            pres_status = "STALE" if is_stale else "HISTORICAL_EOD"
            out.append(
                {
                    "symbol": display_sym,
                    "index_name": csv_name,
                    "exchange": "NSE",
                    "value": round(close_val, 2),
                    "previous_close": round(prev_close, 2) if prev_close is not None else None,
                    "previous_session_date": prev_session_date,
                    "change_pts": chg_pts,
                    "change_pct": chg_pct,
                    "open": round(open_val, 2) if open_val is not None and open_val > 0 else None,
                    "high": round(high_val, 2) if high_val is not None and high_val > 0 else None,
                    "low": round(low_val, 2) if low_val is not None and low_val > 0 else None,
                    "close": round(close_val, 2),
                    "volume": int(vol_val) if vol_val is not None and vol_val >= 0 else None,
                    "turnover_cr": round(turn_val, 2) if turn_val is not None and turn_val >= 0 else None,
                    "session_date": latest_dt,
                    "source_timestamp": f"{latest_dt}T15:30:00+05:30",
                    "data_status": "HISTORICAL_EOD",
                    "presentation_status": pres_status,
                    "freshness_status": pres_status,
                    "source": "PUBLIC_NSE_EOD",
                    "data_source": "PUBLIC_NSE_EOD",
                    "is_live": False,
                    "is_stale": is_stale,
                    "missing_sessions_count": len(missing_after),
                }
            )
        return out

    def latest_expected_completed_session(self, *, now_ist: Optional[datetime] = None) -> str:
        """
        Return the latest completed NSE trading session date (YYYY-MM-DD).
        Before 18:00 IST on a trading day, today's EOD is not assumed published yet.
        """
        ref = IndianMarketSessionClock.to_ist(now_ist) if now_ist else IndianMarketSessionClock.now_ist()
        d = ref.date()
        if self.clock.is_trading_day(d) and (ref.hour, ref.minute) >= (18, 0):
            return d.isoformat()
        d = d - timedelta(days=1)
        while not self.clock.is_trading_day(d):
            d = d - timedelta(days=1)
        return d.isoformat()

    def missing_sessions_between(self, latest_imported: Optional[str], expected_latest: str) -> List[str]:
        """List completed NSE trading days strictly after latest_imported up to expected_latest."""
        if not latest_imported:
            return [expected_latest]
        try:
            start_d = date.fromisoformat(latest_imported) + timedelta(days=1)
            end_d = date.fromisoformat(expected_latest)
        except ValueError:
            return []
        missing: List[str] = []
        cur = start_d
        while cur <= end_d:
            if self.clock.is_trading_day(cur):
                missing.append(cur.isoformat())
            cur += timedelta(days=1)
        return missing

    def get_sync_status(
        self,
        *,
        archive_source: str = "original_10",
        sync_state_path: Optional[Path] = None,
        now_ist: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Return the single trustworthy EOD synchronization status contract."""
        st = self.get_status()
        latest_imported = st.get("latest_date")
        expected_latest = self.latest_expected_completed_session(now_ist=now_ist)
        missing = self.missing_sessions_between(latest_imported, expected_latest)

        persisted: Dict[str, Any] = {}
        if sync_state_path and Path(sync_state_path).exists():
            try:
                loaded = json.loads(Path(sync_state_path).read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    persisted = loaded
            except Exception:
                persisted = {}

        available_set = set(st.get("available_dates") or [])
        persisted_pending = [
            str(d).strip()
            for d in (persisted.get("pending_sessions") or [])
            if str(d).strip() and str(d).strip() not in available_set and self.clock.is_trading_day(date.fromisoformat(str(d).strip()))
        ]
        missing = sorted(set(missing) | set(persisted_pending))

        persisted_watermark = persisted.get("last_validated_session_date")
        if persisted_pending and persisted_watermark and latest_imported and persisted_watermark < latest_imported:
            effective_watermark = persisted_watermark
        else:
            effective_watermark = persisted_watermark or latest_imported

        if st["status"] == "AVAILABLE" and not missing:
            avail = "UP_TO_DATE"
            sync_label = "UP TO DATE"
        elif st["status"] == "AVAILABLE":
            avail = "STALE_MISSING_SESSIONS"
            persisted_state = str(persisted.get("sync_state") or "")
            if persisted_state in {"WAITING FOR NSE PUBLICATION", "SYNC FAILED", "SYNCING"}:
                sync_label = persisted_state
            elif len(missing) > 5:
                sync_label = "STALE"
            else:
                sync_label = "MISSING SESSIONS"
        elif st["status"] == "PARTIAL_OR_INCOMPLETE":
            avail = "PARTIAL"
            sync_label = "SYNC FAILED"
        else:
            avail = "UNAVAILABLE"
            sync_label = "STALE"

        from backend.app.runtime.eod_sync import inspect_scheduler_status
        sched = inspect_scheduler_status()

        return {
            "archive_source": archive_source,
            "sync_state": sync_label,
            "last_fetch_attempt_at": persisted.get("last_fetch_attempt_at"),
            "last_successful_fetch_at": persisted.get("last_successful_fetch_at"),
            "last_validated_session_date": effective_watermark,
            "last_imported_session_date": latest_imported,
            "last_dashboard_session_date": latest_imported,
            "expected_latest_session_date": expected_latest,
            "source_name": "PUBLIC_NSE_EOD (nsearchives.nseindia.com)",
            "source_status": "SCHEDULED_LAUNCHD" if sched["scheduler_enabled"] else "MANUAL_SYNC_ONLY_NO_SCHEDULER",
            "validation_status": "VALIDATED" if st["status"] == "AVAILABLE" else st["status"],
            "missing_sessions": missing,
            "pending_sessions": persisted_pending,
            "last_error": persisted.get("last_error"),
            "availability_status": avail,
            "scheduler_installed": sched["scheduler_installed"],
            "scheduler_enabled": sched["scheduler_enabled"],
            "scheduler_active": sched["scheduler_enabled"],
            "last_scheduler_execution": persisted.get("last_scheduler_execution"),
            "next_scheduled_execution": "Mon-Fri 18:30 IST" if sched["scheduler_enabled"] else None,
        }

    def sync_missing_sessions(
        self,
        *,
        acquire_fn: Callable[[str], Dict[str, Any]],
        sync_state_path: Path,
        archive_source: str = "original_10",
        max_retries: int = 2,
        backoff_seconds: float = 0.0,
        now_ist: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Safely synchronize missing NSE EOD sessions with bounded retries and atomic watermark updates.
        Never advances last_validated_session_date on failed or partial acquisition.
        """
        pre = self.get_sync_status(archive_source=archive_source, sync_state_path=sync_state_path, now_ist=now_ist)
        missing = list(pre["missing_sessions"])
        attempt_ts = datetime.now(timezone.utc).isoformat()
        existing_watermark = pre.get("last_validated_session_date")
        existing_success_ts = pre.get("last_successful_fetch_at")

        acquired: List[str] = []
        last_error: Optional[str] = None

        for dt_str in missing:
            ok = False
            for attempt in range(max_retries + 1):
                try:
                    res = acquire_fn(dt_str)
                    if isinstance(res, dict) and res.get("status") in {"ACQUIRED", "VALIDATED", "SUCCESS"}:
                        acquired.append(dt_str)
                        existing_watermark = dt_str
                        existing_success_ts = datetime.now(timezone.utc).isoformat()
                        ok = True
                        break
                    last_error = str((res or {}).get("error") or f"Incomplete acquisition for {dt_str}")
                except FileNotFoundError as exc:
                    last_error = str(exc)
                    break  # 404 holiday/not published -> do not retry
                except Exception as exc:
                    last_error = str(exc)
                if attempt < max_retries and backoff_seconds > 0:
                    time.sleep(backoff_seconds * (2 ** attempt))
            if not ok:
                break

        state_payload = {
            "last_fetch_attempt_at": attempt_ts,
            "last_successful_fetch_at": existing_success_ts,
            "last_validated_session_date": existing_watermark,
            "last_error": last_error,
        }
        sync_state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = sync_state_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(state_payload, indent=2), encoding="utf-8")
        os.replace(tmp_path, sync_state_path)

        return {
            "acquired_sessions": acquired,
            "remaining_missing_sessions": [d for d in missing if d not in acquired],
            "last_validated_session_date": existing_watermark,
            "last_error": last_error,
            "ok": len(acquired) == len(missing) and last_error is None,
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
