"""Deterministic, evidence-backed Trade Opportunity Lifecycle Intelligence.

Classifies individual NSE equity opportunities into explicit lifecycle states:
- DEVELOPING
- CONFIRMED
- WEAKENING
- INVALIDATED
- INSUFFICIENT_DATA
- UNAVAILABLE

Reuses existing market_scanner, breakout_intelligence, technicals, and
equity_recommendations logic without duplicating indicators or fabricating
entry/stop/target prices or probabilities.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from backend.app.core.breakout_intelligence import DEFAULT_DISCONTINUITY_PCT
from backend.app.core.equity_recommendations import _safe_float
from backend.app.core.market_scanner import (
    DEFAULT_BREAKOUT_LOOKBACK,
    _load_nse_eod_dataset,
    scan_public_nse_eod,
)
from backend.app.core.technicals import calculate_ema, calculate_rsi

LIFECYCLE_STATES = (
    "DEVELOPING",
    "CONFIRMED",
    "WEAKENING",
    "INVALIDATED",
    "INSUFFICIENT_DATA",
    "UNAVAILABLE",
)
VALID_STATE_FILTERS = ("ALL",) + LIFECYCLE_STATES


def _validate_ohlcv_bar(bar: Mapping[str, Any]) -> Optional[str]:
    """Return an error reason if a bar has missing or invalid OHLCV fields."""
    o = _safe_float(bar.get("open"))
    h = _safe_float(bar.get("high"))
    l = _safe_float(bar.get("low"))
    c = _safe_float(bar.get("close"))
    v = _safe_float(bar.get("volume"))
    if None in (o, h, l, c, v):
        return "MISSING_OHLCV_FIELDS"
    if o <= 0 or h <= 0 or l <= 0 or c <= 0 or v < 0:
        return "INVALID_OHLCV_VALUES"
    if h < max(o, c, l) or l > min(o, c, h):
        return "INVALID_OHLCV_RELATIONSHIP"
    return None


def _compute_trailing_context(
    bars_for_isin: Optional[Mapping[str, Mapping[str, Any]]],
    session_date: Optional[str],
    *,
    prior_20d_high: Optional[float],
    sma_20: Optional[float],
) -> Dict[str, Any]:
    """Extract causal trailing indicators (<= session_date) from local daily bars."""
    if not bars_for_isin or not session_date:
        return {
            "bar_count": 0,
            "ohlcv_error": None,
            "has_ca_discontinuity": False,
            "ca_discontinuity_dates": [],
            "rsi_14": None,
            "ema_20": None,
            "ema_20_rising": None,
            "consecutive_closes_below_sma20": 0,
            "consecutive_closes_below_prior_high": 0,
            "recent_high_above_prior_20d": False,
            "return_5d_pct": None,
        }

    ordered_dates = sorted(d for d in bars_for_isin.keys() if d <= session_date)
    ordered_bars = [bars_for_isin[d] for d in ordered_dates]
    bar_count = len(ordered_bars)

    # Validate recent trailing window (up to 25 bars) for OHLCV integrity and CA jumps
    recent = ordered_bars[-25:]
    ohlcv_error: Optional[str] = None
    for b in recent:
        err = _validate_ohlcv_bar(b)
        if err:
            ohlcv_error = err
            break

    ca_dates: List[str] = []
    closes: List[float] = []
    for b in ordered_bars:
        c_val = _safe_float(b.get("close"))
        if c_val is not None and c_val > 0:
            closes.append(c_val)
    for i in range(1, len(recent)):
        prev_c = _safe_float(recent[i - 1].get("close"))
        curr_c = _safe_float(recent[i].get("close"))
        if prev_c and curr_c and prev_c > 0:
            pct_jump = abs(curr_c / prev_c - 1.0) * 100.0
            if pct_jump >= DEFAULT_DISCONTINUITY_PCT:
                ca_dates.append(str(recent[i].get("date") or ""))

    rsi_series = calculate_rsi(closes, period=14) if len(closes) >= 15 else []
    rsi_14 = rsi_series[-1] if rsi_series else None

    ema_series = calculate_ema(closes, period=20) if len(closes) >= 20 else []
    ema_20 = ema_series[-1] if ema_series else None
    ema_prev = ema_series[-2] if len(ema_series) >= 2 else None
    ema_20_rising = (
        (ema_20 > ema_prev) if (ema_20 is not None and ema_prev is not None) else None
    )

    return_5d_pct: Optional[float] = None
    if len(closes) >= 6 and closes[-6] > 0:
        return_5d_pct = round(((closes[-1] - closes[-6]) / closes[-6]) * 100.0, 2)

    consec_below_sma = 0
    if sma_20 is not None and closes:
        for c_val in reversed(closes[-5:]):
            if c_val < sma_20:
                consec_below_sma += 1
            else:
                break

    consec_below_high = 0
    recent_high_above = False
    if prior_20d_high is not None and closes:
        for c_val in reversed(closes[-5:]):
            if c_val < prior_20d_high:
                consec_below_high += 1
            else:
                break
        if len(closes) >= 2 and max(closes[-6:-1]) > prior_20d_high:
            recent_high_above = True

    return {
        "bar_count": bar_count,
        "ohlcv_error": ohlcv_error,
        "has_ca_discontinuity": bool(ca_dates),
        "ca_discontinuity_dates": ca_dates,
        "rsi_14": round(rsi_14, 2) if rsi_14 is not None else None,
        "ema_20": round(ema_20, 2) if ema_20 is not None else None,
        "ema_20_rising": ema_20_rising,
        "consecutive_closes_below_sma20": consec_below_sma,
        "consecutive_closes_below_prior_high": consec_below_high,
        "recent_high_above_prior_20d": recent_high_above,
        "return_5d_pct": return_5d_pct,
    }


def assess_opportunity_lifecycle(
    cand: Mapping[str, Any],
    *,
    market_regime: str,
    freshness_status: str = "HISTORICAL_EOD",
    trailing_context: Optional[Mapping[str, Any]] = None,
    multi_tf_aligned: Optional[bool] = None,
    assessed_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Deterministically assess the lifecycle state of a single equity opportunity."""
    symbol = str(cand.get("symbol") or "").strip() or "UNKNOWN"
    isin = str(cand.get("isin") or "").strip() or None
    exchange = str(cand.get("exchange") or "NSE")
    session_date = cand.get("observation_date")
    data_source = str(cand.get("data_source") or "PUBLIC_NSE_EOD")
    ts_now = assessed_at or datetime.now(timezone.utc).isoformat()

    last_price = _safe_float(cand.get("last_price"))
    sma_20 = _safe_float(cand.get("sma_20"))
    prior_20d_high = _safe_float(cand.get("prior_20d_closing_high"))
    daily_change_pct = _safe_float(cand.get("daily_change_pct"))
    turnover_cr = _safe_float(cand.get("turnover_cr"))

    risk_flags = list(cand.get("risk_flags") or [])
    missing_flags = list(cand.get("missing_data_flags") or [])
    qual_reasons = list(cand.get("qualification_reasons") or [])
    rej_reasons = list(cand.get("rejection_reasons") or [])
    category = str(cand.get("category") or "")
    breakout_status = str(cand.get("breakout_status") or "UNAVAILABLE")

    rs_info = cand.get("relative_strength") or {}
    vol_info = cand.get("volume_confirmation") or {}
    deliv_info = cand.get("delivery_participation") or {}
    rs_20d = _safe_float(rs_info.get("vs_nifty_20d_pct"))
    rs_5d = _safe_float(rs_info.get("vs_nifty_5d_pct"))
    vol_ratio = _safe_float(vol_info.get("volume_ratio_20d"))
    deliv_pct = _safe_float(deliv_info.get("delivery_pct"))

    ctx = dict(trailing_context or {})
    ohlcv_error = ctx.get("ohlcv_error")
    has_ca = bool(ctx.get("has_ca_discontinuity")) or (
        "SUSPICIOUS_CA_DISCONTINUITY" in risk_flags
    )
    ca_dates = list(ctx.get("ca_discontinuity_dates") or [])
    bar_count = ctx.get("bar_count")
    rsi_14 = _safe_float(ctx.get("rsi_14"))
    ema_20 = _safe_float(ctx.get("ema_20"))
    ema_20_rising = ctx.get("ema_20_rising")
    consec_below_sma = int(ctx.get("consecutive_closes_below_sma20") or 0)
    consec_below_high = int(ctx.get("consecutive_closes_below_prior_high") or 0)
    recent_high_above = bool(ctx.get("recent_high_above_prior_20d"))
    return_5d_pct = _safe_float(ctx.get("return_5d_pct"))

    supporting: List[str] = []
    warnings: List[str] = []
    missing: List[str] = list(missing_flags)
    strengthening: List[str] = []
    invalidation: List[str] = []
    reason_codes: List[str] = []

    # Collect missing evidence explicitly
    if vol_ratio is None and "VOLUME_PARTICIPATION_UNAVAILABLE" not in missing:
        missing.append("VOLUME_PARTICIPATION_UNAVAILABLE")
    if rs_20d is None and "RELATIVE_STRENGTH_UNAVAILABLE" not in missing:
        missing.append("RELATIVE_STRENGTH_UNAVAILABLE")
    if deliv_pct is None and "DELIVERY_DATA_UNAVAILABLE" not in missing:
        missing.append("DELIVERY_DATA_UNAVAILABLE")
    if multi_tf_aligned is None and "MULTI_TIMEFRAME_CONTEXT_UNAVAILABLE" not in missing:
        missing.append("MULTI_TIMEFRAME_CONTEXT_UNAVAILABLE")

    # 1. UNAVAILABLE: stale/unavailable freshness, missing/invalid OHLCV, or CA discontinuity
    if freshness_status in ("UNAVAILABLE", "STALE"):
        state = "UNAVAILABLE"
        code = "STALE_MARKET_DATA" if freshness_status == "STALE" else "MARKET_DATA_UNAVAILABLE"
        reason_codes.append(code)
        warnings.append(f"Market data freshness is {freshness_status}.")
        explanation = (
            f"UNAVAILABLE: {symbol} cannot be assessed because market data is {freshness_status.lower()}. "
            "TradeLens waits for fresh verified data rather than guessing."
        )
    elif ohlcv_error is not None or "INVALID_OHLCV_RELATIONSHIP" in risk_flags:
        state = "UNAVAILABLE"
        code = ohlcv_error or "INVALID_OHLCV_RELATIONSHIP"
        reason_codes.append(code)
        warnings.append(f"Price bar integrity check failed ({code}).")
        explanation = (
            f"UNAVAILABLE: {symbol} has missing or inconsistent Open/High/Low/Close/Volume values ({code}) "
            "and is excluded to protect analysis quality."
        )
    elif last_price is None or last_price <= 0:
        state = "UNAVAILABLE"
        reason_codes.append("PRICE_UNAVAILABLE")
        warnings.append("Valid closing price is absent.")
        explanation = f"UNAVAILABLE: Valid price data is absent for {symbol}."
    elif has_ca:
        state = "UNAVAILABLE"
        reason_codes.append("CORPORATE_ACTION_DISCONTINUITY")
        date_note = f" on {', '.join(ca_dates)}" if ca_dates else ""
        warnings.append(
            f"Unadjusted overnight price jump >= {DEFAULT_DISCONTINUITY_PCT:.0f}% detected{date_note} (possible split/bonus)."
        )
        explanation = (
            f"UNAVAILABLE: {symbol} shows a large unadjusted overnight price jump{date_note}, which can reflect "
            "a stock split or bonus rather than market demand. Excluded until adjusted history is available."
        )
    # 2. INSUFFICIENT_DATA
    elif (
        "INSUFFICIENT_20D_HISTORY" in missing_flags
        or "INSUFFICIENT_HISTORY" in risk_flags
        or any("INSUFFICIENT" in r.upper() for r in rej_reasons)
        or (bar_count is not None and bar_count > 0 and bar_count < DEFAULT_BREAKOUT_LOOKBACK)
    ):
        state = "INSUFFICIENT_DATA"
        reason_codes.append("INSUFFICIENT_20D_HISTORY")
        warnings.append(
            f"Requires at least {DEFAULT_BREAKOUT_LOOKBACK} valid daily trading sessions before a setup can be judged."
        )
        explanation = (
            f"INSUFFICIENT_DATA: {symbol} does not yet have {DEFAULT_BREAKOUT_LOOKBACK} sessions of clean daily "
            "history, so trend and breakout comparisons cannot be computed reliably."
        )
    else:
        # Build factual evidence lists for valid symbols
        above_sma = (sma_20 is not None and last_price > sma_20)
        above_prior_high = (prior_20d_high is not None and last_price > prior_20d_high)

        if above_sma:
            supporting.append(
                f"Price (₹{last_price:.2f}) is holding above its 20-day average (20D SMA ₹{sma_20:.2f}), showing short-term trend support."
            )
        elif sma_20 is not None:
            warnings.append(
                f"Price (₹{last_price:.2f}) is below its 20-day average (20D SMA ₹{sma_20:.2f})."
            )

        if breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT":
            if prior_20d_high is not None:
                supporting.append(
                    f"Closed above its prior 20-day closing high (₹{prior_20d_high:.2f}), showing breakout strength."
                )
            else:
                supporting.append("Confirmed 20-day closing high breakout.")
        elif breakout_status in ("APPROACHING_BREAKOUT", "APPROACHING_20D_HIGH", "EARLY_STRENGTH"):
            supporting.append(
                f"Setup is {breakout_status.replace('_', ' ').lower()}, trading near recent 20-day highs."
            )

        if rs_20d is not None:
            if rs_20d > 0:
                supporting.append(
                    f"Outperforming NIFTY 50 by +{rs_20d:.2f}% over the last 20 sessions (positive relative strength)."
                )
            elif rs_20d <= -5.0:
                warnings.append(
                    f"Underperforming NIFTY 50 by {rs_20d:.2f}% over 20 sessions (weak relative strength)."
                )

        if vol_ratio is not None:
            if vol_ratio >= 1.2:
                supporting.append(
                    f"Trading volume is {vol_ratio:.2f}x the 20-day average, showing active buyer participation."
                )
            elif vol_ratio < 0.8:
                warnings.append(
                    f"Volume is muted at {vol_ratio:.2f}x the 20-day average."
                )

        if deliv_pct is not None and deliv_pct >= 45.0:
            supporting.append(f"Delivery volume is {deliv_pct:.1f}%, indicating positional accumulation.")

        if rsi_14 is not None:
            if rsi_14 >= 52.0:
                supporting.append(f"14-day RSI momentum is constructive at {rsi_14:.1f}.")
            elif rsi_14 < 45.0:
                warnings.append(f"14-day RSI momentum has weakened to {rsi_14:.1f} (below 45).")

        if market_regime == "DOWNTREND":
            warnings.append(
                "Broader NIFTY 50 market regime is DOWNTREND, which increases the risk of failed breakouts."
            )
        elif market_regime == "UPTREND":
            supporting.append("Broader NIFTY 50 market regime is UPTREND, supporting continuation setups.")

        if multi_tf_aligned is False:
            warnings.append("Lower/higher timeframes disagree (multi-timeframe conflict).")
        elif multi_tf_aligned is True:
            supporting.append("Multiple timeframes agree on trend direction.")

        if "LOW_LIQUIDITY" in risk_flags:
            warnings.append(
                f"Low liquidity flagged (turnover ₹{turnover_cr:.2f} Cr); wider price swings and slippage risk."
                if turnover_cr is not None
                else "Low liquidity flagged."
            )

        # Standard invalidation & strengthening guidance
        if sma_20 is not None:
            invalidation.append(
                f"Sustained closes below the 20-day average (₹{sma_20:.2f}) accompanied by weak relative strength."
            )
        if prior_20d_high is not None:
            invalidation.append(
                f"Failure back below the prior 20-day high (₹{prior_20d_high:.2f}) with multi-day follow-through selling."
            )
        if not invalidation:
            invalidation.append("Breakdown below short-term trend support with deteriorating momentum.")

        # 3. INVALIDATED: explicit thesis failure (never a single isolated weak candle)
        multi_day_sma_break = consec_below_sma >= 2
        deep_rs_loss = (rs_20d is not None and rs_20d <= -5.0)
        failed_breakout_followthrough = (
            recent_high_above and consec_below_high >= 2 and not above_sma
        )
        structural_failure = (
            not above_sma
            and (
                multi_day_sma_break
                or deep_rs_loss
                or failed_breakout_followthrough
                or (category == "FAILURE_RISK" and (return_5d_pct is not None and return_5d_pct <= -4.0))
            )
        )
        explicit_rejection_breakdown = (
            "LOW_LIQUIDITY" in risk_flags
            and not above_sma
            and (rs_20d is not None and rs_20d < 0)
        )

        if structural_failure or explicit_rejection_breakdown:
            state = "INVALIDATED"
            if multi_day_sma_break:
                reason_codes.append("MULTI_DAY_BELOW_20D_SMA")
            if deep_rs_loss:
                reason_codes.append("NEGATIVE_RELATIVE_STRENGTH_THESIS_FAILURE")
            if failed_breakout_followthrough:
                reason_codes.append("FAILED_BREAKOUT_WITH_FOLLOWTHROUGH_SELLING")
            if not reason_codes:
                reason_codes.append("STRUCTURAL_THESIS_FAILURE")
            strengthening.append(
                "Must reclaim its 20-day average and rebuild positive relative strength before re-evaluating."
            )
            explanation = (
                f"INVALIDATED: {symbol}'s bullish setup has broken down with multi-factor confirmation "
                f"({', '.join(reason_codes)}), rather than a single weak day."
            )
        else:
            # 4. WEAKENING: meaningful deterioration without full thesis invalidation
            momentum_deteriorated = (
                (rsi_14 is not None and rsi_14 < 48.0)
                or (rs_5d is not None and rs_5d <= -2.5)
                or (return_5d_pct is not None and return_5d_pct <= -3.5)
            )
            stalled_breakout = (
                recent_high_above
                and prior_20d_high is not None
                and not above_prior_high
            )
            single_weak_candle_below_sma = (
                sma_20 is not None and not above_sma and consec_below_sma <= 1
            )
            tf_conflict = (multi_tf_aligned is False)

            if (
                category == "WEAK_OR_DETERIORATING"
                or stalled_breakout
                or momentum_deteriorated
                or single_weak_candle_below_sma
                or tf_conflict
            ):
                state = "WEAKENING"
                if stalled_breakout:
                    reason_codes.append("BREAKOUT_STALLED_BELOW_PRIOR_HIGH")
                if momentum_deteriorated:
                    reason_codes.append("MOMENTUM_DETERIORATION")
                if single_weak_candle_below_sma:
                    reason_codes.append("ISOLATED_DIP_BELOW_20D_SMA")
                if tf_conflict:
                    reason_codes.append("TIMEFRAME_CONFLICT")
                if category == "WEAK_OR_DETERIORATING" and "CATEGORY_WEAK_OR_DETERIORATING" not in reason_codes:
                    reason_codes.append("CATEGORY_WEAK_OR_DETERIORATING")
                if sma_20 is not None and not above_sma:
                    strengthening.append(f"Reclaim and hold above the 20-day average (₹{sma_20:.2f}).")
                if prior_20d_high is not None and not above_prior_high:
                    strengthening.append(f"Close back above the prior 20-day high (₹{prior_20d_high:.2f}) on stronger volume.")
                if tf_conflict:
                    strengthening.append("Wait for shorter and daily timeframes to align in the same direction.")
                explanation = (
                    f"WEAKENING: {symbol} shows signs of fading momentum or pullback ({', '.join(reason_codes)}), "
                    "but has not suffered a full multi-session breakdown."
                )
            else:
                # 5. CONFIRMED vs 6. DEVELOPING
                regime_ok = (
                    market_regime == "UPTREND"
                    or (
                        market_regime == "RANGE"
                        and rs_20d is not None
                        and rs_20d >= 5.0
                        and deliv_pct is not None
                        and deliv_pct >= 45.0
                    )
                )
                volume_ok = (vol_ratio is not None and vol_ratio >= 1.2)
                rs_ok = (rs_20d is not None and rs_20d > 0)
                momentum_ok = (rsi_14 is None or rsi_14 >= 52.0)
                tf_ok = (multi_tf_aligned is not False)
                trend_ok = above_sma and (ema_20 is None or last_price >= ema_20)

                if (
                    breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT"
                    and len(risk_flags) == 0
                    and trend_ok
                    and momentum_ok
                    and rs_ok
                    and volume_ok
                    and regime_ok
                    and tf_ok
                ):
                    state = "CONFIRMED"
                    reason_codes.extend([
                        "CONFIRMED_20D_BREAKOUT",
                        "ABOVE_20D_SMA",
                        "POSITIVE_RELATIVE_STRENGTH",
                        "VOLUME_CONFIRMED",
                        "REGIME_ALIGNED",
                    ])
                    explanation = (
                        f"CONFIRMED ({freshness_status}): {symbol} passed all breakout, trend, volume "
                        f"({vol_ratio:.2f}x), relative strength (+{rs_20d:.2f}%), and {market_regime} regime checks."
                    )
                else:
                    state = "DEVELOPING"
                    if breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT":
                        reason_codes.append("BREAKOUT_PRESENT_AWAITING_FULL_CONFIRMATION")
                    elif breakout_status in ("APPROACHING_BREAKOUT", "APPROACHING_20D_HIGH", "EARLY_STRENGTH"):
                        reason_codes.append("APPROACHING_BREAKOUT")
                    else:
                        reason_codes.append("EARLY_SETUP_WATCH")

                    if not above_prior_high and prior_20d_high is not None:
                        strengthening.append(
                            f"A daily close above ₹{prior_20d_high:.2f} (prior 20-day closing high)."
                        )
                    if not volume_ok:
                        if vol_ratio is None:
                            strengthening.append("Verified volume ratio >= 1.2x the 20-day average.")
                        else:
                            strengthening.append(f"Volume expansion from {vol_ratio:.2f}x to >= 1.2x average.")
                    if not rs_ok:
                        strengthening.append("Positive 20-day relative strength outperforming NIFTY 50.")
                    if not regime_ok:
                        strengthening.append(
                            f"Broader NIFTY 50 market regime improving from {market_regime} toward UPTREND."
                        )
                    if not momentum_ok and rsi_14 is not None:
                        strengthening.append(f"14-day RSI strengthening above 52 (currently {rsi_14:.1f}).")

                    explanation = (
                        f"DEVELOPING ({freshness_status}): {symbol} shows constructive price structure, "
                        "but still needs missing confirmation checks before qualifying as CONFIRMED."
                    )

    structural_levels = {
        "last_eod_close": last_price,
        "reference_20d_sma": round(sma_20, 2) if sma_20 is not None else None,
        "reference_20d_closing_high": round(prior_20d_high, 2) if prior_20d_high is not None else None,
        "level_semantics": "HISTORICAL_EOD_REFERENCE_ONLY_NOT_ORDER_PRICES",
    }

    from backend.app.core.data_freshness import classify_price_freshness

    price_prov = classify_price_freshness(
        price=last_price,
        source=data_source,
        session_date=session_date,
        observation_timestamp=None,
        declared_freshness=freshness_status,
        insufficient_history=(state == "INSUFFICIENT_DATA"),
    )

    return {
        "symbol": symbol,
        "isin": isin,
        "exchange": exchange,
        "lifecycle_state": state,
        "reason_codes": reason_codes,
        "assessed_at": ts_now,
        "data_source": data_source,
        "data_freshness": freshness_status,
        "session_date": session_date,
        "price_provenance": price_prov,
        "market_regime": market_regime,
        "breakout_status": breakout_status,
        "supporting_evidence": supporting,
        "warning_conditions": warnings,
        "missing_evidence": missing,
        "strengthening_conditions": strengthening,
        "invalidation_conditions": invalidation,
        "risk_flags": risk_flags,
        "explanation": explanation,
        "structural_levels": structural_levels,
        "stop_loss_reference": None,
        "target_reference": None,
        "calibrated_probability": None,
        "indicator_evidence": {
            "last_close": last_price,
            "daily_change_pct": daily_change_pct,
            "sma_20": round(sma_20, 2) if sma_20 is not None else None,
            "ema_20": ema_20,
            "rsi_14": rsi_14,
            "rs_vs_nifty_20d_pct": rs_20d,
            "rs_vs_nifty_5d_pct": rs_5d,
            "volume_ratio_vs_20d": vol_ratio,
            "delivery_pct": deliv_pct,
            "turnover_cr": turnover_cr,
        },
        "order_execution_enabled": False,
    }


