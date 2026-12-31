"""Deterministic, evidence-backed Trade Recommendation Engine (NIFTY Intraday & Swing)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.app.core.market_scanner import classify_nifty_pivot_regime
from backend.app.core.technicals import (
    calculate_atr,
    calculate_ema,
    calculate_pivots,
    calculate_rsi,
)
from backend.app.data.session_clock import IST_ZONE

DECISIONS = ("BUY", "SELL", "WATCH", "NO_TRADE")
HORIZONS = ("INTRADAY", "SWING")


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
        return out if out == out else None
    except (TypeError, ValueError):
        return None


def _parse_iso_ist(raw: Any) -> Optional[datetime]:
    ts_raw = str(raw or "").strip()
    if len(ts_raw) < 16:
        return None
    try:
        dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST_ZONE)
    return dt.astimezone(IST_ZONE)


def _validate_and_resample_1m_bars(
    bars_1m: Sequence[Mapping[str, Any]],
    *,
    bucket_minutes: int,
    target_session_date: Optional[str],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Validate 1m bars, isolate target session, and resample into complete aligned buckets."""
    invalid_ts = 0
    duplicate_ts = 0
    out_of_order_ts = 0
    developing_excluded = 0
    prior_session_excluded = 0

    valid_closed: List[Tuple[datetime, Mapping[str, Any]]] = []
    seen_ts: set[str] = set()
    prev_dt: Optional[datetime] = None

    for bar in bars_1m:
        if bar.get("is_closed") is False:
            developing_excluded += 1
            continue
        if bar.get("is_closed", True) is not True:
            developing_excluded += 1
            continue
        dt = _parse_iso_ist(bar.get("timestamp"))
        if dt is None:
            invalid_ts += 1
            continue
        iso_key = dt.isoformat()
        if iso_key in seen_ts:
            duplicate_ts += 1
            continue
        if prev_dt is not None and dt <= prev_dt:
            out_of_order_ts += 1
            continue
        seen_ts.add(iso_key)
        prev_dt = dt
        valid_closed.append((dt, bar))

    resolved_session = target_session_date
    if resolved_session is None and valid_closed:
        resolved_session = valid_closed[-1][0].date().isoformat()

    session_bars: List[Tuple[datetime, Mapping[str, Any]]] = []
    for dt, bar in valid_closed:
        if resolved_session is not None and dt.date().isoformat() != resolved_session:
            prior_session_excluded += 1
            continue
        session_bars.append((dt, bar))

    if bucket_minutes <= 1:
        return [dict(b) for _, b in session_bars], {
            "session_date": resolved_session,
            "invalid_timestamps_rejected": invalid_ts,
            "duplicate_timestamps_rejected": duplicate_ts,
            "out_of_order_rejected": out_of_order_ts,
            "developing_bars_excluded": developing_excluded,
            "prior_session_bars_excluded": prior_session_excluded,
            "incomplete_buckets_excluded": 0,
        }

    buckets: Dict[datetime, Dict[int, Mapping[str, Any]]] = {}
    order: List[datetime] = []
    for dt, bar in session_bars:
        floored_min = (dt.minute // bucket_minutes) * bucket_minutes
        b_dt = dt.replace(minute=floored_min, second=0, microsecond=0)
        offset_min = dt.minute - floored_min
        if b_dt not in buckets:
            buckets[b_dt] = {}
            order.append(b_dt)
        buckets[b_dt][offset_min] = bar

    out: List[Dict[str, Any]] = []
    incomplete_buckets = 0
    expected_offsets = set(range(bucket_minutes))
    for b_dt in order:
        grp_map = buckets[b_dt]
        if set(grp_map.keys()) != expected_offsets:
            incomplete_buckets += 1
            continue
        grp = [grp_map[m] for m in range(bucket_minutes)]
        opens = [_safe_float(g.get("open")) for g in grp]
        highs = [_safe_float(g.get("high")) for g in grp]
        lows = [_safe_float(g.get("low")) for g in grp]
        closes = [_safe_float(g.get("close")) for g in grp]
        if any(x is None for x in (opens[0], closes[-1])) or any(x is None for x in highs) or any(x is None for x in lows):
            incomplete_buckets += 1
            continue
        vols = [_safe_float(g.get("volume")) for g in grp]
        vol_sum = sum(v for v in vols if v is not None) if all(v is not None for v in vols) else None
        out.append({
            "timestamp": b_dt.isoformat(),
            "_bucket_dt": b_dt,
            "open": float(opens[0]),
            "high": max(float(h) for h in highs if h is not None),
            "low": min(float(l) for l in lows if l is not None),
            "close": float(closes[-1]),
            "volume": vol_sum,
            "is_closed": True,
        })

    return out, {
        "session_date": resolved_session,
        "invalid_timestamps_rejected": invalid_ts,
        "duplicate_timestamps_rejected": duplicate_ts,
        "out_of_order_rejected": out_of_order_ts,
        "developing_bars_excluded": developing_excluded,
        "prior_session_bars_excluded": prior_session_excluded,
        "incomplete_buckets_excluded": incomplete_buckets,
    }


def _resample_closed_bars(bars_1m: Sequence[Mapping[str, Any]], bucket_minutes: int) -> List[Dict[str, Any]]:
    """Aggregate closed 1m bars into closed N-minute bars without lookahead or repainting."""
    bars, _ = _validate_and_resample_1m_bars(
        bars_1m,
        bucket_minutes=bucket_minutes,
        target_session_date=None,
    )
    for b in bars:
        b.pop("_bucket_dt", None)
    return bars


def _evaluate_volume_evidence(bars: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    vols = [_safe_float(b.get("volume")) for b in bars]
    valid_vols = [v for v in vols if v is not None and v >= 0]
    if len(valid_vols) < 5 or all(v == 0 for v in valid_vols):
        return {
            "status": "UNAVAILABLE",
            "latest_volume": None,
            "avg_volume_20": None,
            "ratio": None,
            "detail": "Exchange volume is unavailable for NIFTY index feed (spot index ticks carry no traded volume).",
        }
    latest = valid_vols[-1]
    window = valid_vols[-21:-1] if len(valid_vols) > 20 else valid_vols[:-1]
    avg = sum(window) / len(window) if window else None
    ratio = round(latest / avg, 2) if (avg and avg > 0) else None
    if ratio is not None and ratio >= 1.15:
        status = "CONFIRMED"
        detail = f"Volume expansion {ratio}x vs recent average ({int(latest):,} vs {int(avg):,})."
    elif ratio is not None and ratio < 0.75:
        status = "WEAK"
        detail = f"Below-average volume ({ratio}x vs recent average)."
    else:
        status = "NEUTRAL"
        detail = f"Normal participation ({ratio}x vs recent average)." if ratio is not None else "Volume neutral."
    return {
        "status": status,
        "latest_volume": latest,
        "avg_volume_20": round(avg, 2) if avg is not None else None,
        "ratio": ratio,
        "detail": detail,
    }


def _compute_structural_levels(bars: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    if len(bars) < 5:
        return {"support": None, "resistance": None, "pivot": None, "method": "UNAVAILABLE"}
    recent = bars[-20:] if len(bars) >= 20 else bars
    highs = [float(b["high"]) for b in recent if _safe_float(b.get("high")) is not None]
    lows = [float(b["low"]) for b in recent if _safe_float(b.get("low")) is not None]
    closes = [float(b["close"]) for b in recent if _safe_float(b.get("close")) is not None]
    if not highs or not lows or not closes or len(recent) < 2:
        return {"support": None, "resistance": None, "pivot": None, "method": "UNAVAILABLE"}
    prev = recent[-2]
    piv = calculate_pivots(float(prev["high"]), float(prev["low"]), float(prev["close"]))
    return {
        "support": round(min(lows), 2),
        "resistance": round(max(highs), 2),
        "pivot": round(float(piv["pivot"]), 2),
        "method": f"ROLLING_{len(recent)}_BAR_RANGE_AND_FLOOR_PIVOT",
    }


def _trend_bias(closes: Sequence[float]) -> str:
    if len(closes) < 20:
        return "UNAVAILABLE"
    ema20 = calculate_ema(list(closes), 20, round_output=False)
    last_ema20 = ema20[-1]
    if last_ema20 is None:
        return "UNAVAILABLE"
    last_c = closes[-1]
    diff_pct = ((last_c - last_ema20) / last_ema20) * 100.0 if last_ema20 else 0.0
    if diff_pct >= 0.15:
        return "BULLISH"
    if diff_pct <= -0.15:
        return "BEARISH"
    return "NEUTRAL"


def _build_ranking(
    *,
    technical_quality: float,
    regime_alignment: float,
    volume_quality: float,
    liquidity_suitability: float,
    risk_data_quality: float,
    fundamental_context: Optional[float] = None,
) -> Dict[str, Any]:
    """Build distinct ranking dimensions without inventing calibrated probabilities."""
    composite = round(
        0.30 * technical_quality
        + 0.25 * regime_alignment
        + 0.15 * volume_quality
        + 0.15 * liquidity_suitability
        + 0.15 * risk_data_quality,
        2,
    )
    return {
        "technical_quality": round(technical_quality, 2),
        "regime_alignment": round(regime_alignment, 2),
        "volume_participation_quality": round(volume_quality, 2),
        "fundamental_context": round(fundamental_context, 2) if fundamental_context is not None else None,
        "fundamental_status": "NOT_APPLICABLE_INDEX" if fundamental_context is None else "AVAILABLE",
        "liquidity_execution_suitability": round(liquidity_suitability, 2),
        "risk_data_quality": round(risk_data_quality, 2),
        "composite_rank_score": composite,
        "calibrated_probability": None,
        "probability_status": "UNVALIDATED_NO_CALIBRATED_PROBABILITY",
    }


def evaluate_nifty_swing_recommendation(
    daily_bars: Sequence[Mapping[str, Any]],
    *,
    data_freshness: str = "HISTORICAL_EOD",
    source_provenance: str = "PUBLIC_NSE_EOD_CANDIDATE_34",
) -> Dict[str, Any]:
    """Evaluate NIFTY 50 swing recommendation from verified closed daily EOD bars."""
    closed = [b for b in (daily_bars or []) if b.get("is_closed", True) is True]
    closes = [float(b["close"]) for b in closed if _safe_float(b.get("close")) is not None]
    highs = [float(b["high"]) for b in closed if _safe_float(b.get("high")) is not None]
    lows = [float(b["low"]) for b in closed if _safe_float(b.get("low")) is not None]

    missing_evidence: List[str] = []
    limitations: List[str] = [
        "NIFTY 50 is a spot benchmark index; trade execution would occur via NIFTY futures, options, or NIFTYBEES ETF (not spot).",
    ]
    if len(closed) < 50:
        limitations.append(f"Only {len(closed)} daily sessions available; EMA50 (50) and EMA200 (200) are INSUFFICIENT_HISTORY.")

    if data_freshness in ("UNAVAILABLE", "STALE") or len(closed) < 21 or len(closes) < 21:
        if len(closed) < 21:
            missing_evidence.append(f"INSUFFICIENT_DAILY_HISTORY ({len(closed)}/21 required closed bars)")
        if data_freshness in ("UNAVAILABLE", "STALE"):
            missing_evidence.append(f"DATA_FRESHNESS_{data_freshness}")
        return {
            "instrument": "NIFTY 50",
            "exchange": "NSE",
            "horizon": "SWING",
            "strategy_version": "nifty_swing_v1",
            "decision": "NO_TRADE",
            "signal_direction": "UNAVAILABLE",
            "market_regime": "UNAVAILABLE",
            "technical_reasons": [],
            "multi_timeframe": {
                "higher_tf_bias": "UNAVAILABLE",
                "lower_tf_bias": "UNAVAILABLE",
                "agreement": "UNAVAILABLE",
                "explanation": "Insufficient or stale daily history to evaluate swing trend.",
            },
            "volume_participation": _evaluate_volume_evidence(closed),
            "structural_levels": {"support": None, "resistance": None, "pivot": None, "method": "UNAVAILABLE"},
            "entry_condition": "NO_TRADE — Wait for >= 21 valid closed daily sessions.",
            "invalidation_condition": "UNAVAILABLE",
            "stop_loss_reference": None,
            "target_reference": None,
            "risk_reward_ratio": None,
            "liquidity_and_costs": {
                "liquidity_status": "HIGH_BENCHMARK_PROXY",
                "execution_cost_note": "Futures/ETF/Options brokerage, STT, and bid-ask spread apply.",
            },
            "data_freshness": "INSUFFICIENT_HISTORY" if len(closed) < 21 else data_freshness,
            "source_provenance": source_provenance,
            "closed_candles_used": len(closed),
            "provisional_candle_present": len(daily_bars or []) > len(closed),
            "latest_timestamp": str(closed[-1].get("date") or closed[-1].get("timestamp")) if closed else None,
            "missing_evidence": missing_evidence,
            "known_limitations": limitations,
            "qualification_explanation": f"NO_TRADE: Only {len(closed)} of 21 required daily candles are available (or data is {data_freshness}).",
            "ranking": _build_ranking(
                technical_quality=0.0, regime_alignment=0.0, volume_quality=0.0,
                liquidity_suitability=80.0, risk_data_quality=10.0,
            ),
            "order_execution_enabled": False,
        }

    # Causal regime using existing market_scanner classifier
    ordered_dates = [str(b.get("date") or b.get("timestamp") or i) for i, b in enumerate(closed)]
    by_date = {ordered_dates[i]: closed[i] for i in range(len(closed))}
    regime_info = classify_nifty_pivot_regime(ordered_dates, by_date, ordered_dates[-1])
    regime = str(regime_info.get("regime") or "UNAVAILABLE")

    ema20_series = calculate_ema(closes, 20, round_output=False)
    ema20 = float(ema20_series[-1])
    rsi_series = calculate_rsi(closes, 14)
    rsi14 = float(rsi_series[-1]) if rsi_series[-1] is not None else None
    atr14 = calculate_atr(highs, lows, closes, period=14)
    levels = _compute_structural_levels(closed)
    vol_ev = _evaluate_volume_evidence(closed)
    if vol_ev["status"] == "UNAVAILABLE":
        missing_evidence.append("INDEX_VOLUME_UNAVAILABLE")

    last_close = closes[-1]
    weekly_bias = _trend_bias(closes)
    # 5-session swing momentum vs 20-session trend
    ema9_series = calculate_ema(closes, 9, round_output=False)
    ema9 = float(ema9_series[-1])
    short_bias = "BULLISH" if last_close > ema9 else ("BEARISH" if last_close < ema9 else "NEUTRAL")
    mtf_agree = "AGREE" if weekly_bias == short_bias and weekly_bias in ("BULLISH", "BEARISH") else "DISAGREE"

    tech_reasons = [
        f"Close {last_close:.2f} vs 20D EMA {ema20:.2f} ({'above' if last_close >= ema20 else 'below'}).",
        f"RSI(14) = {rsi14:.1f} ({'bullish momentum' if rsi14 and rsi14 >= 55 else ('bearish momentum' if rsi14 and rsi14 <= 45 else 'neutral zone')})." if rsi14 is not None else "RSI(14) unavailable.",
        f"ATR(14) = {atr14:.2f} ({(atr14 / last_close * 100.0):.2f}% daily volatility)." if atr14 > 0 else "ATR(14) unavailable.",
        f"Causal Pivot Regime = {regime} ({regime_info.get('confirmed_swing_highs', 0)} highs / {regime_info.get('confirmed_swing_lows', 0)} lows).",
    ]

    # Selectivity gate
    decision = "NO_TRADE"
    direction = "NEUTRAL"
    stop_loss: Optional[float] = None
    target: Optional[float] = None
    rr_ratio: Optional[float] = None
    entry_cond = "Wait for alignment between causal pivot regime, 20D EMA, and RSI(14)."
    inval_cond = "N/A (no active setup)."
    explanation = ""

    bullish_aligned = (
        regime == "UPTREND"
        and weekly_bias == "BULLISH"
        and short_bias == "BULLISH"
        and rsi14 is not None
        and 52.0 <= rsi14 <= 72.0
    )
    bearish_aligned = (
        regime == "DOWNTREND"
        and weekly_bias == "BEARISH"
        and short_bias == "BEARISH"
        and rsi14 is not None
        and 28.0 <= rsi14 <= 48.0
    )

    if bullish_aligned and atr14 > 0:
        decision = "BUY"
        direction = "BULLISH"
        stop_loss = round(max(float(levels["support"] or (last_close - 1.5 * atr14)), last_close - 1.5 * atr14), 2)
        risk = max(1.0, last_close - stop_loss)
        target = round(last_close + 2.0 * risk, 2)
        rr_ratio = round((target - last_close) / risk, 2)
        entry_cond = f"Confirmed daily close above {ema20:.2f} with UPTREND regime intact."
        inval_cond = f"Daily close below {stop_loss:.2f} (1.5x ATR / structural support)."
        explanation = f"BUY (Swing): NIFTY 50 is in UPTREND with 9D/20D EMA alignment and RSI(14)={rsi14:.1f}."
    elif bearish_aligned and atr14 > 0:
        decision = "SELL"
        direction = "BEARISH"
        stop_loss = round(min(float(levels["resistance"] or (last_close + 1.5 * atr14)), last_close + 1.5 * atr14), 2)
        risk = max(1.0, stop_loss - last_close)
        target = round(last_close - 2.0 * risk, 2)
        rr_ratio = round((last_close - target) / risk, 2)
        entry_cond = f"Confirmed daily close below {ema20:.2f} with DOWNTREND regime intact."
        inval_cond = f"Daily close above {stop_loss:.2f} (1.5x ATR / structural resistance)."
        explanation = f"SELL (Swing): NIFTY 50 is in DOWNTREND with 9D/20D EMA alignment and RSI(14)={rsi14:.1f}."
    elif regime in ("UPTREND", "DOWNTREND") and (weekly_bias != short_bias or (rsi14 is not None and 45.0 <= rsi14 <= 55.0)):
        decision = "WATCH"
        direction = "BULLISH" if regime == "UPTREND" else "BEARISH"
        entry_cond = (
            f"Wait for daily close {'above' if regime == 'UPTREND' else 'below'} 20D EMA ({ema20:.2f}) "
            f"and RSI(14) confirmation ({'>= 52' if regime == 'UPTREND' else '<= 48'})."
        )
        inval_cond = f"Regime flip away from {regime}."
        explanation = (
            f"WATCH (Swing): Causal regime is {regime}, but short-term EMA/momentum is mixed "
            f"(Close {last_close:.2f} vs 20D EMA {ema20:.2f}, RSI14={rsi14:.1f}). Confirmation required."
        )
    else:
        decision = "NO_TRADE"
        direction = "NEUTRAL"
        explanation = (
            f"NO_TRADE (Swing): Regime ({regime}) and multi-timeframe trend ({weekly_bias} vs {short_bias}) "
            "do not provide an aligned swing edge."
        )

    tech_score = 80.0 if decision in ("BUY", "SELL") else (55.0 if decision == "WATCH" else 25.0)
    reg_score = 85.0 if decision in ("BUY", "SELL") else (60.0 if decision == "WATCH" else 25.0)
    vol_score = 75.0 if vol_ev["status"] == "CONFIRMED" else (50.0 if vol_ev["status"] == "NEUTRAL" else 35.0)
    data_q = 75.0 if data_freshness == "HISTORICAL_EOD" else 90.0

    return {
        "instrument": "NIFTY 50",
        "exchange": "NSE",
        "horizon": "SWING",
        "strategy_version": "nifty_swing_v1",
        "decision": decision,
        "signal_direction": direction,
        "market_regime": regime,
        "technical_reasons": tech_reasons,
        "multi_timeframe": {
            "higher_tf_bias": weekly_bias,
            "lower_tf_bias": short_bias,
            "agreement": mtf_agree,
            "explanation": f"20D trend is {weekly_bias}; 9D swing bias is {short_bias} ({mtf_agree}).",
        },
        "volume_participation": vol_ev,
        "structural_levels": levels,
        "entry_condition": entry_cond,
        "invalidation_condition": inval_cond,
        "stop_loss_reference": stop_loss,
        "target_reference": target,
        "risk_reward_ratio": rr_ratio,
        "liquidity_and_costs": {
            "liquidity_status": "HIGH_BENCHMARK_PROXY",
            "execution_cost_note": "NIFTY futures/ETF/options carry brokerage, STT, exchange fees, and spread.",
        },
        "data_freshness": data_freshness,
        "source_provenance": source_provenance,
        "closed_candles_used": len(closed),
        "provisional_candle_present": len(daily_bars or []) > len(closed),
        "latest_timestamp": ordered_dates[-1],
        "missing_evidence": missing_evidence,
        "known_limitations": limitations,
        "qualification_explanation": explanation,
        "ranking": _build_ranking(
            technical_quality=tech_score,
            regime_alignment=reg_score,
            volume_quality=vol_score,
            liquidity_suitability=90.0,
            risk_data_quality=data_q,
        ),
        "order_execution_enabled": False,
    }


def evaluate_nifty_intraday_recommendation(
    intraday_1m_bars: Sequence[Mapping[str, Any]],
    *,
    higher_tf_regime: str = "UNAVAILABLE",
    data_freshness: str = "UNAVAILABLE",
    in_trading_hours: bool = False,
    source_provenance: str = "WEBSOCKET_V2",
    current_session_date: Optional[str] = None,
    now_ist: Optional[datetime] = None,
    max_bar_staleness_seconds: float = 360.0,
) -> Dict[str, Any]:
    """Evaluate NIFTY 50 intraday recommendation from completed, continuous current-session 1m->5m/15m bars."""
    raw_bars = intraday_1m_bars or []
    provisional_present = any(b.get("is_closed") is False for b in raw_bars)
    ref_now = now_ist.astimezone(IST_ZONE) if now_ist is not None else None
    target_session = current_session_date or (ref_now.date().isoformat() if ref_now is not None else None)

    bars_5m, diag_5m = _validate_and_resample_1m_bars(
        raw_bars, bucket_minutes=5, target_session_date=target_session
    )
    bars_15m, _ = _validate_and_resample_1m_bars(
        raw_bars, bucket_minutes=15, target_session_date=target_session
    )
    vol_ev = _evaluate_volume_evidence(bars_5m)

    # Validate 20-bar 5m lookback continuity
    lookback_5m = bars_5m[-20:] if len(bars_5m) >= 20 else bars_5m
    missing_5m_buckets = 0
    for idx in range(1, len(lookback_5m)):
        prev_dt = lookback_5m[idx - 1].get("_bucket_dt")
        cur_dt = lookback_5m[idx].get("_bucket_dt")
        if isinstance(prev_dt, datetime) and isinstance(cur_dt, datetime):
            gap_sec = (cur_dt - prev_dt).total_seconds()
            if gap_sec > 300.0:
                missing_5m_buckets += max(1, int(gap_sec // 300.0) - 1)

    # Validate latest completed 5m bar staleness against current IST time
    stale_latest_bar = False
    latest_5m_age_seconds: Optional[float] = None
    if ref_now is not None and bars_5m:
        last_dt = bars_5m[-1].get("_bucket_dt")
        if isinstance(last_dt, datetime):
            bar_close_dt = last_dt + timedelta(minutes=5)
            latest_5m_age_seconds = max(0.0, (ref_now - bar_close_dt).total_seconds())
            if data_freshness == "LIVE" and latest_5m_age_seconds > max_bar_staleness_seconds:
                stale_latest_bar = True

    for b in bars_5m:
        b.pop("_bucket_dt", None)
    for b in bars_15m:
        b.pop("_bucket_dt", None)

    candle_integrity = {
        **diag_5m,
        "usable_5m_bars": len(bars_5m),
        "usable_15m_bars": len(bars_15m),
        "missing_5m_buckets_in_lookback": missing_5m_buckets,
        "stale_latest_bar": stale_latest_bar,
        "latest_5m_age_seconds": round(latest_5m_age_seconds, 1) if latest_5m_age_seconds is not None else None,
        "provisional_candle_present": provisional_present,
    }

    missing_evidence: List[str] = []
    if vol_ev["status"] == "UNAVAILABLE":
        missing_evidence.append("INDEX_INTRADAY_VOLUME_UNAVAILABLE")
    if diag_5m["prior_session_bars_excluded"] > 0 and len(bars_5m) < 20:
        missing_evidence.append("PRIOR_SESSION_CONTAMINATION_INSUFFICIENT_CURRENT_BARS")
    if len(bars_5m) < 20:
        missing_evidence.append(f"INSUFFICIENT_5M_BARS ({len(bars_5m)}/20)")
    if len(bars_15m) < 6:
        missing_evidence.append(f"INSUFFICIENT_15M_BARS ({len(bars_15m)}/6)")
    if missing_5m_buckets > 0:
        missing_evidence.append(f"CONTINUITY_GAP_IN_5M_LOOKBACK ({missing_5m_buckets}_MISSING_BUCKETS)")
    if stale_latest_bar:
        missing_evidence.append(f"STALE_LATEST_5M_BAR ({int(latest_5m_age_seconds or 0)}s_OLD)")
    if diag_5m["duplicate_timestamps_rejected"] > 0:
        missing_evidence.append(f"DUPLICATE_1M_TIMESTAMPS_REJECTED ({diag_5m['duplicate_timestamps_rejected']})")
    if diag_5m["out_of_order_rejected"] > 0:
        missing_evidence.append(f"OUT_OF_ORDER_1M_TIMESTAMPS_REJECTED ({diag_5m['out_of_order_rejected']})")
    if diag_5m["invalid_timestamps_rejected"] > 0:
        missing_evidence.append(f"INVALID_1M_TIMESTAMPS_REJECTED ({diag_5m['invalid_timestamps_rejected']})")

    limitations = [
        "Intraday recommendations require LIVE market ticks during NSE regular hours (09:15–15:30 IST); stale or EOD data is never promoted to BUY/SELL.",
        "Spot NIFTY 50 index feed does not include traded volume.",
    ]

    # Strict live & candle-integrity gate: never issue intraday BUY/SELL on stale, gapped, or prior-session bars
    guard_failed = (
        not in_trading_hours
        or data_freshness != "LIVE"
        or len(bars_5m) < 20
        or missing_5m_buckets > 0
        or stale_latest_bar
    )
    if guard_failed:
        if not in_trading_hours:
            missing_evidence.append("OUTSIDE_NSE_REGULAR_HOURS")
        if data_freshness != "LIVE":
            missing_evidence.append(f"NOT_LIVE_DATA ({data_freshness})")
        levels = _compute_structural_levels(bars_5m)
        reason_detail = (
            "5m lookback continuity gap detected"
            if missing_5m_buckets > 0
            else "Latest completed 5m bar is stale"
            if stale_latest_bar
            else "Market is outside regular hours"
            if not in_trading_hours
            else "Market is not LIVE"
            if data_freshness != "LIVE"
            else "Insufficient current-session completed 5m bars"
        )
        return {
            "instrument": "NIFTY 50",
            "exchange": "NSE",
            "horizon": "INTRADAY",
            "strategy_version": "nifty_intraday_v1",
            "decision": "NO_TRADE",
            "signal_direction": "UNAVAILABLE",
            "market_regime": higher_tf_regime,
            "technical_reasons": [
                f"Closed 5m bars available in session ({diag_5m['session_date'] or '--'}): {len(bars_5m)}; closed 15m bars: {len(bars_15m)}.",
                "Incomplete/developing 1m candle excluded from signal calculation." if provisional_present else "No provisional candle present.",
            ],
            "multi_timeframe": {
                "higher_tf_bias": higher_tf_regime,
                "lower_tf_bias": "UNAVAILABLE",
                "agreement": "UNAVAILABLE",
                "explanation": "Intraday live/continuity gate inactive; multi-timeframe intraday entry is disabled.",
            },
            "volume_participation": vol_ev,
            "structural_levels": levels,
            "entry_condition": "NO_TRADE — Requires active NSE regular session with continuous LIVE current-session candles.",
            "invalidation_condition": "UNAVAILABLE",
            "stop_loss_reference": None,
            "target_reference": None,
            "risk_reward_ratio": None,
            "liquidity_and_costs": {
                "liquidity_status": "HIGH_BENCHMARK_PROXY",
                "execution_cost_note": "Intraday slippage and STT/brokerage apply on NIFTY futures/options.",
            },
            "data_freshness": "STALE" if stale_latest_bar else data_freshness,
            "source_provenance": source_provenance,
            "closed_candles_used": len(bars_5m),
            "provisional_candle_present": provisional_present,
            "latest_timestamp": str(bars_5m[-1]["timestamp"]) if bars_5m else None,
            "candle_integrity": candle_integrity,
            "missing_evidence": missing_evidence,
            "known_limitations": limitations,
            "qualification_explanation": (
                f"NO_TRADE (Intraday): {reason_detail} "
                f"(freshness={data_freshness}, closed_5m={len(bars_5m)}, gaps={missing_5m_buckets}). "
                "Historical/stale/gapped bars are never used as live intraday signals."
            ),
            "ranking": _build_ranking(
                technical_quality=0.0, regime_alignment=0.0, volume_quality=0.0,
                liquidity_suitability=90.0, risk_data_quality=15.0,
            ),
            "order_execution_enabled": False,
        }

    closes_5m = [float(b["close"]) for b in bars_5m]
    highs_5m = [float(b["high"]) for b in bars_5m]
    lows_5m = [float(b["low"]) for b in bars_5m]
    bias_5m = _trend_bias(closes_5m)
    bias_15m = _trend_bias([float(b["close"]) for b in bars_15m]) if len(bars_15m) >= 20 else (
        "BULLISH" if higher_tf_regime == "UPTREND" else ("BEARISH" if higher_tf_regime == "DOWNTREND" else "NEUTRAL")
    )
    ema20_5m = float(calculate_ema(closes_5m, 20, round_output=False)[-1])
    rsi_5m = calculate_rsi(closes_5m, 14)[-1]
    atr_5m = calculate_atr(highs_5m, lows_5m, closes_5m, period=14)
    levels = _compute_structural_levels(bars_5m)
    last_close = closes_5m[-1]

    mtf_agree = "AGREE" if bias_5m == bias_15m and bias_5m in ("BULLISH", "BEARISH") else "DISAGREE"
    tech_reasons = [
        f"5m Close {last_close:.2f} vs 5m EMA20 {ema20_5m:.2f} ({bias_5m}).",
        f"5m RSI(14) = {rsi_5m:.1f}." if rsi_5m is not None else "5m RSI(14) unavailable.",
        f"5m ATR(14) = {atr_5m:.2f}.",
        f"Higher-TF context: {bias_15m} (Daily regime: {higher_tf_regime}).",
    ]

    # Check multi-timeframe agreement & regime compatibility
    if mtf_agree != "AGREE":
        decision = "NO_TRADE"
        direction = "NEUTRAL"
        stop_loss = None
        target = None
        rr_ratio = None
        entry_cond = "Wait for 5m and higher-TF directional alignment."
        inval_cond = "N/A"
        explanation = f"NO_TRADE (Intraday): Multi-timeframe disagreement (5m={bias_5m}, higher-TF={bias_15m})."
    elif (bias_5m == "BULLISH" and higher_tf_regime == "DOWNTREND") or (bias_5m == "BEARISH" and higher_tf_regime == "UPTREND"):
        decision = "NO_TRADE"
        direction = "NEUTRAL"
        stop_loss = None
        target = None
        rr_ratio = None
        entry_cond = "Wait for daily regime alignment."
        inval_cond = "N/A"
        explanation = f"NO_TRADE (Intraday): 5m signal ({bias_5m}) conflicts with daily regime ({higher_tf_regime})."
    elif vol_ev["status"] == "WEAK":
        decision = "WATCH"
        direction = bias_5m
        stop_loss = None
        target = None
        rr_ratio = None
        entry_cond = "Wait for volume expansion above 1.15x average."
        inval_cond = f"Break of 5m EMA20 ({ema20_5m:.2f})."
        explanation = f"WATCH (Intraday): {bias_5m} alignment present, but volume is weak ({vol_ev['ratio']}x)."
    elif rsi_5m is not None and ((bias_5m == "BULLISH" and 55.0 <= rsi_5m <= 70.0) or (bias_5m == "BEARISH" and 30.0 <= rsi_5m <= 45.0)) and atr_5m > 0:
        decision = "BUY" if bias_5m == "BULLISH" else "SELL"
        direction = bias_5m
        if decision == "BUY":
            stop_loss = round(last_close - 1.5 * atr_5m, 2)
            target = round(last_close + 3.0 * atr_5m, 2)
        else:
            stop_loss = round(last_close + 1.5 * atr_5m, 2)
            target = round(last_close - 3.0 * atr_5m, 2)
        rr_ratio = 2.0
        entry_cond = f"Completed 5m candle {'above' if decision == 'BUY' else 'below'} {ema20_5m:.2f} with RSI(14)={rsi_5m:.1f}."
        inval_cond = f"5m close {'below' if decision == 'BUY' else 'above'} {stop_loss:.2f}."
        explanation = f"{decision} (Intraday): 5m and higher-TF agree ({bias_5m}) with compatible regime ({higher_tf_regime})."
    else:
        decision = "WATCH"
        direction = bias_5m
        stop_loss = None
        target = None
        rr_ratio = None
        entry_cond = "Wait for RSI(14) momentum confirmation."
        inval_cond = f"5m close crossing {ema20_5m:.2f}."
        explanation = f"WATCH (Intraday): Directional alignment ({bias_5m}) exists, awaiting momentum confirmation."

    tech_score = 80.0 if decision in ("BUY", "SELL") else (55.0 if decision == "WATCH" else 20.0)
    reg_score = 85.0 if decision in ("BUY", "SELL") else (60.0 if decision == "WATCH" else 20.0)
    vol_score = 75.0 if vol_ev["status"] == "CONFIRMED" else (40.0 if vol_ev["status"] == "UNAVAILABLE" else 30.0)

    return {
        "instrument": "NIFTY 50",
        "exchange": "NSE",
        "horizon": "INTRADAY",
        "strategy_version": "nifty_intraday_v1",
        "decision": decision,
        "signal_direction": direction,
        "market_regime": higher_tf_regime,
        "technical_reasons": tech_reasons,
        "multi_timeframe": {
            "higher_tf_bias": bias_15m,
            "lower_tf_bias": bias_5m,
            "agreement": mtf_agree,
            "explanation": f"Higher-TF bias is {bias_15m}; 5m bias is {bias_5m} ({mtf_agree}).",
        },
        "volume_participation": vol_ev,
        "structural_levels": levels,
        "entry_condition": entry_cond,
        "invalidation_condition": inval_cond,
        "stop_loss_reference": stop_loss,
        "target_reference": target,
        "risk_reward_ratio": rr_ratio,
        "liquidity_and_costs": {
            "liquidity_status": "HIGH_BENCHMARK_PROXY",
            "execution_cost_note": "Intraday brokerage, STT, and spread apply.",
        },
        "data_freshness": data_freshness,
        "source_provenance": source_provenance,
        "closed_candles_used": len(bars_5m),
        "provisional_candle_present": provisional_present,
        "latest_timestamp": str(bars_5m[-1]["timestamp"]),
        "missing_evidence": missing_evidence,
        "known_limitations": limitations,
        "qualification_explanation": explanation,
        "ranking": _build_ranking(
            technical_quality=tech_score,
            regime_alignment=reg_score,
            volume_quality=vol_score,
            liquidity_suitability=90.0,
            risk_data_quality=85.0,
        ),
        "order_execution_enabled": False,
    }


def validate_nifty_swing_walkforward(
    daily_bars: Sequence[Mapping[str, Any]],
    *,
    hold_sessions: int = 3,
    roundtrip_cost_bps: float = 10.0,
) -> Dict[str, Any]:
    """Strictly causal (zero-lookahead) historical walk-forward evaluation on verified daily bars."""
    closed = [b for b in (daily_bars or []) if b.get("is_closed", True) is True]
    if len(closed) < 25:
        return {
            "status": "INSUFFICIENT_HISTORY",
            "sessions_available": len(closed),
            "sessions_required": 25,
            "trade_count": 0,
            "expectancy_pct": None,
            "profit_factor": None,
            "max_drawdown_pct": None,
            "cost_and_slippage_bps": roundtrip_cost_bps,
            "limitations": [f"Only {len(closed)} daily bars available; minimum 25 required for causal walk-forward."],
        }

    trades: List[Dict[str, Any]] = []
    by_regime: Dict[str, List[float]] = {}
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    cost_frac = roundtrip_cost_bps / 10000.0

    for idx in range(21, len(closed) - hold_sessions):
        prefix = closed[: idx + 1]
        rec = evaluate_nifty_swing_recommendation(prefix, data_freshness="HISTORICAL_EOD")
        dec = rec["decision"]
        if dec not in ("BUY", "SELL"):
            continue
        entry_px = _safe_float(closed[idx].get("close"))
        exit_px = _safe_float(closed[idx + hold_sessions].get("close"))
        if not entry_px or not exit_px or entry_px <= 0:
            continue
        raw_ret = ((exit_px - entry_px) / entry_px) if dec == "BUY" else ((entry_px - exit_px) / entry_px)
        net_ret = raw_ret - cost_frac
        net_pct = round(net_ret * 100.0, 4)
        equity *= (1.0 + net_ret)
        peak = max(peak, equity)
        dd = ((peak - equity) / peak) * 100.0
        max_dd = max(max_dd, dd)
        reg = rec["market_regime"]
        by_regime.setdefault(reg, []).append(net_pct)
        trades.append({
            "entry_date": rec["latest_timestamp"],
            "decision": dec,
            "regime": reg,
            "net_return_pct": net_pct,
        })

    n_trades = len(trades)
    wins = [t["net_return_pct"] for t in trades if t["net_return_pct"] > 0]
    losses = [t["net_return_pct"] for t in trades if t["net_return_pct"] <= 0]
    expectancy = round(sum(t["net_return_pct"] for t in trades) / n_trades, 4) if n_trades else None
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else (None if not wins else 999.0)

    mid = n_trades // 2
    in_sample = trades[:mid]
    out_sample = trades[mid:]
    return {
        "status": "VALIDATED_SMALL_SAMPLE" if n_trades > 0 else "NO_QUALIFYING_TRADES",
        "sessions_available": len(closed),
        "evaluated_window": f"{closed[21].get('date') or closed[21].get('timestamp')} -> {closed[-1].get('date') or closed[-1].get('timestamp')}",
        "hold_sessions": hold_sessions,
        "cost_and_slippage_bps": roundtrip_cost_bps,
        "trade_count": n_trades,
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate_pct": round((len(wins) / n_trades) * 100.0, 2) if n_trades else None,
        "expectancy_pct": expectancy,
        "profit_factor": profit_factor,
        "max_drawdown_pct": round(max_dd, 4) if n_trades else 0.0,
        "by_regime": {
            reg: {
                "trades": len(vals),
                "avg_return_pct": round(sum(vals) / len(vals), 4),
            }
            for reg, vals in by_regime.items()
        },
        "in_sample_vs_out_of_sample": {
            "in_sample_trades": len(in_sample),
            "in_sample_expectancy_pct": round(sum(t["net_return_pct"] for t in in_sample) / len(in_sample), 4) if in_sample else None,
            "out_of_sample_trades": len(out_sample),
            "out_of_sample_expectancy_pct": round(sum(t["net_return_pct"] for t in out_sample) / len(out_sample), 4) if out_sample else None,
        },
        "intraday_validation_status": "UNAVAILABLE_INSUFFICIENT_MULTI_DAY_INTRADAY_HISTORY",
        "limitations": [
            f"Only {len(closed)} daily sessions exist in candidate_34; sample size is too small for calibrated probability estimation.",
            "Multi-day intraday 1m/5m historical archive is unavailable locally, so intraday walk-forward cannot be backtested yet.",
        ],
    }


def rank_recommendation_candidates(candidates: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Rank candidates deterministically; allow returning zero actionable recommendations."""
    ordered = sorted(
        candidates,
        key=lambda c: (
            0 if c.get("decision") in ("BUY", "SELL") else (1 if c.get("decision") == "WATCH" else 2),
            -(_safe_float((c.get("ranking") or {}).get("composite_rank_score")) or 0.0),
            str(c.get("horizon") or ""),
        ),
    )
    actionable = [c for c in ordered if c.get("decision") in ("BUY", "SELL")]
    watch = [c for c in ordered if c.get("decision") == "WATCH"]
    rejected = [c for c in ordered if c.get("decision") == "NO_TRADE"]
    return {
        "actionable_count": len(actionable),
        "watch_count": len(watch),
        "rejected_count": len(rejected),
        "ranked_candidates": list(ordered),
    }
