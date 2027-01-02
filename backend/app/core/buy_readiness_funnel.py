"""BUY Opportunity Readiness Funnel (Phase 2F).

Derives a mathematically reconciling, beginner-friendly funnel directly from
already-classified production equity recommendations (`classify_equity_candidate`)
without duplicating or modifying any BUY eligibility rules, thresholds, or weights.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
        return out if out == out else None
    except (TypeError, ValueError):
        return None


def _market_regime_explanation(market_regime: str) -> str:
    if market_regime == "UPTREND":
        return "The broader NIFTY 50 market is in an eligible upward trend (UPTREND)."
    if market_regime == "SIDEWAYS":
        return (
            "The market is not in an eligible upward trend. "
            "SIDEWAYS breakouts remain WATCH-only in production."
        )
    if market_regime == "DOWNTREND":
        return (
            "The market is not in an eligible upward trend. "
            "Counter-trend breakouts in a DOWNTREND are held as WATCH."
        )
    if market_regime == "TRANSITION":
        return (
            "The market is currently transitioning between regimes and is not yet "
            "an eligible upward trend."
        )
    if market_regime == "INSUFFICIENT_PIVOTS":
        return "Historical index data does not yet have enough confirmed pivots to determine a market trend."
    return "Market regime data is unavailable, so BUY eligibility is paused."


def build_buy_readiness_funnel(
    evaluated: Sequence[Mapping[str, Any]],
    *,
    market_regime: str,
    session_date: Optional[str],
    data_source: str = "PUBLIC_NSE_EOD",
    data_freshness: str = "HISTORICAL_EOD",
) -> Dict[str, Any]:
    """Build a strictly reconciling BUY readiness funnel from production-classified candidates.

    Every unique stock enters exactly one mutually exclusive outcome bucket following the
    real evaluation order in `classify_equity_candidate()`. Missing or insufficient data
    is never counted as a failed trading condition.
    """
    regime_norm = str(market_regime or "UNAVAILABLE").upper()
    market_gate_open = regime_norm == "UPTREND"

    # Deduplicate by (isin or symbol) to guarantee no stock is ever counted twice
    seen: set[str] = set()
    unique_items: List[Mapping[str, Any]] = []
    for item in evaluated:
        isin = str(item.get("isin") or "").strip().upper()
        sym = str(item.get("symbol") or "").strip().upper()
        key = isin or sym
        if not key or key in seen:
            continue
        seen.add(key)
        unique_items.append(item)

    universe_count = len(unique_items)

    # Mutually exclusive terminal buckets (sum == universe_count)
    missing_data_count = 0
    insufficient_history_count = 0
    risk_or_rejected_count = 0
    not_confirmed_breakout_count = 0
    missing_volume_count = 0
    failed_rs_or_volume_count = 0
    blocked_by_market_regime_count = 0
    final_buy_count = 0

    # Overlapping secondary diagnostics (NEVER summed as unique stocks)
    ov_missing_volume = 0
    ov_missing_delivery = 0
    ov_below_rs = 0
    ov_below_volume = 0
    ov_counter_trend_breakout = 0

    for item in unique_items:
        dec = str(item.get("decision") or "UNAVAILABLE").upper()
        breakout_status = str(item.get("breakout_status") or "UNAVAILABLE")
        risk_flags = list(item.get("risk_flags") or [])
        ind = item.get("indicator_evidence") or {}
        rs_20d = _safe_float(ind.get("rs_vs_nifty_20d_pct"))
        vol_ratio = _safe_float(ind.get("volume_ratio_vs_20d"))
        deliv_pct = _safe_float(ind.get("delivery_pct"))

        # Track overlapping secondary diagnostics across unique universe
        if vol_ratio is None:
            ov_missing_volume += 1
        elif vol_ratio < 1.2:
            ov_below_volume += 1
        if deliv_pct is None:
            ov_missing_delivery += 1
        if rs_20d is not None and rs_20d <= 0:
            ov_below_rs += 1
        if breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT" and not market_gate_open:
            ov_counter_trend_breakout += 1

        # Exact mutually exclusive classification following classify_equity_candidate() order
        if dec == "UNAVAILABLE":
            missing_data_count += 1
        elif dec == "INSUFFICIENT_HISTORY":
            insufficient_history_count += 1
        elif dec == "NO_TRADE":
            risk_or_rejected_count += 1
        elif breakout_status != "CONFIRMED_20D_HIGH_BREAKOUT" or len(risk_flags) > 0:
            not_confirmed_breakout_count += 1
        else:
            # Confirmed 20D breakout with zero risk flags
            if vol_ratio is None:
                missing_volume_count += 1
            elif (rs_20d is None or rs_20d <= 0) or vol_ratio < 1.2:
                failed_rs_or_volume_count += 1
            elif not market_gate_open:
                blocked_by_market_regime_count += 1
            elif dec == "BUY":
                final_buy_count += 1
            else:
                # Defensive reconciliation if a future rule holds a stock despite passing above gates
                failed_rs_or_volume_count += 1

    valid_data_count = universe_count - missing_data_count - insufficient_history_count
    passed_risk_count = valid_data_count - risk_or_rejected_count
    confirmed_breakout_count = passed_risk_count - not_confirmed_breakout_count
    stock_buy_ready_count = confirmed_breakout_count - missing_volume_count - failed_rs_or_volume_count

    reconciled_sum = (
        missing_data_count
        + insufficient_history_count
        + risk_or_rejected_count
        + not_confirmed_breakout_count
        + missing_volume_count
        + failed_rs_or_volume_count
        + blocked_by_market_regime_count
        + final_buy_count
    )

    if universe_count == 0 or data_freshness == "UNAVAILABLE":
        status = "UNAVAILABLE"
    elif final_buy_count > 0:
        status = "BUY_AVAILABLE"
    else:
        status = "NO_BUY_OPPORTUNITIES"

    # Primary plain-English answer to "Why are there no BUY opportunities?"
    if status == "UNAVAILABLE":
        primary_reason_code = "DATA_UNAVAILABLE"
        primary_explanation = (
            "No stocks could be evaluated because verified local NSE EOD data is unavailable."
        )
    elif final_buy_count > 0:
        primary_reason_code = "BUY_ELIGIBLE"
        primary_explanation = (
            f"{final_buy_count} stock(s) currently pass all market-wide and stock-level BUY conditions."
        )
    elif not market_gate_open:
        primary_reason_code = f"MARKET_REGIME_{regime_norm}"
        if stock_buy_ready_count > 0:
            primary_explanation = (
                f"The market is not in an eligible upward trend ({regime_norm}). "
                f"{stock_buy_ready_count} stock(s) passed stock-level breakout, relative-strength, "
                f"and volume checks, but stock-level eligibility does not override the market-wide UPTREND gate."
            )
        else:
            primary_explanation = (
                f"The market is not in an eligible upward trend ({regime_norm}), "
                "and no evaluated stock currently passes all remaining stock-level BUY checks."
            )
    else:
        # UPTREND with zero BUY opportunities — highlight largest stock-level blocker
        candidates_blockers = [
            ("MISSING_VOLUME_EVIDENCE", missing_volume_count, "Required volume evidence is missing for confirmed breakout candidates."),
            ("SUPPORTING_EVIDENCE_NOT_MET", failed_rs_or_volume_count, "Breakout candidates did not meet relative-strength (>0%) and volume (>=1.2x) checks."),
            ("NO_CONFIRMED_BREAKOUT", not_confirmed_breakout_count, "No qualifying stock has confirmed a 20D high breakout."),
            ("RISK_OR_REJECTED", risk_or_rejected_count, "Evaluated stocks failed existing risk or quality checks."),
            ("INSUFFICIENT_HISTORY", insufficient_history_count, "Historical data is insufficient to evaluate the required 20D conditions."),
        ]
        candidates_blockers.sort(key=lambda x: -x[1])
        primary_reason_code, _, primary_explanation = candidates_blockers[0]

    stages: List[Dict[str, Any]] = [
        {
            "stage_id": "eligible_universe",
            "label": "Eligible Evaluated Universe",
            "scope": "UNIVERSE",
            "entering_count": universe_count,
            "passed_count": universe_count,
            "blocked_count": 0,
            "missing_or_insufficient_count": 0,
            "denominator": universe_count,
            "reason_code": "EVALUATED_UNIVERSE",
            "explanation": "Unique NSE equities evaluated from the active research archive.",
        },
        {
            "stage_id": "valid_historical_data",
            "label": "Valid Historical Data (20D)",
            "scope": "DATA_QUALITY",
            "entering_count": universe_count,
            "passed_count": valid_data_count,
            "blocked_count": 0,
            "missing_or_insufficient_count": missing_data_count + insufficient_history_count,
            "missing_data_count": missing_data_count,
            "insufficient_history_count": insufficient_history_count,
            "denominator": universe_count,
            "reason_code": "DATA_SUFFICIENCY_GATE",
            "explanation": (
                "Stocks with valid EOD price and at least 20 sessions of history. "
                "Missing or insufficient data is NOT counted as a failed trading condition."
            ),
        },
        {
            "stage_id": "risk_and_quality_checks",
            "label": "Risk & Quality Checks",
            "scope": "STOCK_LEVEL",
            "entering_count": valid_data_count,
            "passed_count": passed_risk_count,
            "blocked_count": risk_or_rejected_count,
            "missing_or_insufficient_count": 0,
            "denominator": valid_data_count,
            "reason_code": "RISK_OR_REJECTED",
            "explanation": "Stocks passing existing liquidity, OHLCV integrity, discontinuity, and failure-risk checks.",
        },
        {
            "stage_id": "breakout_confirmation",
            "label": "20D Breakout Confirmation",
            "scope": "STOCK_LEVEL",
            "entering_count": passed_risk_count,
            "passed_count": confirmed_breakout_count,
            "blocked_count": not_confirmed_breakout_count,
            "missing_or_insufficient_count": 0,
            "denominator": passed_risk_count,
            "reason_code": "CONFIRMED_20D_HIGH_BREAKOUT",
            "explanation": "Stocks that have confirmed a close above their prior 20-day high with zero risk flags.",
        },
        {
            "stage_id": "supporting_evidence",
            "label": "Supporting Evidence (RS & Volume)",
            "scope": "STOCK_LEVEL",
            "entering_count": confirmed_breakout_count,
            "passed_count": stock_buy_ready_count,
            "blocked_count": failed_rs_or_volume_count,
            "missing_or_insufficient_count": missing_volume_count,
            "denominator": confirmed_breakout_count,
            "reason_code": "RS_AND_VOLUME_CONFIRMATION",
            "explanation": (
                "Confirmed breakouts with positive 20D relative strength vs NIFTY 50 and volume >= 1.2x. "
                "Missing volume evidence is tracked separately from failed volume checks."
            ),
        },
        {
            "stage_id": "market_regime_gate",
            "label": "Market Regime Gate (UPTREND Only)",
            "scope": "MARKET_WIDE",
            "entering_count": stock_buy_ready_count,
            "passed_count": final_buy_count,
            "blocked_count": blocked_by_market_regime_count,
            "missing_or_insufficient_count": 0,
            "denominator": stock_buy_ready_count,
            "reason_code": f"MARKET_REGIME_{regime_norm}",
            "explanation": _market_regime_explanation(regime_norm),
        },
    ]

    return {
        "status": status,
        "session_date": session_date,
        "data_source": data_source,
        "data_freshness": data_freshness,
        "market_regime": regime_norm,
        "market_gate_open": market_gate_open,
        "market_gate_explanation": _market_regime_explanation(regime_norm),
        "primary_reason_code": primary_reason_code,
        "primary_explanation": primary_explanation,
        "universe_count": universe_count,
        "stock_buy_ready_count": stock_buy_ready_count,
        "final_buy_count": final_buy_count,
        "reconciliation_check": {
            "mutually_exclusive_sum": reconciled_sum,
            "universe_count": universe_count,
            "is_reconciled": reconciled_sum == universe_count,
        },
        "stages": stages,
        "overlapping_secondary_diagnostics": {
            "label": "OVERLAPPING_DIAGNOSTICS_DO_NOT_SUM",
            "note": "Individual stocks may appear in multiple rows below; do not sum these counts.",
            "missing_volume_evidence": ov_missing_volume,
            "missing_delivery_evidence": ov_missing_delivery,
            "non_positive_rs_20d": ov_below_rs,
            "volume_below_1_2x": ov_below_volume,
            "counter_trend_confirmed_breakouts": ov_counter_trend_breakout,
        },
        "order_execution_enabled": False,
    }
