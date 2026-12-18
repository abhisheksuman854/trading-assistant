"""Read-only, deterministic Universe Breadth & Breakout Quality / Failure-Risk Engine.

Operates strictly causally on normalized daily OHLCV bars (<= session_date).
Does not alter frozen C_Baseline_Uptrend rules, shortlist scoring, or order execution.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


DEFAULT_DISCONTINUITY_PCT = 35.0
DEFAULT_BREAKOUT_LOOKBACK = 20
DEFAULT_ATR_PERIOD = 14
DEFAULT_SMA_SHORT = 20
DEFAULT_SMA_LONG = 50


@dataclass(frozen=True)
class BarValidationResult:
    """Validation summary for a single security's causal bar series."""

    isin: str
    symbol: str
    is_valid: bool
    has_session_bar: bool
    has_missing_bars: bool
    has_discontinuity: bool
    invalid_bar_dates: Tuple[str, ...]
    discontinuity_dates: Tuple[str, ...]
    missing_session_dates: Tuple[str, ...]
    exclusion_reasons: Tuple[str, ...]


def is_valid_ohlcv_bar(bar: Mapping[str, Any]) -> bool:
    """Return True iff OHLCV prices are positive, ordered, and volume is non-negative."""
    try:
        o = float(bar["open"])
        h = float(bar["high"])
        l = float(bar["low"])
        c = float(bar["close"])
        v = float(bar.get("volume", 0))
    except (KeyError, TypeError, ValueError):
        return False
    if o <= 0 or h <= 0 or l <= 0 or c <= 0 or v < 0:
        return False
    if h < l or o > h or o < l or c > h or c < l:
        return False
    return True


def _causal_dates(session_dates: Sequence[str], session_date: str) -> List[str]:
    return sorted({d for d in session_dates if isinstance(d, str) and d <= session_date})


def validate_bar_series(
    isin: str,
    bars_for_isin: Mapping[str, Mapping[str, Any]],
    causal_dates: Sequence[str],
    session_date: str,
    *,
    required_window: int = DEFAULT_BREAKOUT_LOOKBACK + 1,
    discontinuity_threshold_pct: float = DEFAULT_DISCONTINUITY_PCT,
) -> Tuple[BarValidationResult, List[Dict[str, Any]]]:
    """Validate OHLCV integrity, continuity, and CA discontinuities strictly <= session_date."""
    ordered_bars: List[Dict[str, Any]] = []
    invalid_dates: List[str] = []
    missing_dates: List[str] = []
    discontinuity_dates: List[str] = []
    reasons: List[str] = []

    symbol = isin
    for dt in causal_dates:
        raw = bars_for_isin.get(dt)
        if raw is None:
            continue
        if raw.get("symbol"):
            symbol = str(raw["symbol"])
        if not is_valid_ohlcv_bar(raw):
            invalid_dates.append(dt)
            continue
        ordered_bars.append({
            "date": dt,
            "isin": isin,
            "symbol": str(raw.get("symbol") or symbol),
            "open": float(raw["open"]),
            "high": float(raw["high"]),
            "low": float(raw["low"]),
            "close": float(raw["close"]),
            "volume": float(raw.get("volume", 0)),
            "turnover": float(raw.get("turnover", 0.0)),
        })

    has_session_bar = any(b["date"] == session_date for b in ordered_bars)
    if not has_session_bar and session_date in bars_for_isin:
        reasons.append("INVALID_OHLCV_ON_SESSION_DATE")
    elif not has_session_bar:
        reasons.append("MISSING_SESSION_BAR")

    if invalid_dates:
        reasons.append("INVALID_OHLCV_RELATIONSHIP")

    # Check missing calendar dates within the trailing required_window sessions
    tail_calendar = list(causal_dates[-required_window:]) if len(causal_dates) >= required_window else list(causal_dates)
    present_dates = {b["date"] for b in ordered_bars}
    for dt in tail_calendar:
        if dt not in present_dates and dt not in invalid_dates:
            missing_dates.append(dt)
    if missing_dates:
        reasons.append("MISSING_HISTORICAL_BARS")

    # Check overnight close-to-close discontinuity in the trailing window
    recent_bars = [b for b in ordered_bars if b["date"] in set(tail_calendar)]
    for i in range(1, len(recent_bars)):
        prev_c = recent_bars[i - 1]["close"]
        curr_c = recent_bars[i]["close"]
        if prev_c > 0 and abs(curr_c / prev_c - 1.0) * 100.0 >= discontinuity_threshold_pct:
            discontinuity_dates.append(recent_bars[i]["date"])
    if discontinuity_dates:
        reasons.append("SUSPICIOUS_CA_DISCONTINUITY")

    is_valid = has_session_bar and not invalid_dates and not missing_dates and not discontinuity_dates
    res = BarValidationResult(
        isin=isin,
        symbol=symbol,
        is_valid=is_valid,
        has_session_bar=has_session_bar,
        has_missing_bars=bool(missing_dates),
        has_discontinuity=bool(discontinuity_dates),
        invalid_bar_dates=tuple(invalid_dates),
        discontinuity_dates=tuple(discontinuity_dates),
        missing_session_dates=tuple(missing_dates),
        exclusion_reasons=tuple(sorted(set(reasons))),
    )
    return res, ordered_bars


