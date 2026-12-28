"""Local-first historical candle cache and centralized rate-limit-aware scheduler."""

from __future__ import annotations

import json
import math
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class CandleCacheKey:
    provider: str
    exchange: str
    symbol: str
    token: str
    timeframe: str

    def to_filename(self) -> str:
        safe = lambda s: "".join(c if c.isalnum() or c in "-_" else "_" for c in str(s))
        return f"{safe(self.provider)}__{safe(self.exchange)}__{safe(self.symbol)}__{safe(self.token)}__{safe(self.timeframe)}.json"


def validate_candle(candle: Dict[str, Any]) -> bool:
    """Return True only if candle has valid OHLCV values and a non-empty timestamp."""
    if not isinstance(candle, dict):
        return False
    ts = candle.get("timestamp")
    if not ts or not isinstance(ts, str):
        return False
    try:
        o = float(candle["open"])
        h = float(candle["high"])
        l = float(candle["low"])
        c = float(candle["close"])
        v = float(candle.get("volume", 0.0))
    except (KeyError, TypeError, ValueError):
        return False
    if not all(math.isfinite(x) for x in (o, h, l, c, v)):
        return False
    if o <= 0 or h <= 0 or l <= 0 or c <= 0 or v < 0:
        return False
    if h < l:
        return False
    return True


