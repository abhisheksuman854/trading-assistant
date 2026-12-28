"""Pure, deterministic, zero-network recovery intelligence for historical candle coverage."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

RECOVERY_CLASSIFICATIONS = (
    "COVERAGE_READY",
    "INSUFFICIENT_HISTORY",
    "RETRY_ELIGIBLE",
    "COOLDOWN_ACTIVE",
    "AUTH_REQUIRED",
    "PROVIDER_RATE_LIMITED",
    "NETWORK_RECOVERY_PENDING",
    "DATA_VALIDATION_BLOCKED",
    "UNKNOWN",
)

FAILURE_CLASSIFICATIONS = (
    "NONE",
    "NO_CACHE_NEVER_ACQUIRED",
    "INSUFFICIENT_CANDLES",
    "PROVIDER_HTTP_403_FORBIDDEN",
    "AUTH_REQUIRED",
    "PROVIDER_RATE_LIMITED",
    "NETWORK_FAILURE",
    "INVALID_OR_REJECTED_HISTORY",
    "CORPORATE_ACTION_DISCONTINUITY",
    "UNKNOWN_FAILURE",
)


def detect_ca_discontinuity(
    candles: List[Dict[str, Any]],
    threshold_ratio: float = 0.35,
) -> Optional[Dict[str, Any]]:
    """Detect >=35% overnight close-to-close jumps in locally cached candles."""
    if not candles or len(candles) < 2:
        return None
    prev_close: Optional[float] = None
    for c in candles:
        try:
            close_val = float(c["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if prev_close is not None and prev_close > 0:
            pct = abs(close_val - prev_close) / prev_close
            if pct >= threshold_ratio:
                return {
                    "timestamp": str(c.get("timestamp") or ""),
                    "pct_change": round(((close_val - prev_close) / prev_close) * 100.0, 2),
                }
        prev_close = close_val
    return None


def _pick_symbol_error_evidence(
    key_diagnostic: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Return ONLY symbol-attributed error evidence from scheduler key diagnostics."""
    if isinstance(key_diagnostic, dict) and (
        key_diagnostic.get("last_error_category")
        or key_diagnostic.get("last_error_code")
        or key_diagnostic.get("last_http_status")
    ):
        return {
            "scope": "SYMBOL",
            "category": str(key_diagnostic.get("last_error_category") or "").upper(),
            "error_code": str(key_diagnostic.get("last_error_code") or "").upper(),
            "http_status": key_diagnostic.get("last_http_status"),
            "message": str(key_diagnostic.get("last_error_message") or ""),
        }
    return None