def _causal_atr(bars: Sequence[Mapping[str, Any]], period: int = DEFAULT_ATR_PERIOD) -> Optional[float]:
    """Compute trailing SMA-based ATR(period) strictly from closed bars."""
    if len(bars) < period + 1:
        return None
    trs: List[float] = []
    for i in range(len(bars) - period, len(bars)):
        b = bars[i]
        pc = float(bars[i - 1]["close"])
        trs.append(max(float(b["high"]) - float(b["low"]), abs(float(b["high"]) - pc), abs(float(b["low"]) - pc)))
    return sum(trs) / period


def _trailing_sma(closes: Sequence[float], period: int) -> Optional[float]:
    if len(closes) < period:
        return None
    return sum(closes[-period:]) / period


def compute_universe_breadth(
    session_date: str,
    session_dates: Sequence[str],
    bars_by_isin_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    *,
    historical_membership_verified: bool = False,
    universe_label: str = "FIXED_INPUT_UNIVERSE",
    discontinuity_threshold_pct: float = DEFAULT_DISCONTINUITY_PCT,
) -> Dict[str, Any]:
    """Compute causal market breadth metrics across eligible securities at session_date."""
    c_dates = _causal_dates(session_dates, session_date)
    if session_date not in c_dates:
        return {
            "session_date": session_date,
            "status": "INSUFFICIENT_DATA",
            "eligible_count": 0,
            "excluded_count": len(bars_by_isin_date),
            "exclusion_reasons": {k: ["SESSION_DATE_NOT_IN_CALENDAR"] for k in sorted(bars_by_isin_date)},
            "pct_above_20_sma": None,
            "eligible_20_sma_count": 0,
            "pct_above_50_sma": None,
            "eligible_50_sma_count": 0,
            "advances": 0,
            "declines": 0,
            "unchanged": 0,
            "advance_decline_ratio": None,
            "advance_decline_status": "NO_DATA",
            "new_20d_closing_highs": 0,
            "new_20d_closing_lows": 0,
            "historical_membership_verified": historical_membership_verified,
            "universe_label": universe_label,
        }

    eligible_20 = 0
    above_20 = 0
    eligible_50 = 0
    above_50 = 0
    advances = 0
    declines = 0
    unchanged = 0
    new_highs = 0
    new_lows = 0
    eligible_count = 0
    excluded_reasons: Dict[str, List[str]] = {}

    for isin in sorted(bars_by_isin_date.keys()):
        val_res, bars = validate_bar_series(
            isin,
            bars_by_isin_date[isin],
            c_dates,
            session_date,
            required_window=DEFAULT_BREAKOUT_LOOKBACK + 1,
            discontinuity_threshold_pct=discontinuity_threshold_pct,
        )
        if not val_res.has_session_bar or val_res.invalid_bar_dates or val_res.has_discontinuity:
            excluded_reasons[isin] = list(val_res.exclusion_reasons or ["INVALID_OR_MISSING_SESSION"])
            continue

        closes = [b["close"] for b in bars]
        if len(closes) < 2:
            excluded_reasons[isin] = ["INSUFFICIENT_HISTORY_FOR_BREADTH"]
            continue

        eligible_count += 1
        curr_c = closes[-1]
        prev_c = closes[-2]
        if curr_c > prev_c:
            advances += 1
        elif curr_c < prev_c:
            declines += 1
        else:
            unchanged += 1

        if not val_res.has_missing_bars and len(closes) >= DEFAULT_SMA_SHORT:
            sma20 = _trailing_sma(closes, DEFAULT_SMA_SHORT)
            if sma20 is not None:
                eligible_20 += 1
                if curr_c > sma20:
                    above_20 += 1

        if not val_res.has_missing_bars and len(closes) >= DEFAULT_BREAKOUT_LOOKBACK + 1:
            prior_20_closes = closes[-(DEFAULT_BREAKOUT_LOOKBACK + 1):-1]
            if curr_c > max(prior_20_closes):
                new_highs += 1
            if curr_c < min(prior_20_closes):
                new_lows += 1

        # 50-SMA requires 50 contiguous valid sessions without missing bars
        val50, _ = validate_bar_series(
            isin,
            bars_by_isin_date[isin],
            c_dates,
            session_date,
            required_window=DEFAULT_SMA_LONG,
            discontinuity_threshold_pct=discontinuity_threshold_pct,
        )
        if val50.is_valid and len(closes) >= DEFAULT_SMA_LONG:
            sma50 = _trailing_sma(closes, DEFAULT_SMA_LONG)
            if sma50 is not None:
                eligible_50 += 1
                if curr_c > sma50:
                    above_50 += 1

    pct_20 = round((above_20 / eligible_20) * 100.0, 2) if eligible_20 > 0 else None
    pct_50 = round((above_50 / eligible_50) * 100.0, 2) if eligible_50 > 0 else None

    if declines > 0:
        ad_ratio: Optional[float] = round(advances / declines, 4)
        ad_status = "OK"
    elif advances > 0:
        ad_ratio = None
        ad_status = "ZERO_DECLINES"
    else:
        ad_ratio = None
        ad_status = "NO_MOVERS"

    return {
        "session_date": session_date,
        "status": "OK" if eligible_count > 0 else "INSUFFICIENT_DATA",
        "eligible_count": eligible_count,
        "excluded_count": len(excluded_reasons),
        "exclusion_reasons": excluded_reasons,
        "pct_above_20_sma": pct_20,
        "eligible_20_sma_count": eligible_20,
        "pct_above_50_sma": pct_50,
        "eligible_50_sma_count": eligible_50,
        "advances": advances,
        "declines": declines,
        "unchanged": unchanged,
        "advance_decline_ratio": ad_ratio,
        "advance_decline_status": ad_status,
        "new_20d_closing_highs": new_highs,
        "new_20d_closing_lows": new_lows,
        "historical_membership_verified": historical_membership_verified,
        "universe_label": universe_label,
    }


