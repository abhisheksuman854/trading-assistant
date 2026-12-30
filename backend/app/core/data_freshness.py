"""Shared, deterministic Data-Freshness, Price-Provenance, and Reconciliation contract.

Ensures every displayed stock price carries explicit source, exchange session date,
observation timestamp (never fabricated), and freshness state, and prevents
mixing or silently substituting historical EOD and live observations.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Dict, Mapping, Optional

FRESHNESS_STATES = (
    "LIVE",
    "HISTORICAL_EOD",
    "STALE",
    "DELAYED",
    "UNAVAILABLE",
    "INSUFFICIENT_HISTORY",
)


def classify_price_freshness(
    *,
    price: Optional[float],
    source: str,
    session_date: Optional[str],
    observation_timestamp: Optional[str] = None,
    declared_freshness: Optional[str] = None,
    require_live: bool = False,
    age_seconds: Optional[float] = None,
    live_ttl_seconds: float = 15.0,
    delay_seconds: Optional[float] = None,
    insufficient_history: bool = False,
    reference_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Build a standardized price_provenance contract without inventing timestamps."""
    clean_price = float(price) if (price is not None and price == price and price > 0) else None
    obs_ts = str(observation_timestamp).strip() if observation_timestamp else None
    sess_dt = str(session_date).strip() if session_date else None
    src = str(source or "UNAVAILABLE").strip() or "UNAVAILABLE"

    if clean_price is None:
        state = "UNAVAILABLE"
        warning = "No trustworthy price observation is available."
    elif insufficient_history:
        state = "INSUFFICIENT_HISTORY"
        warning = "Price exists, but historical bar count is insufficient for indicator calculations."
    elif declared_freshness == "STALE" or (age_seconds is not None and age_seconds > live_ttl_seconds and declared_freshness == "LIVE"):
        state = "STALE"
        warning = f"Observation from {sess_dt or obs_ts or 'unknown time'} is stale and excluded from live timing."
    elif declared_freshness == "DELAYED" or (delay_seconds is not None and delay_seconds > 0):
        state = "DELAYED"
        warning = f"Observation has a known delivery delay ({int(delay_seconds or 0)}s)."
    elif declared_freshness == "LIVE":
        if not obs_ts:
            state = "UNAVAILABLE"
            warning = "LIVE freshness requires a verified observation timestamp."
        elif require_live is False or (age_seconds is None or age_seconds <= live_ttl_seconds):
            state = "LIVE"
            warning = None
        else:
            state = "STALE"
            warning = f"Live observation age ({age_seconds:.1f}s) exceeded {live_ttl_seconds:.0f}s TTL."
    elif declared_freshness == "HISTORICAL_EOD" or sess_dt:
        if require_live:
            state = "STALE"
            warning = (
                f"Historical EOD close from {sess_dt or 'unknown session'} is not a live or current-day price."
            )
        else:
            state = "HISTORICAL_EOD"
            ref = reference_date or datetime.now(timezone.utc).date()
            days_old = None
            if sess_dt:
                try:
                    days_old = (ref - date.fromisoformat(sess_dt)).days
                except ValueError:
                    days_old = None
            if days_old is not None and days_old >= 2:
                warning = (
                    f"Historical EOD close from {sess_dt} ({days_old}d old); "
                    "not a live or current-day market price."
                )
            else:
                warning = f"Completed historical NSE EOD session ({sess_dt or '--'}); not a live price."
    else:
        state = "UNAVAILABLE"
        warning = "Missing session date and observation timestamp."

    return {
        "price": clean_price,
        "source": src,
        "exchange_session_date": sess_dt,
        "observation_timestamp": obs_ts,
        "data_freshness": state,
        "is_live_current": state == "LIVE",
        "is_historical_eod": state == "HISTORICAL_EOD",
        "staleness_warning": warning,
        "order_execution_enabled": False,
    }


def reconcile_price_observations(
    primary: Mapping[str, Any],
    secondary: Optional[Mapping[str, Any]] = None,
    *,
    max_relative_diff: float = 0.05,
) -> Dict[str, Any]:
    """Reconcile two price observations; flag material conflicts instead of silently mixing."""
    if not secondary or secondary.get("price") is None:
        return {
            "reconciled": True,
            "conflict_detected": False,
            "data_freshness": primary.get("data_freshness", "UNAVAILABLE"),
            "conflict_reason": None,
            "primary": dict(primary),
            "secondary": None,
        }

    p1 = _safe_pos(primary.get("price"))
    p2 = _safe_pos(secondary.get("price"))
    if p1 is None or p2 is None:
        return {
            "reconciled": False,
            "conflict_detected": True,
            "data_freshness": "UNAVAILABLE",
            "conflict_reason": "MISSING_PRICE_IN_COMPARISON",
            "primary": dict(primary),
            "secondary": dict(secondary),
        }

    rel_diff = abs(p2 - p1) / p1
    d1 = primary.get("exchange_session_date")
    d2 = secondary.get("exchange_session_date")
    same_session = (d1 == d2) if (d1 and d2) else False

    if rel_diff >= max_relative_diff:
        return {
            "reconciled": False,
            "conflict_detected": True,
            "data_freshness": "UNAVAILABLE",
            "conflict_reason": (
                f"PRICE_DIVERGENCE_{round(rel_diff * 100.0, 2)}PCT: "
                f"{primary.get('source')} ({d1 or '--'}) ₹{p1:.2f} vs "
                f"{secondary.get('source')} ({d2 or '--'}) ₹{p2:.2f}"
            ),
            "relative_diff_pct": round(rel_diff * 100.0, 2),
            "same_session": same_session,
            "primary": dict(primary),
            "secondary": dict(secondary),
        }

    return {
        "reconciled": True,
        "conflict_detected": False,
        "data_freshness": primary.get("data_freshness", "UNAVAILABLE"),
        "conflict_reason": None,
        "relative_diff_pct": round(rel_diff * 100.0, 2),
        "same_session": same_session,
        "primary": dict(primary),
        "secondary": dict(secondary),
    }


def _safe_pos(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        v = float(val)
        return v if (v == v and v > 0) else None
    except (TypeError, ValueError):
        return None