def _pick_provider_error_context(
    last_auth_error: Optional[Dict[str, Any]],
    last_rest_error: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Return sanitized provider-global error context (never attributed as symbol-specific)."""
    if isinstance(last_auth_error, dict) and (
        last_auth_error.get("category") or last_auth_error.get("error_code") or last_auth_error.get("http_status")
    ):
        return {
            "scope": "PROVIDER_GLOBAL",
            "kind": "AUTH",
            "category": str(last_auth_error.get("category") or "").upper(),
            "error_code": str(last_auth_error.get("error_code") or "").upper(),
            "http_status": last_auth_error.get("http_status"),
        }
    if isinstance(last_rest_error, dict) and (
        last_rest_error.get("category") or last_rest_error.get("error_code") or last_rest_error.get("http_status")
    ):
        return {
            "scope": "PROVIDER_GLOBAL",
            "kind": "REST",
            "category": str(last_rest_error.get("category") or "").upper(),
            "error_code": str(last_rest_error.get("error_code") or "").upper(),
            "http_status": last_rest_error.get("http_status"),
        }
    return None


def _classify_failure(
    *,
    cache_file_exists: bool,
    available_candle_count: int,
    invalid_candle_count: int,
    required_candle_count: Optional[int],
    is_complete: bool,
    ca_discontinuity: Optional[Dict[str, Any]],
    validation_rejected: bool,
    error_ev: Optional[Dict[str, Any]],
) -> str:
    if ca_discontinuity is not None:
        return "CORPORATE_ACTION_DISCONTINUITY"
    if validation_rejected or (cache_file_exists and invalid_candle_count > 0 and available_candle_count == 0):
        return "INVALID_OR_REJECTED_HISTORY"
    if is_complete:
        return "NONE"

    if error_ev:
        cat = error_ev["category"]
        code = error_ev["error_code"]
        status = error_ev["http_status"]
        msg_lower = error_ev["message"].lower()

        if status == 401 or code in ("AG8001", "AG8002", "HTTP_401") or cat in ("AUTH_EXPIRED", "REST_AUTH_EXPIRED"):
            return "AUTH_REQUIRED"
        if code in ("AB1004", "AB1021") or cat in ("RATE_LIMITED", "PROVIDER_SERVICE_ERROR") or "exceeding access rate" in msg_lower:
            return "PROVIDER_RATE_LIMITED"
        if status == 403 or code == "HTTP_403" or cat == "REST_FORBIDDEN":
            return "PROVIDER_HTTP_403_FORBIDDEN"
        if cat in ("NETWORK_ERROR", "NETWORK_OR_UNKNOWN", "PROVIDER_SERVER_ERROR"):
            return "NETWORK_FAILURE"
        if cat or code or status:
            return "UNKNOWN_FAILURE"

    if available_candle_count > 0 and required_candle_count is not None and available_candle_count < required_candle_count:
        return "INSUFFICIENT_CANDLES"
    if not cache_file_exists:
        return "NO_CACHE_NEVER_ACQUIRED"
    return "NONE"


def classify_symbol_recovery(
    *,
    symbol: str,
    token: str,
    exchange: str,
    timeframe: str,
    cache_file_exists: bool,
    available_candle_count: int,
    invalid_candle_count: int,
    required_candle_count: Optional[int],
    is_complete: bool,
    last_candle_timestamp: Optional[str],
    last_successful_retrieval_utc: Optional[str],
    ca_discontinuity: Optional[Dict[str, Any]] = None,
    validation_rejected: bool = False,
    broker_authenticated: bool = False,
    cooldown_active: bool = False,
    key_diagnostic: Optional[Dict[str, Any]] = None,
    last_auth_error: Optional[Dict[str, Any]] = None,
    last_rest_error: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Deterministically classify recovery eligibility using local cache and scheduler state only."""
    symbol_err = _pick_symbol_error_evidence(key_diagnostic)
    provider_ctx = _pick_provider_error_context(last_auth_error, last_rest_error)
    failure_cls = _classify_failure(
        cache_file_exists=cache_file_exists,
        available_candle_count=available_candle_count,
        invalid_candle_count=invalid_candle_count,
        required_candle_count=required_candle_count,
        is_complete=is_complete,
        ca_discontinuity=ca_discontinuity,
        validation_rejected=validation_rejected,
        error_ev=symbol_err,
    )

    partial_cache = (
        available_candle_count > 0
        and required_candle_count is not None
        and available_candle_count < required_candle_count
    )
    provider_auth_err = (
        provider_ctx is not None
        and provider_ctx.get("kind") == "AUTH"
        and (
            provider_ctx.get("http_status") == 401
            or provider_ctx.get("error_code") in ("AG8001", "AG8002", "HTTP_401")
            or provider_ctx.get("category") in ("AUTH_EXPIRED", "REST_AUTH_EXPIRED")
        )
    )
    provider_rest_err = provider_ctx is not None and provider_ctx.get("kind") == "REST"

    if failure_cls in ("INVALID_OR_REJECTED_HISTORY", "CORPORATE_ACTION_DISCONTINUITY"):
        recovery_cls = "DATA_VALIDATION_BLOCKED"
        retry_eligible = False
        if failure_cls == "CORPORATE_ACTION_DISCONTINUITY":
            ts = (ca_discontinuity or {}).get("timestamp") or "unknown date"
            pct = (ca_discontinuity or {}).get("pct_change")
            reason = (
                f"Blocked by unverified corporate-action price discontinuity ({pct}% on {ts}); "
                "blind retry will not resolve unadjusted history."
            )
        else:
            reason = (
                f"Blocked by invalid or rejected local candle history ({invalid_candle_count} invalid bars); "
                "requires validation inspection before re-acquisition."
            )
    elif required_candle_count is None:
        recovery_cls = "UNKNOWN"
        retry_eligible = False
        if available_candle_count > 0:
            reason = (
                f"Strategy requirements unverified — {available_candle_count} cached candles available; "
                "select a strategy to evaluate coverage readiness or recovery eligibility."
            )
        else:
            reason = (
                "Strategy requirements unverified — no local cache is present, and no strategy is selected "
                "to determine required candle coverage."
            )
    elif is_complete:
        recovery_cls = "COVERAGE_READY"
        retry_eligible = False
        reason = f"Local cache satisfies requirement ({available_candle_count}/{required_candle_count} candles)."
    elif cooldown_active:
        recovery_cls = "COOLDOWN_ACTIVE"
        retry_eligible = False
        reason = (
            "Scheduler cooldown is active after provider throttling; retry is blocked until cooldown expires "
            "and cannot be bypassed."
        )
    elif not broker_authenticated or failure_cls == "AUTH_REQUIRED" or provider_auth_err:
        if partial_cache:
            recovery_cls = "INSUFFICIENT_HISTORY"
            retry_eligible = False
            reason = (
                f"Only {available_candle_count} of {required_candle_count} required candles are cached; "
                "manual broker authentication is required before requesting additional history."
            )
        else:
            recovery_cls = "AUTH_REQUIRED"
            retry_eligible = False
            reason = (
                "Broker authentication is required (or session expired); connect Angel One manually "
                "before requesting historical candles."
            )
    elif failure_cls in ("PROVIDER_RATE_LIMITED", "PROVIDER_HTTP_403_FORBIDDEN"):
        recovery_cls = "PROVIDER_RATE_LIMITED"
        retry_eligible = False
        if failure_cls == "PROVIDER_HTTP_403_FORBIDDEN":
            reason = (
                "Confirmed per-symbol HTTP 403 / REST_FORBIDDEN on historical candle request; "
                "acquisition remains blocked until provider access/throttling clears."
            )
        else:
            reason = (
                "Confirmed per-symbol provider rate limit or service throttling (AB1004/AB1021); "
                "retry is held to respect provider limits."
            )
    elif failure_cls == "NETWORK_FAILURE":
        recovery_cls = "NETWORK_RECOVERY_PENDING"
        retry_eligible = True
        reason = (
            "Confirmed per-symbol historical request failed due to a network or transient server error; "
            "eligible for a single paced retry under existing scheduler policy (not automatically scheduled)."
        )
    elif failure_cls == "UNKNOWN_FAILURE":
        recovery_cls = "UNKNOWN"
        retry_eligible = False
        reason = "Unclassified per-symbol scheduler error recorded; recovery eligibility cannot be confirmed."
    elif provider_rest_err:
        recovery_cls = "UNKNOWN"
        retry_eligible = False
        pcat = provider_ctx.get("category") or provider_ctx.get("error_code") or "PROVIDER_REST_ERROR"
        reason = (
            f"No symbol-specific failure recorded; an unattributed provider-global REST error ({pcat}) is active, "
            "so per-symbol recovery eligibility is unverified (UNKNOWN)."
        )
    elif partial_cache:
        recovery_cls = "INSUFFICIENT_HISTORY"
        retry_eligible = True
        reason = (
            f"Only {available_candle_count} of {required_candle_count} required candles are cached; "
            "eligible for paced backfill under existing scheduler policy (not automatically scheduled)."
        )
    elif not cache_file_exists:
        recovery_cls = "RETRY_ELIGIBLE"
        retry_eligible = True
        reason = (
            "No local cache has been acquired yet; broker is authenticated and no cooldown or error is active, "
            "so paced acquisition is permitted by scheduler policy (not automatically scheduled)."
        )
    else:
        recovery_cls = "UNKNOWN"
        retry_eligible = False
        reason = (
            f"Cached ({available_candle_count} candles), but strategy requirement is unverified; "
            "select a verified strategy to evaluate recovery need."
        )

    attribution_scope = "SYMBOL" if symbol_err is not None else ("PROVIDER_GLOBAL" if provider_ctx is not None else "NONE")

    return {
        "symbol": symbol,
        "token": token,
        "exchange": exchange,
        "timeframe": timeframe,
        "cache_file_exists": cache_file_exists,
        "available_candle_count": available_candle_count,
        "invalid_candle_count": invalid_candle_count,
        "last_candle_timestamp": last_candle_timestamp,
        "last_successful_retrieval_utc": last_successful_retrieval_utc,
        "failure_classification": failure_cls,
        "recovery_classification": recovery_cls,
        "recovery_reason": reason,
        "retry_eligible": retry_eligible,
        "cooldown_active": cooldown_active,
        "error_attribution_scope": attribution_scope,
    }


def summarize_recovery_intelligence(
    stocks: List[Dict[str, Any]],
    scheduler_policy: Dict[str, Any],
) -> Dict[str, Any]:
    """Aggregate read-only recovery diagnostics across the evaluated universe."""
    by_recovery: Dict[str, int] = {k: 0 for k in RECOVERY_CLASSIFICATIONS}
    by_failure: Dict[str, int] = {k: 0 for k in FAILURE_CLASSIFICATIONS}
    retry_eligible_count = 0

    for item in stocks:
        rec = str(item.get("recovery_classification") or "UNKNOWN")
        fail = str(item.get("failure_classification") or "UNKNOWN_FAILURE")
        by_recovery[rec] = by_recovery.get(rec, 0) + 1
        by_failure[fail] = by_failure.get(fail, 0) + 1
        if item.get("retry_eligible") is True:
            retry_eligible_count += 1

    return {
        "total_evaluated": len(stocks),
        "retry_eligible_count": retry_eligible_count,
        "by_recovery_classification": by_recovery,
        "by_failure_classification": by_failure,
        "scheduler_safety": {
            "max_concurrency": int(scheduler_policy.get("max_concurrency", 1)),
            "min_interval_sec": float(scheduler_policy.get("min_interval_sec", 1.5)),
            "cooldown_sec": float(scheduler_policy.get("cooldown_sec", 60.0)),
            "cooldown_active": bool(scheduler_policy.get("cooldown_active", False)),
            "cooldown_remaining_sec": float(scheduler_policy.get("cooldown_remaining_sec", 0.0)),
            "cache_first": True,
            "auto_recovery_enabled": False,
        },
    }