def evaluate_breakout_candidate(
    isin: str,
    bars_for_isin: Mapping[str, Mapping[str, Any]],
    session_dates: Sequence[str],
    session_date: str,
    *,
    breadth_summary: Optional[Mapping[str, Any]] = None,
    discontinuity_threshold_pct: float = DEFAULT_DISCONTINUITY_PCT,
) -> Dict[str, Any]:
    """Evaluate a single security's 20-session breakout quality and deterministic failure-risk flags."""
    c_dates = _causal_dates(session_dates, session_date)
    val_res, bars = validate_bar_series(
        isin,
        bars_for_isin,
        c_dates,
        session_date,
        required_window=DEFAULT_BREAKOUT_LOOKBACK + 1,
        discontinuity_threshold_pct=discontinuity_threshold_pct,
    )

    flags: List[str] = []
    if val_res.invalid_bar_dates:
        flags.append("INVALID_OHLCV_RELATIONSHIP")
    if val_res.has_discontinuity:
        flags.append("SUSPICIOUS_CA_DISCONTINUITY")
    if val_res.has_missing_bars:
        flags.append("MISSING_HISTORICAL_BARS")

    if val_res.invalid_bar_dates or not val_res.has_session_bar:
        return {
            "isin": isin,
            "symbol": val_res.symbol,
            "session_date": session_date,
            "breakout_state": "INVALID_DATA" if val_res.invalid_bar_dates else "INSUFFICIENT_EVIDENCE",
            "prior_20_high": None,
            "close": None,
            "volume_ratio": None,
            "volume_status": "UNAVAILABLE",
            "close_location_value": None,
            "clv_status": "UNAVAILABLE",
            "atr_14": None,
            "atr_extension": None,
            "breadth_status": "UNAVAILABLE",
            "quality_tier": "INSUFFICIENT_DATA",
            "failure_risk_flags": sorted(set(flags + ["INSUFFICIENT_ROLLING_HISTORY"])),
            "validation": asdict(val_res),
        }

    if val_res.has_discontinuity:
        return {
            "isin": isin,
            "symbol": val_res.symbol,
            "session_date": session_date,
            "breakout_state": "INVALID_DATA",
            "prior_20_high": None,
            "close": bars[-1]["close"],
            "volume_ratio": None,
            "volume_status": "SUSPENDED_DISCONTINUITY",
            "close_location_value": None,
            "clv_status": "SUSPENDED_DISCONTINUITY",
            "atr_14": None,
            "atr_extension": None,
            "breadth_status": "UNAVAILABLE",
            "quality_tier": "INSUFFICIENT_DATA",
            "failure_risk_flags": sorted(set(flags)),
            "validation": asdict(val_res),
        }

    if val_res.has_missing_bars or len(bars) < DEFAULT_BREAKOUT_LOOKBACK + 1:
        flags.append("INSUFFICIENT_ROLLING_HISTORY")
        return {
            "isin": isin,
            "symbol": val_res.symbol,
            "session_date": session_date,
            "breakout_state": "INSUFFICIENT_EVIDENCE",
            "prior_20_high": None,
            "close": bars[-1]["close"],
            "volume_ratio": None,
            "volume_status": "INSUFFICIENT_HISTORY",
            "close_location_value": None,
            "clv_status": "INSUFFICIENT_HISTORY",
            "atr_14": None,
            "atr_extension": None,
            "breadth_status": "UNAVAILABLE",
            "quality_tier": "INSUFFICIENT_DATA",
            "failure_risk_flags": sorted(set(flags)),
            "validation": asdict(val_res),
        }

    curr = bars[-1]
    prior_20 = bars[-(DEFAULT_BREAKOUT_LOOKBACK + 1):-1]
    prior_20_high = max(b["high"] for b in prior_20)
    breakout_confirmed = curr["close"] > prior_20_high
    breakout_state = "CONFIRMED_BREAKOUT" if breakout_confirmed else "NO_BREAKOUT"

    # A. Volume ratio against previous 20 sessions
    avg_prev_vol = sum(b["volume"] for b in prior_20) / len(prior_20)
    if avg_prev_vol > 0:
        volume_ratio: Optional[float] = round(curr["volume"] / avg_prev_vol, 4)
        volume_status = "OK"
    else:
        volume_ratio = None
        volume_status = "UNAVAILABLE_ZERO_AVG_VOLUME"

    # B. Close-location value
    bar_range = curr["high"] - curr["low"]
    if bar_range > 0:
        clv: Optional[float] = round((curr["close"] - curr["low"]) / bar_range, 4)
        clv_status = "OK"
    else:
        clv = None
        clv_status = "ZERO_RANGE_CANDLE"

    # C. Causal ATR(14) extension above prior_20_high
    atr_14 = _causal_atr(bars, DEFAULT_ATR_PERIOD)
    if atr_14 is not None and atr_14 > 0:
        atr_extension: Optional[float] = round((curr["close"] - prior_20_high) / atr_14, 4)
    else:
        atr_extension = None

    # Deterministic failure-risk flags (evaluated independently)
    if volume_ratio is not None and volume_ratio < 1.0:
        flags.append("BELOW_AVERAGE_VOLUME")
    if clv is not None and clv < 0.5:
        flags.append("WEAK_CLOSE_LOCATION")
    if atr_extension is not None and atr_extension > 2.0:
        flags.append("EXCESSIVE_ATR_EXTENSION")

    pct20 = breadth_summary.get("pct_above_20_sma") if isinstance(breadth_summary, Mapping) else None
    if isinstance(pct20, (int, float)):
        breadth_status = "OK"
        if pct20 < 50.0:
            flags.append("WEAK_MARKET_BREADTH")
    else:
        breadth_status = "UNAVAILABLE"
        flags.append("BREADTH_UNAVAILABLE")

    # Deterministic quality classification
    if volume_ratio is None or clv is None or atr_14 is None or atr_extension is None:
        quality_tier = "INSUFFICIENT_DATA"
    elif not breakout_confirmed:
        quality_tier = "LOW_EVIDENCE"
    else:
        adverse_count = sum(
            1
            for f in ("BELOW_AVERAGE_VOLUME", "WEAK_CLOSE_LOCATION", "WEAK_MARKET_BREADTH", "EXCESSIVE_ATR_EXTENSION")
            if f in flags
        )
        if breadth_status == "OK" and adverse_count == 0 and volume_ratio >= 1.2 and clv >= 0.7:
            quality_tier = "HIGH_EVIDENCE"
        elif adverse_count <= 1 and "EXCESSIVE_ATR_EXTENSION" not in flags:
            quality_tier = "MODERATE_EVIDENCE"
        else:
            quality_tier = "LOW_EVIDENCE"

    return {
        "isin": isin,
        "symbol": val_res.symbol,
        "session_date": session_date,
        "breakout_state": breakout_state,
        "prior_20_high": round(prior_20_high, 4),
        "close": round(curr["close"], 4),
        "volume_ratio": volume_ratio,
        "volume_status": volume_status,
        "close_location_value": clv,
        "clv_status": clv_status,
        "atr_14": round(atr_14, 4) if atr_14 is not None else None,
        "atr_extension": atr_extension,
        "breadth_status": breadth_status,
        "quality_tier": quality_tier,
        "failure_risk_flags": sorted(set(flags)),
        "validation": asdict(val_res),
    }