class LocalCandleCache:
    """Atomic, local-first JSON cache for validated broker/historical candles."""

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else Path("runtime_state/candle_cache")
        self._lock = threading.Lock()

    def _path_for(self, key: CandleCacheKey) -> Path:
        return self.cache_dir / key.to_filename()

    def exists(self, key: CandleCacheKey) -> bool:
        """Read-only check whether a cache file exists on disk."""
        with self._lock:
            return self._path_for(key).exists()

    def load(self, key: CandleCacheKey) -> Dict[str, Any]:
        with self._lock:
            path = self._path_for(key)
            if not path.exists():
                return {
                    "key": key.__dict__,
                    "candles": [],
                    "retrieved_at_utc": None,
                    "source": key.provider,
                }
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("Invalid cache payload")
                return data
            except Exception:
                return {
                    "key": key.__dict__,
                    "candles": [],
                    "retrieved_at_utc": None,
                    "source": key.provider,
                }

    def get_candles(
        self,
        key: CandleCacheKey,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Return (candles, cache_hit) filtered by optional date prefix/range."""
        data = self.load(key)
        candles = data.get("candles") or []
        if not candles:
            return [], False
        if from_date or to_date:
            f_str = (from_date or "")[:10]
            t_str = (to_date or "9999-12-31")[:10]
            filtered = [
                c for c in candles
                if f_str <= str(c.get("timestamp", ""))[:10] <= t_str
            ]
            return filtered, len(filtered) > 0
        return list(candles), True

    def save_candles(
        self,
        key: CandleCacheKey,
        new_candles: List[Dict[str, Any]],
        source: Optional[str] = None,
    ) -> int:
        """Validate, deduplicate by timestamp, and atomically persist candles."""
        valid = [c for c in (new_candles or []) if validate_candle(c)]
        if not valid:
            return 0

        with self._lock:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            path = self._path_for(key)
            existing: List[Dict[str, Any]] = []
            if path.exists():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    existing = raw.get("candles") or []
                except Exception:
                    existing = []

            by_ts: Dict[str, Dict[str, Any]] = {}
            for c in existing:
                if validate_candle(c):
                    by_ts[str(c["timestamp"])] = c
            for c in valid:
                by_ts[str(c["timestamp"])] = c

            merged = [by_ts[ts] for ts in sorted(by_ts.keys())]
            payload = {
                "key": key.__dict__,
                "source": source or key.provider,
                "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
                "candle_count": len(merged),
                "candles": merged,
            }
            tmp_path = path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp_path, path)
            return len(valid)


@dataclass
class SchedulerResult:
    candles: List[Dict[str, Any]] = field(default_factory=list)
    cache_hit: bool = False
    rate_limited: bool = False
    auth_invalidated: bool = False
    error_category: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


class HistoricalRequestScheduler:
    """Centralized, serialized, rate-limit-aware scheduler for historical candle requests."""

    def __init__(
        self,
        cache: Optional[LocalCandleCache] = None,
        min_interval_sec: float = 1.5,
        cooldown_sec: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cache = cache or LocalCandleCache()
        self.min_interval_sec = float(min_interval_sec)
        self.cooldown_sec = float(cooldown_sec)
        self._clock = clock
        self._sleep = sleeper
        self._lock = threading.Lock()
        self._last_request_at: float = 0.0
        self._cooldown_until: float = 0.0
        self._key_diagnostics: Dict[str, Dict[str, Any]] = {}

    def in_cooldown(self) -> bool:
        return self._clock() < self._cooldown_until

    def get_cooldown_state(self) -> Dict[str, Any]:
        """Return read-only scheduler cooldown and pacing policy state."""
        now = self._clock()
        active = now < self._cooldown_until
        remaining = round(max(0.0, self._cooldown_until - now), 2) if active else 0.0
        return {
            "cooldown_active": active,
            "cooldown_remaining_sec": remaining,
            "min_interval_sec": self.min_interval_sec,
            "cooldown_sec": self.cooldown_sec,
            "max_concurrency": 1,
            "cache_first": True,
            "auto_recovery_enabled": False,
        }

    def get_key_diagnostic(self, key: CandleCacheKey) -> Optional[Dict[str, Any]]:
        """Return a read-only copy of the last observed outcome for key, if any."""
        with self._lock:
            diag = self._key_diagnostics.get(key.to_filename())
            return dict(diag) if diag is not None else None

    @staticmethod
    def classify_error(http_status: Optional[int], error_code: str = "", message: str = "") -> Tuple[str, bool, bool]:
        """Return (category, is_rate_limit, should_invalidate_auth)."""
        msg_lower = (message or "").lower()
        code_upper = (error_code or "").upper()
        if http_status == 401:
            return "AUTH_EXPIRED", False, True
        if http_status == 403 or code_upper == "AB1021" or "exceeding access rate" in msg_lower:
            return "REST_FORBIDDEN", True, False
        if code_upper == "AB1004":
            return "PROVIDER_SERVICE_ERROR", False, False
        if http_status and http_status >= 500:
            return "PROVIDER_SERVER_ERROR", False, False
        return "NETWORK_OR_UNKNOWN", False, False

    def acquire_candles(
        self,
        key: CandleCacheKey,
        fetcher: Callable[[], List[Dict[str, Any]]],
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        force_refresh: bool = False,
    ) -> SchedulerResult:
        """Return cached candles on hit, or serialize a paced broker fetch on miss."""
        if not force_refresh:
            cached, hit = self.cache.get_candles(key, from_date=from_date, to_date=to_date)
            if hit:
                return SchedulerResult(candles=cached, cache_hit=True)

        with self._lock:
            # Re-check cache inside lock in case a concurrent caller just populated it
            if not force_refresh:
                cached, hit = self.cache.get_candles(key, from_date=from_date, to_date=to_date)
                if hit:
                    return SchedulerResult(candles=cached, cache_hit=True)

            now = self._clock()
            if now < self._cooldown_until:
                return SchedulerResult(
                    candles=[],
                    cache_hit=False,
                    rate_limited=True,
                    error_category="REST_FORBIDDEN",
                    error_code="COOLDOWN_ACTIVE",
                    error_message="Historical candle scheduler is in rate-limit cooldown.",
                )

            elapsed = now - self._last_request_at
            if self._last_request_at > 0 and elapsed < self.min_interval_sec:
                self._sleep(self.min_interval_sec - elapsed)

            self._last_request_at = self._clock()
            attempt_ts = datetime.now(timezone.utc).isoformat()
            k_id = key.to_filename()
            try:
                candles = fetcher() or []
                saved_cnt = self.cache.save_candles(key, candles, source=key.provider)
                prev_diag = self._key_diagnostics.get(k_id, {})
                self._key_diagnostics[k_id] = {
                    "last_attempt_at_utc": attempt_ts,
                    "last_success_at_utc": attempt_ts if saved_cnt > 0 else prev_diag.get("last_success_at_utc"),
                    "last_error_category": None,
                    "last_error_code": None,
                    "last_http_status": None,
                    "last_error_message": None,
                }
                return SchedulerResult(candles=candles, cache_hit=False)
            except Exception as exc:
                http_status = getattr(exc, "http_status", None)
                error_code = getattr(exc, "error_code", "") or ""
                message = str(exc)
                cat, is_rl, inv_auth = self.classify_error(http_status, error_code, message)
                if is_rl:
                    self._cooldown_until = self._clock() + self.cooldown_sec
                prev_diag = self._key_diagnostics.get(k_id, {})
                self._key_diagnostics[k_id] = {
                    "last_attempt_at_utc": attempt_ts,
                    "last_success_at_utc": prev_diag.get("last_success_at_utc"),
                    "last_error_category": cat,
                    "last_error_code": error_code or (f"HTTP_{http_status}" if http_status else "ERROR"),
                    "last_http_status": http_status,
                    "last_error_message": message[:300],
                }
                return SchedulerResult(
                    candles=[],
                    cache_hit=False,
                    rate_limited=is_rl,
                    auth_invalidated=inv_auth,
                    error_category=cat,
                    error_code=error_code or (f"HTTP_{http_status}" if http_status else "ERROR"),
                    error_message=message,
                )


def build_candle_readiness_status(
    cache: LocalCandleCache,
    scheduler: HistoricalRequestScheduler,
    key: CandleCacheKey,
    *,
    broker_authenticated: bool = False,
    last_error_category: Optional[str] = None,
    min_required_candles: int = 1,
) -> Dict[str, Any]:
    """Build an evidence-based candle availability & scanner readiness summary."""
    data = cache.load(key)
    candles = [c for c in (data.get("candles") or []) if validate_candle(c)]
    count = len(candles)
    first_ts = str(candles[0]["timestamp"]) if count > 0 else None
    last_ts = str(candles[-1]["timestamp"]) if count > 0 else None
    retrieved_at = data.get("retrieved_at_utc")
    is_complete = count >= max(1, int(min_required_candles))
    in_cooldown = scheduler.in_cooldown()

    if in_cooldown or last_error_category == "REST_FORBIDDEN":
        readiness = "RATE_LIMITED"
        reason = (
            "Angel One rejected historical candle acquisition because of request throttling. "
            "Previously cached valid candles may still be available."
        )
    elif not broker_authenticated and count == 0:
        readiness = "AUTH_REQUIRED"
        reason = "Connect your broker manually before requesting broker-provided data."
    elif count == 0:
        readiness = "UNAVAILABLE"
        reason = "The scanner cannot generate a supported result for this symbol and timeframe."
    elif not is_complete:
        readiness = "INCOMPLETE"
        reason = f"Only {count} of {min_required_candles} required candles are cached."
    else:
        readiness = "CACHED"
        reason = "Using locally cached historical candles (not live market data)."

    return {
        "data_source": data.get("source") or key.provider,
        "provider": key.provider,
        "exchange": key.exchange,
        "symbol": key.symbol,
        "timeframe": key.timeframe,
        "available_candle_count": count,
        "first_candle_timestamp": first_ts,
        "last_candle_timestamp": last_ts,
        "retrieved_at_utc": retrieved_at,
        "cache_hit": count > 0,
        "cache_status": "CACHED" if count > 0 else "UNAVAILABLE",
        "data_freshness": "STALE" if count > 0 else "UNAVAILABLE",
        "is_complete": is_complete,
        "scanner_readiness": readiness,
        "unavailable_reason": reason,
    }


SCANNER_REQUIREMENTS_BY_STRATEGY: Dict[str, int] = {
    "market_scanner_20d": 21,   # DEFAULT_BREAKOUT_LOOKBACK (20) + 1 in market_scanner.py
    "technicals_ema50": 50,     # calculate_ema(closes, 50) in technicals.py
    "market_scanner_50d": 51,   # DEFAULT_EXTENDED_BREAKOUT_LOOKBACK (50) + 1 in market_scanner.py
    "technicals_ema200": 200,   # calculate_ema(closes, 200) in technicals.py
}

VERIFIED_STRATEGY_SPECS: Dict[str, Dict[str, Any]] = {
    "market_scanner_20d": {
        "required_candles": 21,
        "source": "backend/app/core/market_scanner.py:451 (DEFAULT_BREAKOUT_LOOKBACK + 1)",
        "additional_conditions": ["VALID_OHLCV", "CHRONOLOGICAL_ORDER", "NO_CA_DISCONTINUITY", "VOLUME_AND_TURNOVER"],
    },
    "technicals_ema50": {
        "required_candles": 50,
        "source": "backend/app/core/technicals.py:848 (calculate_ema(closes, 50))",
        "additional_conditions": ["VALID_OHLCV", "NON_NULL_CLOSES", "CHRONOLOGICAL_ORDER"],
    },
    "market_scanner_50d": {
        "required_candles": 51,
        "source": "backend/app/core/market_scanner.py:59,248 (DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1)",
        "additional_conditions": ["VALID_OHLCV", "CHRONOLOGICAL_ORDER", "NO_CA_DISCONTINUITY"],
    },
    "technicals_ema200": {
        "required_candles": 200,
        "source": "backend/app/core/technicals.py:849 (calculate_ema(closes, 200))",
        "additional_conditions": ["VALID_OHLCV", "NON_NULL_CLOSES", "CHRONOLOGICAL_ORDER"],
    },
}


def _parse_iso_ts(ts: Optional[str]) -> Optional[datetime]:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def compute_universe_candle_coverage(
    cache: LocalCandleCache,
    scheduler: HistoricalRequestScheduler,
    universe: List[Dict[str, Any]],
    *,
    provider: str = "angel_one",
    timeframe: str = "ONE_DAY",
    strategy: Optional[str] = None,
    required_candle_count: Optional[int] = None,
    user_threshold_mode: bool = False,
    broker_authenticated: bool = False,
    last_error_category: Optional[str] = None,
    last_auth_error: Optional[Dict[str, Any]] = None,
    last_rest_error: Optional[Dict[str, Any]] = None,
    freshness_max_age_seconds: Optional[float] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Read-only coverage summary across all eligible watchlist/universe stocks."""
    from backend.app.data.candle_recovery import (
        classify_symbol_recovery,
        detect_ca_discontinuity,
        summarize_recovery_intelligence,
    )

    strat_key = (strategy or "").strip() or None
    strat_spec = VERIFIED_STRATEGY_SPECS.get(strat_key) if strat_key else None
    if strat_key is not None and strat_spec is None:
        raise ValueError(f"Unknown or unverified strategy '{strategy}'.")

    if strat_spec is not None:
        req_verified = True
        req_count: Optional[int] = int(strat_spec["required_candles"])
        requirements_status = "VERIFIED"
        threshold_kind = "STRATEGY_VERIFIED"
    elif required_candle_count is not None and user_threshold_mode:
        req_verified = False
        req_count = max(1, int(required_candle_count))
        requirements_status = "USER_THRESHOLD_ONLY"
        threshold_kind = "USER_SELECTED_THRESHOLD"
    elif required_candle_count is not None:
        req_verified = True
        req_count = max(1, int(required_candle_count))
        requirements_status = "VERIFIED"
        threshold_kind = "EXPLICIT_THRESHOLD"
    else:
        req_verified = False
        req_count = None
        requirements_status = "REQUIREMENTS_UNVERIFIED"
        threshold_kind = "NONE"

    freshness_policy_status = "POLICY_ACTIVE" if freshness_max_age_seconds is not None else "NO_FRESHNESS_POLICY"
    now_dt = now_utc or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    cooldown_state = scheduler.get_cooldown_state()
    in_cooldown = bool(cooldown_state.get("cooldown_active", False))
    eff_rest_error = last_rest_error
    if eff_rest_error is None and last_error_category:
        eff_rest_error = {"category": last_error_category}

    stocks: List[Dict[str, Any]] = []
    ready_count = 0
    threshold_met_count = 0
    incomplete_count = 0
    unavailable_count = 0
    stale_count = 0
    blocked_count = 0

    for item in universe or []:
        sym = str(item.get("symbol") or item.get("tradingsymbol") or "").strip()
        tok = str(item.get("token") or item.get("symboltoken") or sym).strip()
        exch = str(item.get("exchange") or "NSE").strip() or "NSE"
        if not sym and not tok:
            continue

        key = CandleCacheKey(provider=provider, exchange=exch, symbol=tok, token=tok, timeframe=timeframe)
        cache_file_exists = cache.exists(key)
        data = cache.load(key)
        raw_candles = data.get("candles") or []
        candles = [c for c in raw_candles if validate_candle(c)]
        invalid_count = max(0, len(raw_candles) - len(candles))
        count = len(candles)
        first_ts = str(candles[0]["timestamp"]) if count > 0 else None
        last_ts = str(candles[-1]["timestamp"]) if count > 0 else None
        key_diag = scheduler.get_key_diagnostic(key)
        last_success_utc = data.get("retrieved_at_utc") or (key_diag or {}).get("last_success_at_utc")
        ca_disc = detect_ca_discontinuity(candles)
        meets_threshold = bool(req_count is not None and count >= req_count)
        is_complete = bool(req_verified and meets_threshold and ca_disc is None)
        cache_status = "CACHED" if count > 0 else "UNAVAILABLE"

        if count == 0:
            freshness = "UNAVAILABLE"
        elif freshness_max_age_seconds is None:
            freshness = "UNKNOWN"
        else:
            ref_dt = _parse_iso_ts(last_ts) or _parse_iso_ts(data.get("retrieved_at_utc"))
            if ref_dt is None:
                freshness = "UNKNOWN"
            else:
                age_sec = max(0.0, (now_dt - ref_dt).total_seconds())
                if age_sec > float(freshness_max_age_seconds):
                    freshness = "STALE"
                    stale_count += 1
                else:
                    freshness = "FRESH"

        if is_complete:
            readiness = "READY"
            reason = (
                f"READY ({strat_key}) — {count} of {req_count} required candles available."
                if strat_key
                else f"READY — {count} of {req_count} required candles available."
            )
            ready_count += 1
        elif count > 0 and user_threshold_mode and meets_threshold:
            readiness = "THRESHOLD_MET"
            reason = (
                f"USER THRESHOLD MET — {count} of {req_count} user-selected candles cached "
                "(does not guarantee universal strategy readiness)."
            )
            threshold_met_count += 1
        elif count > 0 and req_count is None:
            readiness = "CACHED_UNVERIFIED"
            reason = (
                f"CACHED ({count} candles) — no strategy selected; unified scanner requirement is unverified "
                "(21 for 20D breakout, 50 for EMA50, 51 for 50D breakout, 200 for EMA200)."
            )
            incomplete_count += 1
        elif count > 0:
            readiness = "INCOMPLETE"
            reason = f"INCOMPLETE — {count} of {req_count} required candles available."
            incomplete_count += 1
        elif in_cooldown or last_error_category == "REST_FORBIDDEN":
            readiness = "RATE_LIMITED"
            reason = "RATE LIMITED — Historical data requests are temporarily restricted by the provider."
            unavailable_count += 1
            blocked_count += 1
        elif not broker_authenticated:
            readiness = "AUTH_REQUIRED"
            reason = "AUTH REQUIRED — Connect your broker manually before requesting new broker data."
            unavailable_count += 1
            blocked_count += 1
        else:
            readiness = "UNAVAILABLE"
            reason = "UNAVAILABLE — No validated broker candles are cached."
            unavailable_count += 1

        recovery_info = classify_symbol_recovery(
            symbol=sym or tok,
            token=tok,
            exchange=exch,
            timeframe=timeframe,
            cache_file_exists=cache_file_exists,
            available_candle_count=count,
            invalid_candle_count=invalid_count,
            required_candle_count=req_count,
            is_complete=is_complete,
            last_candle_timestamp=last_ts,
            last_successful_retrieval_utc=last_success_utc,
            ca_discontinuity=ca_disc,
            broker_authenticated=broker_authenticated,
            cooldown_active=in_cooldown,
            key_diagnostic=key_diag,
            last_auth_error=last_auth_error,
            last_rest_error=eff_rest_error,
        )

        stocks.append({
            "symbol": sym or tok,
            "exchange": exch,
            "token": tok,
            "timeframe": timeframe,
            "available_candle_count": count,
            "invalid_candle_count": invalid_count,
            "required_candle_count": req_count,
            "first_candle_timestamp": first_ts,
            "last_candle_timestamp": last_ts,
            "last_successful_retrieval_utc": last_success_utc,
            "cache_file_exists": cache_file_exists,
            "data_source": data.get("source") or provider,
            "cache_status": cache_status,
            "freshness": freshness,
            "is_complete": is_complete,
            "universal_scanner_ready": is_complete if strat_key else False,
            "scanner_readiness": readiness,
            "unavailable_reason": reason,
            "failure_classification": recovery_info["failure_classification"],
            "recovery_classification": recovery_info["recovery_classification"],
            "recovery_reason": recovery_info["recovery_reason"],
            "retry_eligible": recovery_info["retry_eligible"],
            "cooldown_active": recovery_info["cooldown_active"],
            "error_attribution_scope": recovery_info["error_attribution_scope"],
        })

    total = len(stocks)
    coverage_pct = round((ready_count / total) * 100.0, 2) if (total > 0 and req_verified) else 0.0
    recovery_summary = summarize_recovery_intelligence(stocks, cooldown_state)
    provider_error_context = {
        "auth_error_category": (last_auth_error or {}).get("category") if isinstance(last_auth_error, dict) else None,
        "auth_error_code": (last_auth_error or {}).get("error_code") if isinstance(last_auth_error, dict) else None,
        "rest_error_category": (eff_rest_error or {}).get("category") if isinstance(eff_rest_error, dict) else None,
        "rest_error_code": (eff_rest_error or {}).get("error_code") if isinstance(eff_rest_error, dict) else None,
    }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data_source": provider,
        "universe_source": "FNO_TOKEN_MAP_NON_INDEX_EQUITIES",
        "universe_count": total,
        "ready_count": ready_count,
        "threshold_met_count": threshold_met_count,
        "incomplete_count": incomplete_count,
        "unavailable_count": unavailable_count,
        "stale_count": stale_count,
        "acquisition_blocked_count": blocked_count,
        "coverage_percentage": coverage_pct,
        "timeframe": timeframe,
        "strategy": strat_key,
        "threshold_kind": threshold_kind,
        "requirements_status": requirements_status,
        "required_candle_count": req_count,
        "strategy_conditions": list(strat_spec["additional_conditions"]) if strat_spec else [],
        "requirements_by_strategy": dict(SCANNER_REQUIREMENTS_BY_STRATEGY),
        "freshness_policy_status": freshness_policy_status,
        "broker_authenticated": bool(broker_authenticated),
        "unavailable_reason": "UNIVERSE_UNAVAILABLE" if total == 0 else None,
        "scheduler_policy": cooldown_state,
        "provider_error_context": provider_error_context,
        "recovery_summary": recovery_summary,
        "stocks": stocks,
    }
