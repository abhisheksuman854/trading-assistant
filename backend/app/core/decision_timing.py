"""Deterministic, evidence-driven Trade Decision Timing & Actionability engine.

Translates existing NSE EOD lifecycle/recommendation evidence and (when genuinely
available) live equity 1m->5m/15m WebSocket candles into beginner-friendly timing
states without fabricating entry/stop/target prices or probabilities.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from backend.app.core.equity_recommendations import _safe_float
from backend.app.core.technicals import calculate_ema, calculate_rsi
from backend.app.core.trade_recommendations import (
    _evaluate_volume_evidence,
    _resample_closed_bars,
    _trend_bias,
)

DECISION_TIMING_STATES = (
    "SETUP DEVELOPING",
    "WAIT",
    "ENTRY CONDITIONS MET",
    "THESIS WEAKENING",
    "THESIS INVALIDATED",
    "INSUFFICIENT DATA",
)


def load_equity_intraday_1m_bars(
    state_dir: Optional[Path],
    symbol: str,
) -> List[Dict[str, Any]]:
    """Load persisted WebSocket 1m bars for a specific NSE equity symbol (never NIFTY proxy)."""
    if state_dir is None or not symbol:
        return []
    safe_sym = "".join(c for c in symbol.strip().upper() if c.isalnum() or c in ("-", "_"))
    if not safe_sym:
        return []
    ws_path = Path(state_dir) / "chart_candles" / f"ws_intraday_1m_{safe_sym}.json"
    if not ws_path.exists():
        return []
    try:
        raw = json.loads(ws_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [r for r in raw if isinstance(r, dict)]
        if isinstance(raw, dict):
            bars = raw.get("candles") or raw.get("bars") or []
            return [r for r in bars if isinstance(r, dict)]
    except Exception:
        return []
    return []


def evaluate_swing_decision_timing(
    *,
    symbol: str,
    lifecycle_state: str,
    market_regime: str,
    data_freshness: str,
    session_date: Optional[str],
    breakout_status: str,
    last_price: Optional[float],
    sma_20: Optional[float],
    rs_20d: Optional[float],
    vol_ratio: Optional[float],
    deliv_pct: Optional[float],
    rsi_14: Optional[float] = None,
    risk_flags: Sequence[str] = (),
    supporting_evidence: Sequence[str] = (),
    warning_conditions: Sequence[str] = (),
    missing_evidence: Sequence[str] = (),
    strengthening_conditions: Sequence[str] = (),
    invalidation_conditions: Sequence[str] = (),
) -> Dict[str, Any]:
    """Deterministically classify Swing/EOD decision timing from verified EOD evidence."""
    obs_date = session_date or "--"
    supporting = list(supporting_evidence)
    warnings = list(warning_conditions)
    missing = list(missing_evidence)
    blocking: List[str] = []
    upgrade_reqs = list(strengthening_conditions)
    inv_reqs = list(invalidation_conditions)
    reason_codes: List[str] = []

    regime_ctx = (
        f"NIFTY 50 daily regime is {market_regime}."
        if market_regime and market_regime != "UNAVAILABLE"
        else "Broader NIFTY 50 regime is unavailable."
    )

    # 1. INSUFFICIENT DATA
    if (
        lifecycle_state in ("INSUFFICIENT_DATA", "UNAVAILABLE")
        or data_freshness in ("UNAVAILABLE", "STALE")
        or last_price is None
        or last_price <= 0
    ):
        decision_state = "INSUFFICIENT DATA"
        reason_codes.append("INSUFFICIENT_OR_UNAVAILABLE_EOD_DATA")
        blocking.append("Reliable 20-day EOD price/volume history is incomplete, stale, or unavailable.")
        next_candle_required = True
        explanation = (
            f"INSUFFICIENT DATA ({data_freshness} · {obs_date}): {symbol} cannot be evaluated for a swing "
            "decision because reliable historical EOD evidence is missing or unavailable."
        )
    # 2. THESIS INVALIDATED
    elif lifecycle_state == "INVALIDATED":
        decision_state = "THESIS INVALIDATED"
        reason_codes.append("SWING_THESIS_INVALIDATED")
        blocking.append("Prior bullish structure has broken down across multiple confirmation checks.")
        next_candle_required = True
        explanation = (
            f"THESIS INVALIDATED ({data_freshness} · {obs_date}): {symbol}'s setup no longer holds after "
            "sustained breakdown below its 20-day trend support and/or weak relative strength."
        )
    # 3. THESIS WEAKENING
    elif lifecycle_state == "WEAKENING":
        decision_state = "THESIS WEAKENING"
        reason_codes.append("SWING_THESIS_WEAKENING")
        blocking.append("Recent momentum or price structure has softened; confirmation is not intact.")
        next_candle_required = True
        explanation = (
            f"THESIS WEAKENING ({data_freshness} · {obs_date}): {symbol} shows fading momentum or a pullback "
            "below key levels. Wait for stabilization before considering an entry."
        )
    # 4. ENTRY CONDITIONS MET (strict gates — never auto-mapped without verifying all gates)
    else:
        above_sma = sma_20 is not None and last_price > sma_20
        vol_ok = vol_ratio is not None and vol_ratio >= 1.2
        rs_ok = rs_20d is not None and rs_20d > 0
        rsi_ok = rsi_14 is None or rsi_14 >= 52.0
        regime_ok = market_regime == "UPTREND" or (
            market_regime == "RANGE"
            and rs_20d is not None
            and rs_20d >= 5.0
            and deliv_pct is not None
            and deliv_pct >= 45.0
        )

        if (
            lifecycle_state == "CONFIRMED"
            and data_freshness == "HISTORICAL_EOD"
            and session_date is not None
            and breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT"
            and len(risk_flags) == 0
            and above_sma
            and vol_ok
            and rs_ok
            and rsi_ok
            and regime_ok
        ):
            decision_state = "ENTRY CONDITIONS MET"
            reason_codes.extend(["SWING_EOD_GATES_SATISFIED", "HISTORICAL_EOD_CONFIRMED"])
            next_candle_required = False
            explanation = (
                f"ENTRY CONDITIONS MET ({data_freshness} · {obs_date}): {symbol} satisfies all swing EOD "
                "breakout, trend, volume, relative-strength, and regime gates. This indicates rule satisfaction, "
                "not a price prediction or guarantee."
            )
        else:
            # Distinguish SETUP DEVELOPING vs WAIT
            if not above_sma and sma_20 is not None:
                blocking.append(f"Price (₹{last_price:.2f}) is not above 20-day average (₹{sma_20:.2f}).")
            if breakout_status != "CONFIRMED_20D_HIGH_BREAKOUT":
                blocking.append(f"20-day closing breakout is not confirmed yet ({breakout_status}).")
            if not vol_ok:
                blocking.append(
                    "Trading volume confirmation (>= 1.2x 20D average) is missing."
                    if vol_ratio is None
                    else f"Trading volume ({vol_ratio:.2f}x) is below the 1.2x confirmation threshold."
                )
            if not rs_ok:
                blocking.append(
                    "20-day relative strength vs NIFTY 50 is unavailable."
                    if rs_20d is None
                    else f"20-day relative strength vs NIFTY 50 ({rs_20d:.2f}%) is not positive."
                )
            if not regime_ok:
                blocking.append(f"Broader NIFTY 50 market regime ({market_regime}) does not support swing entries.")
            if "LOW_LIQUIDITY" in risk_flags:
                blocking.append("Low liquidity increases execution and slippage risk.")

            constructive_formation = (
                breakout_status in ("CONFIRMED_20D_HIGH_BREAKOUT", "APPROACHING_BREAKOUT", "APPROACHING_20D_HIGH", "EARLY_STRENGTH")
                and above_sma
                and (rs_20d is not None and rs_20d > 0)
                and "LOW_LIQUIDITY" not in risk_flags
            )
            next_candle_required = True
            if constructive_formation and lifecycle_state == "DEVELOPING":
                decision_state = "SETUP DEVELOPING"
                reason_codes.append("POSITIVE_STRUCTURE_AWAITING_CONFIRMATION")
                explanation = (
                    f"SETUP DEVELOPING ({data_freshness} · {obs_date}): {symbol} is forming constructive price "
                    f"structure above its 20-day average, but confirmation is incomplete ({blocking[0] if blocking else 'awaiting gates'}). "
                    "Reassess after the next completed EOD session."
                )
            else:
                decision_state = "WAIT"
                reason_codes.append("BLOCKING_CONDITIONS_PRESENT")
                main_blocker = blocking[0] if blocking else "Trend, volume, and market regime are not yet aligned."
                explanation = (
                    f"WAIT ({data_freshness} · {obs_date}): {symbol} is not ready for a swing entry decision yet — "
                    f"{main_blocker} Reassess after the next completed EOD session."
                )

    return {
        "decision_state": decision_state,
        "horizon": "SWING",
        "data_provenance": "PUBLIC_NSE_EOD",
        "data_freshness": data_freshness,
        "observed_at": obs_date,
        "reason_codes": reason_codes,
        "supporting_evidence": supporting,
        "blocking_conditions": blocking,
        "weakening_warnings": warnings,
        "missing_evidence": missing,
        "market_regime_context": regime_ctx,
        "next_upgrade_requirements": upgrade_reqs,
        "invalidation_conditions": inv_reqs,
        "next_candle_required": next_candle_required,
        "explanation": explanation,
        "stop_loss_reference": None,
        "target_reference": None,
        "calibrated_probability": None,
        "order_execution_enabled": False,
    }


def evaluate_intraday_decision_timing(
    *,
    symbol: str,
    intraday_1m_bars: Sequence[Mapping[str, Any]],
    higher_tf_regime: str,
    daily_lifecycle_state: str,
    data_freshness: str = "UNAVAILABLE",
    in_trading_hours: bool = False,
    source_provenance: str = "UNAVAILABLE",
) -> Dict[str, Any]:
    """Evaluate Intraday timing strictly from actual closed equity 1m->5m/15m bars (never NIFTY/EOD proxy)."""
    bars_5m = _resample_closed_bars(intraday_1m_bars or [], 5)
    bars_15m = _resample_closed_bars(intraday_1m_bars or [], 15)
    vol_ev = _evaluate_volume_evidence(bars_5m)
    latest_ts = str(bars_5m[-1]["timestamp"]) if bars_5m else None

    missing: List[str] = []
    supporting: List[str] = []
    blocking: List[str] = []
    warnings: List[str] = []
    upgrade_reqs: List[str] = []
    inv_reqs: List[str] = [
        "Loss of 5m EMA20 support accompanied by bearish 5m/15m timeframe alignment.",
    ]
    reason_codes: List[str] = []

    if not in_trading_hours:
        missing.append("OUTSIDE_NSE_REGULAR_HOURS")
    if data_freshness != "LIVE":
        missing.append(f"LIVE_EQUITY_FEED_UNAVAILABLE ({data_freshness})")
    if len(bars_5m) < 20:
        missing.append(f"INSUFFICIENT_EQUITY_5M_BARS ({len(bars_5m)}/20)")
    if len(bars_15m) < 6:
        missing.append(f"INSUFFICIENT_EQUITY_15M_BARS ({len(bars_15m)}/6)")
    if vol_ev.get("status") == "UNAVAILABLE":
        missing.append("EQUITY_INTRADAY_VOLUME_UNAVAILABLE")

    regime_ctx = f"Higher-timeframe daily regime is {higher_tf_regime}."

    # Gate 1: No live equity candles or outside hours -> INSUFFICIENT DATA or WAIT
    if not intraday_1m_bars or data_freshness != "LIVE":
        decision_state = "INSUFFICIENT DATA"
        reason_codes.append("NO_LIVE_EQUITY_INTRADAY_CANDLES")
        blocking.append(
            "Actual LIVE equity 1m/5m/15m candles are not available; historical EOD and NIFTY index ticks are never substituted."
        )
        upgrade_reqs.append(
            "Active NSE regular session (09:15–15:30 IST) with LIVE equity WebSocket candles (>= 20 closed 5m and >= 6 closed 15m bars)."
        )
        explanation = (
            f"INSUFFICIENT DATA (INTRADAY · {data_freshness}): {symbol} has no live intraday equity candle "
            "feed right now. Intraday timing is disabled rather than substituting EOD or index data."
        )
    elif not in_trading_hours or len(bars_5m) < 20 or len(bars_15m) < 6:
        decision_state = "WAIT" if in_trading_hours else "INSUFFICIENT DATA"
        reason_codes.append("INTRADAY_BAR_WARMUP_INCOMPLETE" if in_trading_hours else "OUTSIDE_NSE_REGULAR_HOURS")
        if not in_trading_hours:
            blocking.append("NSE regular trading session (09:15–15:30 IST) is not active.")
        if len(bars_5m) < 20 or len(bars_15m) < 6:
            blocking.append(
                f"Closed intraday candles are still warming up (5m: {len(bars_5m)}/20, 15m: {len(bars_15m)}/6)."
            )
        upgrade_reqs.append("Wait for at least 20 closed 5m bars and 6 closed 15m bars during live market hours.")
        explanation = (
            f"{decision_state} (INTRADAY · {data_freshness}): {symbol} needs more completed live intraday "
            f"candles (5m: {len(bars_5m)}/20, 15m: {len(bars_15m)}/6) before an intraday decision can be made."
        )
    elif daily_lifecycle_state == "INVALIDATED":
        decision_state = "THESIS INVALIDATED"
        reason_codes.append("HIGHER_TF_THESIS_INVALIDATED")
        blocking.append("Daily structural thesis is invalidated.")
        explanation = (
            f"THESIS INVALIDATED (INTRADAY · LIVE): {symbol}'s broader daily setup is invalidated, "
            "so intraday bullish entries are blocked."
        )
    else:
        closes_5m = [float(b["close"]) for b in bars_5m]
        closes_15m = [float(b["close"]) for b in bars_15m]
        bias_5m = _trend_bias(closes_5m)
        bias_15m = _trend_bias(closes_15m) if len(closes_15m) >= 20 else (
            "BULLISH" if higher_tf_regime == "UPTREND" else ("BEARISH" if higher_tf_regime == "DOWNTREND" else "NEUTRAL")
        )
        ema20_5m = float(calculate_ema(closes_5m, 20, round_output=False)[-1])
        rsi_5m = calculate_rsi(closes_5m, 14)[-1]
        last_close = closes_5m[-1]
        mtf_agree = bias_5m == bias_15m and bias_5m == "BULLISH"

        if last_close > ema20_5m:
            supporting.append(f"5m Close (₹{last_close:.2f}) is above 5m EMA20 (₹{ema20_5m:.2f}).")
        else:
            blocking.append(f"5m Close (₹{last_close:.2f}) is below 5m EMA20 (₹{ema20_5m:.2f}).")
        if rsi_5m is not None:
            if rsi_5m >= 52.0:
                supporting.append(f"5m RSI(14) momentum is positive at {rsi_5m:.1f}.")
            else:
                blocking.append(f"5m RSI(14) ({rsi_5m:.1f}) is below 52.")
        if mtf_agree:
            supporting.append("5m and 15m timeframes agree (BULLISH).")
        else:
            blocking.append(f"5m ({bias_5m}) and 15m ({bias_15m}) timeframes are not aligned bullishly.")
        vol_status = vol_ev.get("status")
        vol_ok = vol_status in ("CONFIRMED", "NEUTRAL")
        if vol_status == "UNAVAILABLE":
            blocking.append("Intraday 5m volume participation is unavailable.")
        elif vol_status == "WEAK":
            blocking.append("Intraday 5m volume participation is weak.")
        if higher_tf_regime == "DOWNTREND":
            warnings.append("Daily NIFTY 50 regime is DOWNTREND (counter-trend intraday risk).")

        if (
            mtf_agree
            and last_close > ema20_5m
            and (rsi_5m is None or rsi_5m >= 52.0)
            and vol_ok
            and higher_tf_regime != "DOWNTREND"
            and daily_lifecycle_state != "WEAKENING"
        ):
            decision_state = "ENTRY CONDITIONS MET"
            reason_codes.extend(["INTRADAY_MTF_ALIGNED", "LIVE_EQUITY_CANDLES_CONFIRMED"])
            explanation = (
                f"ENTRY CONDITIONS MET (INTRADAY · LIVE): {symbol} shows aligned 5m/15m bullish structure "
                f"above 5m EMA20 with live volume. Rule gates satisfied; not a profit guarantee."
            )
        elif daily_lifecycle_state == "WEAKENING":
            decision_state = "THESIS WEAKENING"
            reason_codes.append("DAILY_THESIS_WEAKENING")
            explanation = (
                f"THESIS WEAKENING (INTRADAY · LIVE): {symbol}'s daily structure is weakening; wait for stabilization."
            )
        elif last_close > ema20_5m and bias_5m == "BULLISH":
            decision_state = "SETUP DEVELOPING"
            reason_codes.append("INTRADAY_BULLISH_5M_AWAITING_MTF_OR_REGIME")
            upgrade_reqs.append("Wait for 5m/15m alignment and favorable higher-TF regime.")
            explanation = (
                f"SETUP DEVELOPING (INTRADAY · LIVE): {symbol} is holding above 5m EMA20, but "
                f"{blocking[0] if blocking else 'broader alignment is incomplete'}."
            )
        else:
            decision_state = "WAIT"
            reason_codes.append("INTRADAY_CONDITIONS_NOT_ALIGNED")
            upgrade_reqs.append("Wait for 5m close above 5m EMA20 with 5m/15m bullish agreement.")
            explanation = (
                f"WAIT (INTRADAY · LIVE): {symbol} intraday conditions are not aligned for entry yet."
            )

    return {
        "decision_state": decision_state,
        "horizon": "INTRADAY",
        "data_provenance": source_provenance if intraday_1m_bars else "UNAVAILABLE",
        "data_freshness": data_freshness if intraday_1m_bars else "UNAVAILABLE",
        "observed_at": latest_ts or "--",
        "closed_5m_bars": len(bars_5m),
        "closed_15m_bars": len(bars_15m),
        "reason_codes": reason_codes,
        "supporting_evidence": supporting,
        "blocking_conditions": blocking,
        "weakening_warnings": warnings,
        "missing_evidence": missing,
        "market_regime_context": regime_ctx,
        "next_upgrade_requirements": upgrade_reqs,
        "invalidation_conditions": inv_reqs,
        "next_candle_required": decision_state != "ENTRY CONDITIONS MET",
        "explanation": explanation,
        "stop_loss_reference": None,
        "target_reference": None,
        "calibrated_probability": None,
        "order_execution_enabled": False,
    }


def build_stock_decision_timing(
    *,
    symbol: str,
    lifecycle_assessment: Mapping[str, Any],
    intraday_1m_bars: Sequence[Mapping[str, Any]] = (),
    intraday_freshness: str = "UNAVAILABLE",
    in_trading_hours: bool = False,
    intraday_provenance: str = "UNAVAILABLE",
) -> Dict[str, Any]:
    """Combine Swing/EOD and Intraday timing assessments into a single stock-level decision payload."""
    ind = lifecycle_assessment.get("indicator_evidence") or {}
    lv = lifecycle_assessment.get("structural_levels") or {}
    swing = evaluate_swing_decision_timing(
        symbol=symbol,
        lifecycle_state=str(lifecycle_assessment.get("lifecycle_state") or "UNAVAILABLE"),
        market_regime=str(lifecycle_assessment.get("market_regime") or "UNAVAILABLE"),
        data_freshness=str(lifecycle_assessment.get("data_freshness") or "UNAVAILABLE"),
        session_date=lifecycle_assessment.get("session_date"),
        breakout_status=str(lifecycle_assessment.get("breakout_status") or "UNAVAILABLE"),
        last_price=_safe_float(lv.get("last_eod_close")),
        sma_20=_safe_float(lv.get("reference_20d_sma")),
        rs_20d=_safe_float(ind.get("rs_vs_nifty_20d_pct")),
        vol_ratio=_safe_float(ind.get("volume_ratio_vs_20d")),
        deliv_pct=_safe_float(ind.get("delivery_pct")),
        rsi_14=_safe_float(ind.get("rsi_14")),
        risk_flags=list(lifecycle_assessment.get("risk_flags") or []),
        supporting_evidence=list(lifecycle_assessment.get("supporting_evidence") or []),
        warning_conditions=list(lifecycle_assessment.get("warning_conditions") or []),
        missing_evidence=list(lifecycle_assessment.get("missing_evidence") or []),
        strengthening_conditions=list(lifecycle_assessment.get("strengthening_conditions") or []),
        invalidation_conditions=list(lifecycle_assessment.get("invalidation_conditions") or []),
    )
    intraday = evaluate_intraday_decision_timing(
        symbol=symbol,
        intraday_1m_bars=intraday_1m_bars,
        higher_tf_regime=str(lifecycle_assessment.get("market_regime") or "UNAVAILABLE"),
        daily_lifecycle_state=str(lifecycle_assessment.get("lifecycle_state") or "UNAVAILABLE"),
        data_freshness=intraday_freshness,
        in_trading_hours=in_trading_hours,
        source_provenance=intraday_provenance,
    )
    return {
        "primary_decision_state": swing["decision_state"],
        "primary_horizon": "SWING",
        "primary_explanation": swing["explanation"],
        "swing": swing,
        "intraday": intraday,
        "order_execution_enabled": False,
    }
