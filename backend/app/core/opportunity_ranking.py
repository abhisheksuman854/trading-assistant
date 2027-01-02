"""Unified, deterministic Opportunity Ranking & Best Trade Selection model.

Prioritises NSE equity opportunities for research attention while strictly
separating relative ranking from entry eligibility, risk classification,
and order execution (order_execution_enabled=False).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.app.core.equity_recommendations import _safe_float
from backend.app.core.market_scanner import DEFAULT_BREAKOUT_LOOKBACK, _load_nse_eod_dataset

PRIORITY_GROUPS = (
    "Top Opportunities",
    "Developing Opportunities",
    "Watch Carefully",
    "Avoid / Invalidated",
    "Insufficient Data",
)

_GROUP_ORDER = {g: i for i, g in enumerate(PRIORITY_GROUPS)}


def _classify_priority_group(
    *,
    lifecycle_state: str,
    decision_state: str,
    progression_state: str,
    data_freshness: str,
    risk_flags: Sequence[str],
) -> str:
    """Assign beginner-friendly priority group without weakening entry gates."""
    if (
        lifecycle_state in ("INSUFFICIENT_DATA", "UNAVAILABLE")
        or decision_state == "INSUFFICIENT DATA"
        or data_freshness in ("UNAVAILABLE", "STALE")
    ):
        return "Insufficient Data"
    if lifecycle_state == "INVALIDATED" or decision_state == "THESIS INVALIDATED":
        return "Avoid / Invalidated"
    if (
        decision_state == "ENTRY CONDITIONS MET"
        and lifecycle_state == "CONFIRMED"
        and len(risk_flags) == 0
    ):
        return "Top Opportunities"
    if (
        lifecycle_state == "WEAKENING"
        or decision_state == "THESIS WEAKENING"
        or progression_state == "DETERIORATING"
        or "LOW_LIQUIDITY" in risk_flags
    ):
        return "Watch Carefully"
    return "Developing Opportunities"


def score_opportunity(
    assessment: Mapping[str, Any],
) -> Dict[str, Any]:
    """Deterministically score a single equity assessment (0-100 priority scale, never a probability)."""
    symbol = str(assessment.get("symbol") or "UNKNOWN")
    lifecycle_state = str(assessment.get("lifecycle_state") or "UNAVAILABLE")
    freshness = str(assessment.get("data_freshness") or "UNAVAILABLE")
    breakout_status = str(assessment.get("breakout_status") or "UNAVAILABLE")
    market_regime = str(assessment.get("market_regime") or "UNAVAILABLE")
    risk_flags = list(assessment.get("risk_flags") or [])
    missing = list(assessment.get("missing_evidence") or [])

    dt = assessment.get("decision_timing") or {}
    swing_dt = dt.get("swing") or {}
    decision_state = str(
        swing_dt.get("decision_state")
        or dt.get("primary_decision_state")
        or "WAIT"
    )
    sp = assessment.get("setup_progression") or {}
    progression_state = str(sp.get("progression_state") or "UNCHANGED")

    ind = assessment.get("indicator_evidence") or {}
    lv = assessment.get("structural_levels") or {}
    last_close = _safe_float(lv.get("last_eod_close") or ind.get("last_close"))
    sma_20 = _safe_float(lv.get("reference_20d_sma") or ind.get("sma_20"))
    rs_20d = _safe_float(ind.get("rs_vs_nifty_20d_pct"))
    vol_ratio = _safe_float(ind.get("volume_ratio_vs_20d"))
    rsi_14 = _safe_float(ind.get("rsi_14"))
    turnover_cr = _safe_float(ind.get("turnover_cr"))
    delivery_pct = _safe_float(ind.get("delivery_pct"))
    if delivery_pct is not None:
        delivery_status = "AVAILABLE"
    elif lifecycle_state == "INSUFFICIENT_DATA" or "INSUFFICIENT_HISTORY" in str(assessment.get("decision") or ""):
        delivery_status = "INSUFFICIENT_HISTORY"
    else:
        delivery_status = "UNAVAILABLE"

    priority_group = _classify_priority_group(
        lifecycle_state=lifecycle_state,
        decision_state=decision_state,
        progression_state=progression_state,
        data_freshness=freshness,
        risk_flags=risk_flags,
    )

    # 1. Lifecycle & Timing (25%)
    if decision_state == "ENTRY CONDITIONS MET" and lifecycle_state == "CONFIRMED":
        f_lifecycle = 100.0
    elif lifecycle_state == "DEVELOPING" and decision_state == "SETUP DEVELOPING":
        f_lifecycle = 70.0
    elif lifecycle_state == "DEVELOPING":
        f_lifecycle = 50.0
    elif lifecycle_state == "WEAKENING":
        f_lifecycle = 25.0
    elif lifecycle_state == "INVALIDATED":
        f_lifecycle = 5.0
    else:
        f_lifecycle = 0.0

    # 2. Setup Progression (15%)
    f_prog = {
        "IMPROVING": 100.0,
        "UNCHANGED": 55.0,
        "DETERIORATING": 20.0,
        "INVALIDATED": 0.0,
        "INSUFFICIENT_EVIDENCE": 0.0,
    }.get(progression_state, 0.0)

    # 3. Price Structure & Breakout Quality (15%)
    above_sma = last_close is not None and sma_20 is not None and last_close > sma_20
    if last_close is None or last_close <= 0:
        f_price = 0.0
    elif breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT":
        f_price = 100.0
    elif breakout_status in ("APPROACHING_BREAKOUT", "APPROACHING_20D_HIGH", "EARLY_STRENGTH"):
        f_price = 75.0 if above_sma else 50.0
    elif above_sma:
        f_price = 45.0
    else:
        f_price = 10.0

    # 4. Relative Strength vs NIFTY 50 (15%) — missing stays 0
    f_rs = (
        round(min(100.0, max(0.0, 50.0 + rs_20d * 2.5)), 2)
        if rs_20d is not None
        else 0.0
    )

    # 5. Volume Participation (10%) — missing stays 0
    f_vol = (
        round(min(100.0, max(0.0, vol_ratio * 50.0)), 2)
        if vol_ratio is not None
        else 0.0
    )

    # 6. Momentum RSI(14) (5%) — missing stays 0
    f_rsi = (
        round(min(100.0, max(0.0, (rsi_14 - 30.0) * 2.5)), 2)
        if rsi_14 is not None
        else 0.0
    )

    # 7. Market Regime Alignment (10%) — aligned to canonical classify_nifty_pivot_regime() labels
    f_regime = {
        "UPTREND": 100.0,
        "SIDEWAYS": 60.0,
        "DOWNTREND": 20.0,
        "TRANSITION": 0.0,
        "INSUFFICIENT_PIVOTS": 0.0,
        "UNAVAILABLE": 0.0,
    }.get(market_regime, 0.0)

    # 8. Liquidity & Risk Penalty (5%)
    f_liq = (
        round(min(100.0, max(0.0, turnover_cr * 4.0)), 2)
        if turnover_cr is not None and turnover_cr > 0
        else 0.0
    )

    raw_score = (
        0.25 * f_lifecycle
        + 0.15 * f_prog
        + 0.15 * f_price
        + 0.15 * f_rs
        + 0.10 * f_vol
        + 0.05 * f_rsi
        + 0.10 * f_regime
        + 0.05 * f_liq
    )
    risk_penalty = min(45.0, len(risk_flags) * 15.0)
    if priority_group == "Insufficient Data":
        ranking_score = 0.0
    else:
        ranking_score = round(max(0.0, min(100.0, raw_score - risk_penalty)), 2)

    risk_summary = (
        ", ".join(risk_flags)
        if risk_flags
        else ("No major risk flags" if priority_group != "Insufficient Data" else "Insufficient data")
    )

    if priority_group == "Top Opportunities":
        rank_expl = (
            f"Top Opportunity (Score {ranking_score}/100): {symbol} meets all entry gates ({decision_state}) "
            f"with {progression_state.lower()} progression."
        )
    elif priority_group == "Developing Opportunities":
        rank_expl = (
            f"Developing Opportunity (Score {ranking_score}/100): {symbol} is {progression_state.lower()} "
            f"and deserves monitoring, but entry readiness remains {decision_state}."
        )
    elif priority_group == "Watch Carefully":
        rank_expl = (
            f"Watch Carefully (Score {ranking_score}/100): {symbol} shows caution signals "
            f"({risk_summary if risk_flags else progression_state}) — decision is {decision_state}."
        )
    elif priority_group == "Avoid / Invalidated":
        rank_expl = (
            f"Avoid / Invalidated (Score {ranking_score}/100): {symbol} has failed structural rules "
            f"({decision_state}) and should be avoided."
        )
    else:
        rank_expl = (
            f"Insufficient Data (Score 0/100): {symbol} lacks reliable or fresh evidence ({freshness})."
        )

    if delivery_status == "AVAILABLE" and delivery_pct is not None:
        rank_expl = f"{rank_expl} Delivery participation: {delivery_pct:.1f}% (AVAILABLE)."
    elif delivery_status == "INSUFFICIENT_HISTORY":
        rank_expl = f"{rank_expl} Delivery participation: INSUFFICIENT_HISTORY."
    else:
        rank_expl = f"{rank_expl} Delivery participation: UNAVAILABLE."

    return {
        "priority_group": priority_group,
        "ranking_score": ranking_score,
        "score_scale_note": "0-100 relative research priority score (not a probability of profit).",
        "ranking_explanation": rank_expl,
        "entry_readiness": decision_state,
        "setup_progression": progression_state,
        "lifecycle_state": lifecycle_state,
        "risk_summary": risk_summary,
        "missing_evidence": missing,
        "data_provenance": str(assessment.get("data_source") or "PUBLIC_NSE_EOD"),
        "data_freshness": freshness,
        "delivery_quality": {
            "delivery_pct": delivery_pct,
            "status": delivery_status,
        },
        "factor_breakdown": {
            "lifecycle_and_timing": f_lifecycle,
            "setup_progression": f_prog,
            "price_and_breakout": f_price,
            "relative_strength": f_rs,
            "volume_participation": f_vol,
            "rsi_momentum": f_rsi,
            "market_regime": f_regime,
            "liquidity": f_liq,
            "risk_penalty": risk_penalty,
            "delivery_pct": delivery_pct,
            "delivery_status": delivery_status,
        },
        "calibrated_probability": None,
        "stop_loss_reference": None,
        "target_reference": None,
        "order_execution_enabled": False,
    }


def rank_opportunity_assessments(
    assessments: List[Dict[str, Any]],
    *,
    market_regime: str = "UNAVAILABLE",
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Score, sort deterministically, assign 1-based global ranks, and build ranking summary."""
    for item in assessments:
        item["opportunity_ranking"] = score_opportunity(item)

    assessments.sort(
        key=lambda a: (
            _GROUP_ORDER.get(a["opportunity_ranking"]["priority_group"], 9),
            -float(a["opportunity_ranking"]["ranking_score"]),
            str(a.get("symbol") or ""),
            str(a.get("isin") or ""),
        )
    )

    priority_counts = {g: 0 for g in PRIORITY_GROUPS}
    for idx, item in enumerate(assessments, start=1):
        item["opportunity_ranking"]["rank"] = idx
        pg = item["opportunity_ranking"]["priority_group"]
        priority_counts[pg] = priority_counts.get(pg, 0) + 1

    suitable_count = priority_counts["Top Opportunities"]
    if suitable_count == 0:
        suitability_banner = (
            f"NO SUITABLE OPPORTUNITIES CURRENTLY: 0 stocks satisfy all entry confirmation gates "
            f"(broader NIFTY 50 regime is {market_regime}). Highest-ranked developing setups are "
            "prioritised below for research monitoring only."
        )
    else:
        suitability_banner = (
            f"{suitable_count} stock(s) currently satisfy all entry confirmation gates under {market_regime} regime."
        )

    summary = {
        "priority_counts": priority_counts,
        "suitable_opportunities_count": suitable_count,
        "has_suitable_opportunities": suitable_count > 0,
        "suitability_banner": suitability_banner,
        "score_scale_note": "0-100 relative priority score only; never a probability of profit or order instruction.",
        "order_execution_enabled": False,
    }
    return assessments, summary


