"""Local-first Personal Watchlist store and evidence-enrichment service.

Persists user-saved NSE instruments in ``state_dir / "personal_watchlist.json"``
using atomic temporary-file replacement. Works completely offline in Public NSE
Research Mode without requiring Angel One authentication, and enriches saved
symbols with live quotes only when existing LIVE gates pass.

Broker watchlist synchronisation is explicitly NOT supported by Angel One
SmartAPI in this codebase and is never implied.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SYMBOL_PATTERN = re.compile(r"^[A-Z0-9&._-]{1,32}$")
ISIN_PATTERN = re.compile(r"^IN[A-Z0-9]{10}$")

STATUS_SAVED = "SAVED"
STATUS_NOT_SAVED = "NOT SAVED"
EOD_AVAILABLE = "EOD DATA AVAILABLE"
EOD_UNAVAILABLE = "EOD DATA UNAVAILABLE"
LIVE_AVAILABLE = "LIVE QUOTE AVAILABLE"
LIVE_UNAVAILABLE = "LIVE QUOTE UNAVAILABLE"
BROKER_DISCONNECTED = "BROKER DISCONNECTED"
BROKER_SYNC_UNSUPPORTED = "BROKER SYNC NOT AVAILABLE / NOT VERIFIED"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_symbol(raw: Any) -> str:
    sym = str(raw or "").strip().upper()
    if not sym or not SYMBOL_PATTERN.match(sym):
        raise ValueError("Invalid instrument symbol; expected 1-32 uppercase NSE symbol characters.")
    return sym


def normalize_isin(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    val = str(raw).strip().upper()
    if not val:
        return None
    if not ISIN_PATTERN.match(val):
        raise ValueError("Invalid ISIN; expected 12-character Indian ISIN starting with 'IN'.")
    return val


def canonical_watch_key(symbol: str, isin: Optional[str] = None) -> str:
    return isin if isin else f"SYM:{symbol}"


class PersonalWatchlistStore:
    """Thread-safe, local-first JSON store for Personal Watchlist items."""

    FILENAME = "personal_watchlist.json"

    def __init__(self, state_dir: Path | str) -> None:
        self.state_dir = Path(state_dir)
        self.store_path = self.state_dir / self.FILENAME
        self._lock = threading.RLock()
        self._persistence_status = "OK"
        self._persistence_warning: Optional[str] = None
        self._items: List[Dict[str, Any]] = self._load_initial()

    def _load_initial(self) -> List[Dict[str, Any]]:
        if not self.store_path.exists():
            return []
        try:
            raw = self.store_path.read_text(encoding="utf-8")
            payload = json.loads(raw)
            if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                raise ValueError("Malformed personal_watchlist.json structure")
            cleaned: List[Dict[str, Any]] = []
            seen_keys = set()
            for entry in payload["items"]:
                if not isinstance(entry, dict):
                    continue
                sym = normalize_symbol(entry.get("symbol"))
                isin = normalize_isin(entry.get("isin"))
                key = canonical_watch_key(sym, isin)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                cleaned.append(
                    {
                        "key": key,
                        "symbol": sym,
                        "isin": isin,
                        "instrument_name": str(entry.get("instrument_name") or sym).strip()[:120],
                        "exchange": str(entry.get("exchange") or "NSE").strip().upper() or "NSE",
                        "source_archive": str(entry.get("source_archive") or "").strip() or None,
                        "observation_date": str(entry.get("observation_date") or "").strip() or None,
                        "added_at_utc": str(entry.get("added_at_utc") or _utc_now_iso()),
                        "last_refreshed_at_utc": str(entry.get("last_refreshed_at_utc") or "").strip() or None,
                    }
                )
            return cleaned
        except Exception as exc:
            # Never silently delete or overwrite malformed persisted user data.
            self._persistence_status = "CORRUPTED_PRESERVED"
            self._persistence_warning = f"Persisted watchlist file could not be parsed ({exc}); existing file preserved."
            return []

    def _persist(self) -> None:
        if self._persistence_status == "CORRUPTED_PRESERVED":
            # Preserve corrupt original file under a backup name before writing new valid state.
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup = self.state_dir / f"personal_watchlist.corrupt.{ts}.json"
            try:
                if self.store_path.exists() and not backup.exists():
                    os.replace(self.store_path, backup)
            except OSError:
                pass
            self._persistence_status = "RECOVERED_WITH_BACKUP"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "updated_at_utc": _utc_now_iso(),
            "items": self._items,
        }
        raw = json.dumps(payload, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".pw_", suffix=".tmp", dir=str(self.state_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.store_path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    def list_raw_items(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._items]

    def _find_index(self, symbol: Optional[str], isin: Optional[str], key: Optional[str] = None) -> int:
        for idx, it in enumerate(self._items):
            if key and it.get("key") == key:
                return idx
            if isin and it.get("isin") == isin:
                return idx
            if symbol and it.get("symbol") == symbol:
                return idx
        return -1

    def add_item(
        self,
        *,
        symbol: Any,
        isin: Any = None,
        instrument_name: Any = None,
        exchange: Any = "NSE",
        source_archive: Any = None,
        observation_date: Any = None,
    ) -> Dict[str, Any]:
        sym = normalize_symbol(symbol)
        norm_isin = normalize_isin(isin)
        exch = str(exchange or "NSE").strip().upper() or "NSE"
        if exch not in {"NSE", "BSE"}:
            raise ValueError("Unsupported exchange; expected NSE or BSE.")
        name = str(instrument_name or sym).strip()[:120] or sym
        src_arch = str(source_archive or "").strip() or None
        obs_date = str(observation_date or "").strip() or None

        with self._lock:
            existing_idx = self._find_index(sym, norm_isin)
            if existing_idx >= 0:
                existing = dict(self._items[existing_idx])
                return {
                    "status": STATUS_SAVED,
                    "already_saved": True,
                    "item": existing,
                    "count": len(self._items),
                }
            record = {
                "key": canonical_watch_key(sym, norm_isin),
                "symbol": sym,
                "isin": norm_isin,
                "instrument_name": name,
                "exchange": exch,
                "source_archive": src_arch,
                "observation_date": obs_date,
                "added_at_utc": _utc_now_iso(),
                "last_refreshed_at_utc": None,
            }
            self._items.append(record)
            self._persist()
            return {
                "status": STATUS_SAVED,
                "already_saved": False,
                "item": dict(record),
                "count": len(self._items),
            }

    def remove_item(
        self,
        *,
        key: Any = None,
        symbol: Any = None,
        isin: Any = None,
    ) -> Dict[str, Any]:
        norm_key = str(key or "").strip().upper() or None
        norm_sym = str(symbol or "").strip().upper() or None
        norm_isin = str(isin or "").strip().upper() or None
        if not norm_key and not norm_sym and not norm_isin:
            raise ValueError("Must provide key, symbol, or isin to remove.")

        with self._lock:
            idx = self._find_index(norm_sym, norm_isin, key=norm_key)
            if idx < 0:
                return {
                    "status": STATUS_NOT_SAVED,
                    "removed": False,
                    "count": len(self._items),
                }
            removed_item = self._items.pop(idx)
            self._persist()
            return {
                "status": STATUS_NOT_SAVED,
                "removed": True,
                "item": dict(removed_item),
                "count": len(self._items),
            }

    def build_enriched_view(
        self,
        *,
        archive_source: str = "original_10",
        session_date: Optional[str] = None,
        eod_lookup_fn: Optional[Callable[[str, Optional[str]], Dict[str, Any]]] = None,
        live_snapshot: Optional[Dict[str, Any]] = None,
        live_quotes_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Build full Personal Watchlist response with EOD & gated live enrichment."""
        items = self.list_raw_items()
        snap = live_snapshot or {}
        signals = snap.get("signals") or {}
        auth_status = str(signals.get("broker_auth_status") or "EXPLICIT_AUTH_REQUIRED")
        data_status = str(snap.get("data_status") or "UNAVAILABLE")
        live_eligible = data_status == "LIVE" and auth_status == "AUTHENTICATED"
        broker_conn_state = "AUTHENTICATED" if auth_status == "AUTHENTICATED" else BROKER_DISCONNECTED

        eod_report: Dict[str, Any] = {}
        if eod_lookup_fn is not None:
            try:
                eod_report = eod_lookup_fn(archive_source, session_date) or {}
            except Exception:
                eod_report = {"status": "UNAVAILABLE", "reason": "EOD_LOOKUP_ERROR"}

        eod_available_flag = eod_report.get("status") == "AVAILABLE"
        eod_by_isin: Dict[str, Dict[str, Any]] = {}
        eod_by_sym: Dict[str, Dict[str, Any]] = {}
        for section in ("opportunity_shortlist", "etf_research_results", "all_analyzed_instruments"):
            for r in eod_report.get(section) or []:
                if not isinstance(r, dict):
                    continue
                if r.get("isin"):
                    eod_by_isin.setdefault(str(r["isin"]).upper(), r)
                if r.get("symbol"):
                    eod_by_sym.setdefault(str(r["symbol"]).upper(), r)

        # Also support avoid_watch entries for EOD presence/caution disclosure without fabricating scores.
        avoid_by_sym: Dict[str, Dict[str, Any]] = {}
        for aw in eod_report.get("avoid_watch") or []:
            if isinstance(aw, dict) and aw.get("symbol"):
                avoid_by_sym.setdefault(str(aw["symbol"]).upper(), aw)

        quotes_map = live_quotes_by_symbol if (live_eligible and isinstance(live_quotes_by_symbol, dict)) else {}
        now_iso = _utc_now_iso()
        enriched: List[Dict[str, Any]] = []
        for it in items:
            sym = it["symbol"]
            isin = it.get("isin")
            match = (eod_by_isin.get(isin) if isin else None) or eod_by_sym.get(sym)
            avoid_match = avoid_by_sym.get(sym) if match is None else None

            if eod_available_flag and match is not None:
                eod_block = {
                    "status": EOD_AVAILABLE,
                    "availability_detail": "AVAILABLE",
                    "freshness": eod_report.get("data_freshness") or "HISTORICAL_EOD",
                    "session_date": match.get("session_date") or eod_report.get("session_date"),
                    "archive_source": eod_report.get("archive_source") or archive_source,
                    "last_enriched_at_utc": now_iso,
                    "close": match.get("close"),
                    "daily_change_pct": match.get("daily_change_pct"),
                    "delivery_pct": match.get("delivery_pct"),
                    "delivery_evidence_state": match.get("delivery_evidence_state"),
                    "opportunity_score": match.get("total_score"),
                    "caution_status": match.get("caution_status"),
                    "risk_flags": match.get("risk_flags") or [],
                    "instrument_type": match.get("instrument_type"),
                    "isin": match.get("isin") or isin,
                }
            elif eod_available_flag and avoid_match is not None:
                eod_block = {
                    "status": EOD_AVAILABLE,
                    "availability_detail": "AVAILABLE",
                    "freshness": eod_report.get("data_freshness") or "HISTORICAL_EOD",
                    "session_date": eod_report.get("session_date"),
                    "archive_source": eod_report.get("archive_source") or archive_source,
                    "last_enriched_at_utc": now_iso,
                    "close": avoid_match.get("close"),
                    "daily_change_pct": avoid_match.get("daily_change_pct"),
                    "delivery_pct": None,
                    "delivery_evidence_state": "UNAVAILABLE",
                    "opportunity_score": None,
                    "caution_status": avoid_match.get("caution_status") or avoid_match.get("category"),
                    "risk_flags": avoid_match.get("reasons") or [],
                    "instrument_type": avoid_match.get("instrument_type"),
                    "isin": avoid_match.get("isin") or isin,
                }
            else:
                unavail_detail = "ABSENT_FROM_ARCHIVE" if eod_available_flag else "ARCHIVE_UNAVAILABLE"
                eod_block = {
                    "status": EOD_UNAVAILABLE,
                    "availability_detail": unavail_detail,
                    "reason": eod_report.get("reason") if not eod_available_flag else "INSTRUMENT_NOT_IN_ARCHIVE",
                    "freshness": "UNAVAILABLE",
                    "session_date": eod_report.get("session_date") or session_date,
                    "archive_source": eod_report.get("archive_source") or archive_source,
                    "last_enriched_at_utc": None,
                    "close": None,
                    "daily_change_pct": None,
                    "delivery_pct": None,
                    "delivery_evidence_state": "UNAVAILABLE",
                    "opportunity_score": None,
                    "caution_status": None,
                    "risk_flags": [],
                    "instrument_type": None,
                    "isin": isin,
                }

            lq = quotes_map.get(sym) if live_eligible else None
            if live_eligible and isinstance(lq, dict) and lq.get("cmp") is not None:
                live_block = {
                    "status": LIVE_AVAILABLE,
                    "cmp": lq.get("cmp"),
                    "change_pct": lq.get("change_pct"),
                    "exchange_time": lq.get("exchange_time"),
                    "last_updated_at_utc": now_iso,
                }
            else:
                live_block = {
                    "status": LIVE_UNAVAILABLE,
                    "cmp": None,
                    "change_pct": None,
                    "exchange_time": None,
                    "last_updated_at_utc": None,
                }

            timestamps_block = {
                "added_at_utc": it.get("added_at_utc"),
                "eod_session_date": eod_block.get("session_date"),
                "last_eod_enriched_at_utc": eod_block.get("last_enriched_at_utc"),
                "last_live_updated_at_utc": live_block.get("last_updated_at_utc"),
                "live_exchange_time": live_block.get("exchange_time"),
                "effective_last_updated_utc": (
                    live_block.get("last_updated_at_utc")
                    or eod_block.get("last_enriched_at_utc")
                    or it.get("added_at_utc")
                ),
            }

            enriched.append(
                {
                    **it,
                    "watchlist_status": STATUS_SAVED,
                    "eod": eod_block,
                    "live": live_block,
                    "timestamps": timestamps_block,
                }
            )

        refreshed_at = now_iso
        return {
            "items": enriched,
            "count": len(enriched),
            "archive_source": eod_report.get("archive_source") or archive_source,
            "archive_status": "AVAILABLE" if eod_available_flag else "UNAVAILABLE",
            "archive_reason": None if eod_available_flag else (eod_report.get("reason") or "ARCHIVE_UNAVAILABLE"),
            "session_date": eod_report.get("session_date") or session_date,
            "available_dates": eod_report.get("available_dates") or [],
            "last_refreshed_at_utc": refreshed_at,
            "broker_connection_status": broker_conn_state,
            "broker_sync_status": BROKER_SYNC_UNSUPPORTED,
            "order_execution_enabled": False,
            "persistence_status": self._persistence_status,
            "persistence_warning": self._persistence_warning,
            "storage_file": str(self.store_path),
        }