def evaluate_opportunity_lifecycle(
    data_root: Path,
    *,
    archive_source: str = "candidate_34",
    symbol: Optional[str] = None,
    state: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
    min_turnover_cr: float = 1.0,
    intraday_state_dir: Optional[Path] = None,
    intraday_freshness: str = "UNAVAILABLE",
    in_trading_hours: bool = False,
    intraday_provenance: str = "UNAVAILABLE",
) -> Dict[str, Any]:
    """Evaluate lifecycle states across the verified local NSE EOD archive."""
    ts_now = datetime.now(timezone.utc).isoformat()
    target_sym = str(symbol or "").strip().upper() or None
    selected_state = str(state or "ALL").strip().upper() or "ALL"
    if selected_state not in VALID_STATE_FILTERS:
        raise ValueError(f"state must be one of: {', '.join(VALID_STATE_FILTERS)}")
    if limit < 1 or limit > 50:
        raise ValueError("limit must be between 1 and 50")
    if offset < 0:
        raise ValueError("offset must be >= 0")

    scan = scan_public_nse_eod(
        data_root=data_root,
        limit=100,
        offset=0,
        include_rejected=True,
        search=target_sym,
        min_turnover_cr=min_turnover_cr,
    )
    if scan.get("status") != "AVAILABLE":
        return {
            "generated_at": ts_now,
            "status": "UNAVAILABLE",
            "archive_source": archive_source,
            "data_source": "PUBLIC_NSE_EOD",
            "data_freshness": "UNAVAILABLE",
            "session_date": None,
            "market_regime": "UNAVAILABLE",
            "selected_state": selected_state,
            "total_assessed": 0,
            "matched_count": 0,
            "returned_count": 0,
            "limit": limit,
            "offset": offset,
            "has_prev": False,
            "has_next": False,
            "pagination": {
                "limit": limit,
                "offset": offset,
                "matched_count": 0,
                "returned_count": 0,
                "has_prev": False,
                "has_next": False,
                "page": 1,
                "total_pages": 0,
            },
            "state_counts": {s: 0 for s in LIFECYCLE_STATES},
            "assessments": [],
            "reason": scan.get("reason") or "LOCAL_EOD_ARCHIVE_UNAVAILABLE",
            "order_execution_enabled": False,
            "research_only": True,
        }

    loaded = _load_nse_eod_dataset(data_root)
    bars_by_isin = loaded.get("bars_by_isin_date") or {}
    session_date = scan.get("session_date")
    m_ov = scan.get("market_overview") or {}
    regime_info = m_ov.get("regime") or {}
    market_regime = str(regime_info.get("regime") or "UNAVAILABLE")
    freshness = str(scan.get("freshness_status") or "HISTORICAL_EOD")

    raw_pool: List[Mapping[str, Any]] = []
    raw_pool.extend(scan.get("candidates") or [])
    raw_pool.extend(scan.get("early_strength_candidates") or [])
    raw_pool.extend(scan.get("weak_or_deteriorating_candidates") or [])
    raw_pool.extend(scan.get("failure_risk_candidates") or [])
    raw_pool.extend((scan.get("rejected_candidates") or [])[:30])

    seen = set()
    assessments: List[Dict[str, Any]] = []
    for item in raw_pool:
        sym = str(item.get("symbol") or "").strip().upper()
        if target_sym and sym != target_sym:
            continue
        k = str(item.get("isin") or sym)
        if not k or k in seen:
            continue
        seen.add(k)
        isin_key = str(item.get("isin") or "")
        trailing_ctx = _compute_trailing_context(
            bars_by_isin.get(isin_key),
            session_date,
            prior_20d_high=_safe_float(item.get("prior_20d_closing_high")),
            sma_20=_safe_float(item.get("sma_20")),
        )
        assessments.append(
            assess_opportunity_lifecycle(
                item,
                market_regime=market_regime,
                freshness_status=freshness,
                trailing_context=trailing_ctx,
                assessed_at=ts_now,
            )
        )

    if target_sym and not assessments:
        assessments.append(
            {
                "symbol": target_sym,
                "isin": None,
                "exchange": "NSE",
                "lifecycle_state": "UNAVAILABLE",
                "reason_codes": ["SYMBOL_NOT_FOUND_IN_ARCHIVE"],
                "assessed_at": ts_now,
                "data_source": "PUBLIC_NSE_EOD",
                "data_freshness": freshness,
                "session_date": session_date,
                "market_regime": market_regime,
                "breakout_status": "UNAVAILABLE",
                "supporting_evidence": [],
                "warning_conditions": [
                    f"{target_sym} was not found in the active {archive_source} EOD universe (or did not meet minimum turnover ₹{min_turnover_cr:.2f} Cr)."
                ],
                "missing_evidence": ["SYMBOL_EOD_HISTORY_UNAVAILABLE"],
                "strengthening_conditions": [],
                "invalidation_conditions": [],
                "explanation": (
                    f"UNAVAILABLE: No verified EOD record was found for {target_sym} in {archive_source}."
                ),
                "structural_levels": {
                    "last_eod_close": None,
                    "reference_20d_sma": None,
                    "reference_20d_closing_high": None,
                    "level_semantics": "HISTORICAL_EOD_REFERENCE_ONLY_NOT_ORDER_PRICES",
                },
                "stop_loss_reference": None,
                "target_reference": None,
                "calibrated_probability": None,
                "indicator_evidence": {},
                "order_execution_enabled": False,
            }
        )

    state_counts = {s: 0 for s in LIFECYCLE_STATES}
    for a in assessments:
        st = a["lifecycle_state"]
        state_counts[st] = state_counts.get(st, 0) + 1

    from backend.app.core.decision_timing import (
        build_stock_decision_timing,
        load_equity_intraday_1m_bars,
    )
    from backend.app.core.opportunity_ranking import rank_opportunity_assessments
    from backend.app.core.setup_progression import (
        _compute_prior_session_snapshot,
        evaluate_setup_progression,
    )

    for item in assessments:
        sym = str(item.get("symbol") or "")
        isin_key = str(item.get("isin") or "")
        dt_payload = build_stock_decision_timing(
            symbol=sym,
            lifecycle_assessment=item,
            intraday_1m_bars=(),
            intraday_freshness="UNAVAILABLE",
            in_trading_hours=False,
            intraday_provenance="UNAVAILABLE",
        )
        item["decision_timing"] = dt_payload
        prior_snap = _compute_prior_session_snapshot(bars_by_isin.get(isin_key), session_date)
        item["setup_progression"] = evaluate_setup_progression(
            symbol=sym,
            lifecycle_assessment=item,
            decision_timing=dt_payload,
            prior_snapshot=prior_snap,
        )

    assessments, ranking_summary = rank_opportunity_assessments(
        assessments,
        market_regime=market_regime,
    )

    matched = (
        assessments
        if selected_state == "ALL"
        else [a for a in assessments if a["lifecycle_state"] == selected_state]
    )
    matched_count = len(matched)
    page = matched[offset : offset + limit]
    returned_count = len(page)
    has_prev = offset > 0
    has_next = (offset + returned_count) < matched_count
    page_num = (offset // limit) + 1
    total_pages = ((matched_count + limit - 1) // limit) if matched_count else 0

    if intraday_state_dir is not None:
        for item in page:
            sym = str(item.get("symbol") or "")
            bars_1m = load_equity_intraday_1m_bars(intraday_state_dir, sym)
            if bars_1m or intraday_freshness != "UNAVAILABLE":
                item["decision_timing"] = build_stock_decision_timing(
                    symbol=sym,
                    lifecycle_assessment=item,
                    intraday_1m_bars=bars_1m,
                    intraday_freshness=intraday_freshness,
                    in_trading_hours=in_trading_hours,
                    intraday_provenance=intraday_provenance,
                )

    return {
        "generated_at": ts_now,
        "status": "AVAILABLE",
        "archive_source": archive_source,
        "data_source": "PUBLIC_NSE_EOD",
        "data_freshness": freshness,
        "session_date": session_date,
        "market_regime": market_regime,
        "selected_state": selected_state,
        "total_assessed": len(assessments),
        "matched_count": matched_count,
        "returned_count": returned_count,
        "limit": limit,
        "offset": offset,
        "has_prev": has_prev,
        "has_next": has_next,
        "pagination": {
            "limit": limit,
            "offset": offset,
            "matched_count": matched_count,
            "returned_count": returned_count,
            "has_prev": has_prev,
            "has_next": has_next,
            "page": page_num,
            "total_pages": total_pages,
        },
        "state_counts": state_counts,
        "ranking_summary": ranking_summary,
        "assessments": page,
        "order_execution_enabled": False,
        "research_only": True,
    }