def validate_historical_ranking(
    data_root: Path,
    *,
    holding_sessions: int = 5,
    round_trip_cost_bps: float = 20.0,
    max_symbols_per_session: int = 40,
) -> Dict[str, Any]:
    """Causally evaluate whether higher-ranked groups outperform lower-ranked groups without look-ahead."""
    loaded = _load_nse_eod_dataset(data_root)
    sessions = loaded.get("session_dates") or []
    bars_by_isin = loaded.get("bars_by_isin_date") or {}
    min_needed = DEFAULT_BREAKOUT_LOOKBACK + holding_sessions + 2
    if len(sessions) < min_needed:
        return {
            "status": "INSUFFICIENT_HISTORY",
            "reason": f"Need >= {min_needed} sessions for causal ranking validation; found {len(sessions)}.",
            "session_count": len(sessions),
            "sample_size_warning": "Insufficient history for causal ranking validation.",
        }

    from backend.app.core.decision_timing import build_stock_decision_timing
    from backend.app.core.market_scanner import evaluate_market_scan
    from backend.app.core.opportunity_lifecycle import _compute_trailing_context, assess_opportunity_lifecycle
    from backend.app.core.setup_progression import _compute_prior_session_snapshot, evaluate_setup_progression

    start_idx = DEFAULT_BREAKOUT_LOOKBACK + 1
    end_idx = len(sessions) - holding_sessions - 1

    top_returns: List[float] = []
    lower_returns: List[float] = []
    by_regime: Dict[str, Dict[str, List[float]]] = {}
    unresolved = 0

    for idx in range(start_idx, end_idx):
        t_date = sessions[idx]
        entry_date = sessions[idx + 1]
        exit_date = sessions[idx + holding_sessions]

        scan_t = evaluate_market_scan(
            session_date=t_date,
            session_dates=sessions[: idx + 1],
            bars_by_isin_date=bars_by_isin,
            indices_by_name_date=loaded["indices_by_name_date"],
            delivery_records=loaded["delivery_records"],
            limit=max_symbols_per_session,
            offset=0,
            include_rejected=False,
        )
        regime_t = str(((scan_t.get("market_overview") or {}).get("regime") or {}).get("regime") or "UNAVAILABLE")
        pool_t = list(scan_t.get("candidates") or []) + list(scan_t.get("early_strength_candidates") or [])
        ranked_t: List[Dict[str, Any]] = []
        for cand in pool_t[:max_symbols_per_session]:
            isin = str(cand.get("isin") or "")
            sym = str(cand.get("symbol") or "")
            if not isin or isin not in bars_by_isin:
                continue
            ctx_t = _compute_trailing_context(
                bars_by_isin[isin], t_date,
                prior_20d_high=_safe_float(cand.get("prior_20d_closing_high")),
                sma_20=_safe_float(cand.get("sma_20")),
            )
            lc_t = assess_opportunity_lifecycle(cand, market_regime=regime_t, freshness_status="HISTORICAL_EOD", trailing_context=ctx_t)
            dt_t = build_stock_decision_timing(symbol=sym, lifecycle_assessment=lc_t)
            snap_t = _compute_prior_session_snapshot(bars_by_isin[isin], t_date)
            sp_t = evaluate_setup_progression(symbol=sym, lifecycle_assessment=lc_t, decision_timing=dt_t, prior_snapshot=snap_t)
            lc_t["decision_timing"] = dt_t
            lc_t["setup_progression"] = sp_t
            ranked_t.append(lc_t)

        if not ranked_t:
            continue
        ranked_t, _ = rank_opportunity_assessments(ranked_t, market_regime=regime_t)
        cutoff = max(1, len(ranked_t) // 4)
        cost_pct = round_trip_cost_bps / 100.0
        reg_bucket = by_regime.setdefault(regime_t, {"top": [], "lower": []})

        for i, item in enumerate(ranked_t):
            isin = str(item.get("isin") or "")
            b_entry = bars_by_isin[isin].get(entry_date)
            b_exit = bars_by_isin[isin].get(exit_date)
            o_px = _safe_float(b_entry.get("open")) if b_entry else None
            c_px = _safe_float(b_exit.get("close")) if b_exit else None
            if o_px is None or c_px is None or o_px <= 0:
                unresolved += 1
                continue
            net_ret = ((c_px - o_px) / o_px) * 100.0 - cost_pct
            if i < cutoff:
                top_returns.append(net_ret)
                reg_bucket["top"].append(net_ret)
            else:
                lower_returns.append(net_ret)
                reg_bucket["lower"].append(net_ret)

    def _stats(rets: List[float]) -> Dict[str, Any]:
        if not rets:
            return {"count": 0, "win_rate_pct": None, "avg_net_return_pct": None}
        wins = sum(1 for r in rets if r > 0)
        return {
            "count": len(rets),
            "win_rate_pct": round((wins / len(rets)) * 100.0, 2),
            "avg_net_return_pct": round(sum(rets) / len(rets), 4),
        }

    return {
        "status": "AVAILABLE",
        "session_count": len(sessions),
        "holding_sessions": holding_sessions,
        "round_trip_cost_bps": round_trip_cost_bps,
        "unresolved_observations": unresolved,
        "top_quartile_ranked": _stats(top_returns),
        "lower_three_quartiles": _stats(lower_returns),
        "by_market_regime": {
            reg: {"top_quartile": _stats(vals["top"]), "lower": _stats(vals["lower"])}
            for reg, vals in sorted(by_regime.items())
        },
        "sample_size_warning": (
            f"Descriptive causal check across {len(sessions)} sessions only; insufficient for predictive claims."
        ),
        "order_execution_enabled": False,
    }