def evaluate_breakout_intelligence(
    session_date: str,
    session_dates: Sequence[str],
    bars_by_isin_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    *,
    candidate_isins: Optional[Sequence[str]] = None,
    historical_membership_verified: bool = False,
    universe_label: str = "FIXED_INPUT_UNIVERSE",
    source_manifest: Optional[Mapping[str, Any]] = None,
    discontinuity_threshold_pct: float = DEFAULT_DISCONTINUITY_PCT,
) -> Dict[str, Any]:
    """Run read-only universe breadth and breakout quality evaluation for session_date."""
    breadth = compute_universe_breadth(
        session_date,
        session_dates,
        bars_by_isin_date,
        historical_membership_verified=historical_membership_verified,
        universe_label=universe_label,
        discontinuity_threshold_pct=discontinuity_threshold_pct,
    )

    targets = list(candidate_isins) if candidate_isins is not None else sorted(bars_by_isin_date.keys())
    candidate_results: Dict[str, Dict[str, Any]] = {}
    all_flags: set[str] = set()
    tiers_seen: List[str] = []

    for isin in targets:
        res = evaluate_breakout_candidate(
            isin,
            bars_by_isin_date.get(isin, {}),
            session_dates,
            session_date,
            breadth_summary=breadth,
            discontinuity_threshold_pct=discontinuity_threshold_pct,
        )
        candidate_results[isin] = res
        all_flags.update(res["failure_risk_flags"])
        tiers_seen.append(res["quality_tier"])

    # Overall summary tier across evaluated candidates
    tier_rank = {"HIGH_EVIDENCE": 3, "MODERATE_EVIDENCE": 2, "LOW_EVIDENCE": 1, "INSUFFICIENT_DATA": 0}
    confirmed_tiers = [
        r["quality_tier"] for r in candidate_results.values() if r["breakout_state"] == "CONFIRMED_BREAKOUT"
    ]
    if confirmed_tiers:
        overall_tier = max(confirmed_tiers, key=lambda t: tier_rank[t])
    elif breadth["status"] == "OK" and any(t != "INSUFFICIENT_DATA" for t in tiers_seen):
        overall_tier = "LOW_EVIDENCE"
    else:
        overall_tier = "INSUFFICIENT_DATA"

    limitations = [
        "Read-only observational analytics; does not predict future returns or alter frozen C_Baseline_Uptrend.",
        "Missing-bar checks validate against caller-supplied session_dates; this module does not independently verify exchange holidays or trading-session calendars.",
    ]
    if not historical_membership_verified:
        limitations.append(
            "Historical universe membership is unverified (fixed-input universe; subject to survivorship bias)."
        )

    return {
        "session_date": session_date,
        "universe_definition": {
            "universe_label": universe_label,
            "historical_membership_verified": historical_membership_verified,
            "input_security_count": len(bars_by_isin_date),
            "eligible_count": breadth["eligible_count"],
            "excluded_count": breadth["excluded_count"],
        },
        "universe_breadth": breadth,
        "candidate_results": candidate_results,
        "quality_tier": overall_tier,
        "failure_risk_flags": sorted(all_flags),
        "data_quality": {
            "breadth_status": breadth["status"],
            "excluded_count": breadth["excluded_count"],
            "invalid_or_insufficient_candidates": sum(
                1 for r in candidate_results.values() if r["quality_tier"] == "INSUFFICIENT_DATA"
            ),
        },
        "provenance": dict(source_manifest) if source_manifest is not None else {"source_manifest": "UNAVAILABLE"},
        "limitations": limitations,
    }
