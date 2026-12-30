"""Deterministic, strictly causal Setup Progression & Entry Readiness model.

Evaluates whether an equity setup is IMPROVING, UNCHANGED, DETERIORATING,
INVALIDATED, or has INSUFFICIENT_EVIDENCE across completed daily sessions
(<= session_date), without look-ahead leakage or fabricated prices/probabilities.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from backend.app.core.breakout_intelligence import DEFAULT_DISCONTINUITY_PCT
from backend.app.core.equity_recommendations import _safe_float
from backend.app.core.market_scanner import DEFAULT_BREAKOUT_LOOKBACK, _load_nse_eod_dataset
from backend.app.core.technicals import calculate_rsi, calculate_sma

PROGRESSION_STATES = (
    "IMPROVING",
    "UNCHANGED",
    "DETERIORATING",
    "INVALIDATED",
    "INSUFFICIENT_EVIDENCE",
)


def _compute_prior_session_snapshot(
    bars_for_isin: Optional[Mapping[str, Mapping[str, Any]]],
    session_date: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Compute strictly causal t-1 completed-session metrics (<= prior_date < session_date)."""
    if not bars_for_isin or not session_date:
        return None
    ordered_dates = sorted(d for d in bars_for_isin.keys() if d <= session_date)
    if len(ordered_dates) < DEFAULT_BREAKOUT_LOOKBACK + 1:
        return None

    closes = []
    vols = []
    for d in ordered_dates:
        b = bars_for_isin[d]
        c = _safe_float(b.get("close"))
        v = _safe_float(b.get("volume"))
        if c is None or c <= 0 or v is None or v < 0:
            return None
        closes.append(c)
        vols.append(v)

    # Check CA discontinuity in recent window
    for i in range(max(1, len(closes) - 25), len(closes)):
        if closes[i - 1] > 0 and abs(closes[i] / closes[i - 1] - 1.0) * 100.0 >= DEFAULT_DISCONTINUITY_PCT:
            return None

    # t (latest) and t-1 (previous completed session)
    curr_close = closes[-1]
    prev_close = closes[-2]
    sma20_series = calculate_sma(closes, 20, round_output=False)
    curr_sma20 = sma20_series[-1] if sma20_series else None
    prev_sma20 = sma20_series[-2] if len(sma20_series) >= 2 else None

    # Prior 20D closing high for t and for t-1 (strictly causal)
    curr_prior_20d_high = max(closes[-21:-1]) if len(closes) >= 21 else None
    prev_prior_20d_high = max(closes[-22:-2]) if len(closes) >= 22 else None

    curr_dist_pct = (
        round(((curr_close - curr_prior_20d_high) / curr_prior_20d_high) * 100.0, 2)
        if curr_prior_20d_high and curr_prior_20d_high > 0
        else None
    )
    prev_dist_pct = (
        round(((prev_close - prev_prior_20d_high) / prev_prior_20d_high) * 100.0, 2)
        if prev_prior_20d_high and prev_prior_20d_high > 0
        else None
    )

    rsi_series = calculate_rsi(closes, 14) if len(closes) >= 16 else []
    curr_rsi = rsi_series[-1] if rsi_series else None
    prev_rsi = rsi_series[-2] if len(rsi_series) >= 2 else None

    curr_vol_avg = sum(vols[-21:-1]) / 20.0 if len(vols) >= 21 else None
    prev_vol_avg = sum(vols[-22:-2]) / 20.0 if len(vols) >= 22 else None
    curr_vol_ratio = round(vols[-1] / curr_vol_avg, 2) if (curr_vol_avg and curr_vol_avg > 0) else None
    prev_vol_ratio = round(vols[-2] / prev_vol_avg, 2) if (prev_vol_avg and prev_vol_avg > 0) else None

    return {
        "curr_close": curr_close,
        "prev_close": prev_close,
        "curr_above_sma20": (curr_sma20 is not None and curr_close > curr_sma20),
        "prev_above_sma20": (prev_sma20 is not None and prev_close > prev_sma20),
        "curr_dist_20d_high_pct": curr_dist_pct,
        "prev_dist_20d_high_pct": prev_dist_pct,
        "curr_rsi_14": round(curr_rsi, 2) if curr_rsi is not None else None,
        "prev_rsi_14": round(prev_rsi, 2) if prev_rsi is not None else None,
        "curr_vol_ratio": curr_vol_ratio,
        "prev_vol_ratio": prev_vol_ratio,
    }


def evaluate_setup_progression(
    *,
    symbol: str,
    lifecycle_assessment: Mapping[str, Any],
    decision_timing: Optional[Mapping[str, Any]] = None,
    prior_snapshot: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Deterministically classify completed-session setup progression and entry readiness."""
    lc_state = str(lifecycle_assessment.get("lifecycle_state") or "UNAVAILABLE")
    freshness = str(lifecycle_assessment.get("data_freshness") or "UNAVAILABLE")
    session_date = lifecycle_assessment.get("session_date") or "--"
    breakout_status = str(lifecycle_assessment.get("breakout_status") or "UNAVAILABLE")
    market_regime = str(lifecycle_assessment.get("market_regime") or "UNAVAILABLE")
    risk_flags = list(lifecycle_assessment.get("risk_flags") or [])

    swing_dt = (decision_timing or {}).get("swing") or {}
    decision_state = str(
        swing_dt.get("decision_state")
        or (decision_timing or {}).get("primary_decision_state")
        or "WAIT"
    )
    satisfied = list(lifecycle_assessment.get("supporting_evidence") or [])
    required = list(
        swing_dt.get("next_upgrade_requirements")
        or lifecycle_assessment.get("strengthening_conditions")
        or []
    )
    blocking = list(swing_dt.get("blocking_conditions") or [])
    invalidation_triggers = list(
        swing_dt.get("invalidation_conditions")
        or lifecycle_assessment.get("invalidation_conditions")
        or []
    )

    improving_signals: List[str] = []
    deteriorating_signals: List[str] = []

    # 1. INSUFFICIENT_EVIDENCE
    if (
        lc_state in ("INSUFFICIENT_DATA", "UNAVAILABLE")
        or freshness in ("UNAVAILABLE", "STALE")
        or prior_snapshot is None
    ):
        prog_state = "INSUFFICIENT_EVIDENCE"
        reason_codes = ["INSUFFICIENT_COMPLETED_SESSIONS_FOR_PROGRESSION"]
        explanation = (
            f"INSUFFICIENT EVIDENCE ({freshness} · {session_date}): {symbol} lacks enough clean completed "
            "daily sessions to compare progression reliably."
        )
    # 2. INVALIDATED
    elif lc_state == "INVALIDATED" or decision_state == "THESIS INVALIDATED":
        prog_state = "INVALIDATED"
        reason_codes = ["STRUCTURAL_THESIS_INVALIDATED"]
        deteriorating_signals.append("Setup failed structural 20-day support / relative-strength checks.")
        explanation = (
            f"INVALIDATED ({freshness} · {session_date}): {symbol}'s setup has failed its structural rules "
            "and is unsuitable for entry."
        )
    else:
        # Compare t vs t-1 completed sessions
        curr_above = bool(prior_snapshot.get("curr_above_sma20"))
        prev_above = bool(prior_snapshot.get("prev_above_sma20"))
        curr_dist = _safe_float(prior_snapshot.get("curr_dist_20d_high_pct"))
        prev_dist = _safe_float(prior_snapshot.get("prev_dist_20d_high_pct"))
        curr_rsi = _safe_float(prior_snapshot.get("curr_rsi_14"))
        prev_rsi = _safe_float(prior_snapshot.get("prev_rsi_14"))
        curr_vol = _safe_float(prior_snapshot.get("curr_vol_ratio"))
        prev_vol = _safe_float(prior_snapshot.get("prev_vol_ratio"))

        if curr_above and not prev_above:
            improving_signals.append("Reclaimed the 20-day average on the latest completed close.")
        elif not curr_above and prev_above:
            deteriorating_signals.append("Slipped below the 20-day average on the latest completed close.")

        if curr_dist is not None and prev_dist is not None:
            if curr_dist >= prev_dist + 0.75:
                improving_signals.append(
                    f"Moved closer to/above the 20-day high ({prev_dist:+.2f}% -> {curr_dist:+.2f}%)."
                )
            elif curr_dist <= prev_dist - 1.0:
                deteriorating_signals.append(
                    f"Pulled back further from the 20-day high ({prev_dist:+.2f}% -> {curr_dist:+.2f}%)."
                )

        if curr_rsi is not None and prev_rsi is not None:
            if curr_rsi >= prev_rsi + 2.0:
                improving_signals.append(f"14-day RSI momentum strengthened ({prev_rsi:.1f} -> {curr_rsi:.1f}).")
            elif curr_rsi <= prev_rsi - 2.5:
                deteriorating_signals.append(f"14-day RSI momentum softened ({prev_rsi:.1f} -> {curr_rsi:.1f}).")

        if curr_vol is not None and prev_vol is not None:
            if curr_vol >= 1.2 and curr_vol > prev_vol + 0.2:
                improving_signals.append(f"Volume participation expanded ({prev_vol:.2f}x -> {curr_vol:.2f}x).")
            elif prev_vol >= 1.2 and curr_vol < 0.85:
                deteriorating_signals.append(f"Volume participation faded ({prev_vol:.2f}x -> {curr_vol:.2f}x).")

        if lc_state == "WEAKENING" or decision_state == "THESIS WEAKENING":
            prog_state = "DETERIORATING"
            reason_codes = ["SETUP_WEAKENING_DETECTED"]
            explanation = (
                f"DETERIORATING ({freshness} · {session_date}): {symbol} is weakening "
                f"({deteriorating_signals[0] if deteriorating_signals else 'momentum/breakout softened'}). "
                f"Current decision: {decision_state}."
            )
        elif len(deteriorating_signals) >= 2 or (len(deteriorating_signals) >= 1 and len(improving_signals) == 0):
            prog_state = "DETERIORATING"
            reason_codes = ["MULTI_SESSION_SOFTENING"]
            explanation = (
                f"DETERIORATING ({freshness} · {session_date}): {symbol} softened vs the prior completed session "
                f"({deteriorating_signals[0]}). Current decision: {decision_state}."
            )
        elif len(improving_signals) >= 2 and len(deteriorating_signals) == 0:
            # Never promote on a single isolated improving indicator (requires >= 2)
            prog_state = "IMPROVING"
            reason_codes = ["MULTI_DIMENSION_PROGRESSION_IMPROVING"]
            explanation = (
                f"IMPROVING ({freshness} · {session_date}): {symbol} strengthened across {len(improving_signals)} "
                f"checks ({improving_signals[0]}), though decision remains {decision_state} until all gates pass."
            )
        else:
            prog_state = "UNCHANGED"
            reason_codes = (
                ["SINGLE_INDICATOR_INSUFFICIENT_FOR_PROMOTION"]
                if len(improving_signals) == 1
                else ["NO_MATERIAL_SESSION_CHANGE"]
            )
            note = (
                f"Only 1 indicator improved ({improving_signals[0]}), which is not enough to mark the setup improving."
                if len(improving_signals) == 1
                else "No material shift in price structure, volume, or momentum vs the prior completed session."
            )
            explanation = (
                f"UNCHANGED ({freshness} · {session_date}): {symbol} — {note} Current decision: {decision_state}."
            )

    return {
        "progression_state": prog_state,
        "decision_state": decision_state,
        "horizon": "SWING",
        "data_freshness": freshness,
        "session_date": session_date,
        "distance_to_20d_high_pct": prior_snapshot.get("curr_dist_20d_high_pct") if prior_snapshot else None,
        "reason_codes": reason_codes,
        "improving_signals": improving_signals,
        "deteriorating_signals": deteriorating_signals,
        "satisfied_evidence": satisfied,
        "required_evidence": required,
        "blocking_risks": blocking,
        "invalidation_triggers": invalidation_triggers,
        "market_regime": market_regime,
        "risk_flags": risk_flags,
        "explanation": explanation,
        "stop_loss_reference": None,
        "target_reference": None,
        "calibrated_probability": None,
        "order_execution_enabled": False,
    }


def validate_historical_setup_progression(
    data_root: Path,
    *,
    lookahead_sessions: int = 5,
    max_symbols_per_session: int = 40,
) -> Dict[str, Any]:
    """Chronologically validate causal progression transitions without look-ahead bias."""
    loaded = _load_nse_eod_dataset(data_root)
    sessions = loaded.get("session_dates") or []
    bars_by_isin = loaded.get("bars_by_isin_date") or {}
    min_needed = DEFAULT_BREAKOUT_LOOKBACK + lookahead_sessions + 2
    if len(sessions) < min_needed:
        return {
            "status": "INSUFFICIENT_HISTORY",
            "reason": f"Need >= {min_needed} sessions for causal progression validation; found {len(sessions)}.",
            "session_count": len(sessions),
            "sample_size_warning": "Insufficient history for causal progression validation.",
        }

    # Evaluate at strictly causal checkpoints (t) and inspect t + lookahead_sessions outcome
    from backend.app.core.market_scanner import evaluate_market_scan
    from backend.app.core.opportunity_lifecycle import _compute_trailing_context, assess_opportunity_lifecycle

    start_idx = DEFAULT_BREAKOUT_LOOKBACK + 1
    end_idx = len(sessions) - lookahead_sessions
    transitions: Dict[str, Dict[str, int]] = {
        "IMPROVING": {"progressed_or_confirmed": 0, "unchanged": 0, "deteriorated": 0, "invalidated": 0, "unresolved": 0},
        "UNCHANGED": {"progressed_or_confirmed": 0, "unchanged": 0, "deteriorated": 0, "invalidated": 0, "unresolved": 0},
        "DETERIORATING": {"progressed_or_confirmed": 0, "unchanged": 0, "deteriorated": 0, "invalidated": 0, "unresolved": 0},
    }
    false_confirmations = 0
    total_confirmed = 0
    total_evaluated = 0

    for idx in range(start_idx, end_idx):
        t_date = sessions[idx]
        fwd_date = sessions[idx + lookahead_sessions]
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
        for cand in pool_t[:max_symbols_per_session]:
            isin = str(cand.get("isin") or "")
            sym = str(cand.get("symbol") or "")
            if not isin or isin not in bars_by_isin:
                continue
            ctx_t = _compute_trailing_context(
                bars_by_isin[isin],
                t_date,
                prior_20d_high=_safe_float(cand.get("prior_20d_closing_high")),
                sma_20=_safe_float(cand.get("sma_20")),
            )
            lc_t = assess_opportunity_lifecycle(cand, market_regime=regime_t, freshness_status="HISTORICAL_EOD", trailing_context=ctx_t)
            snap_t = _compute_prior_session_snapshot(bars_by_isin[isin], t_date)
            prog_t = evaluate_setup_progression(symbol=sym, lifecycle_assessment=lc_t, prior_snapshot=snap_t)
            pstate = prog_t["progression_state"]
            if pstate not in transitions:
                continue

            total_evaluated += 1
            fwd_bar = bars_by_isin[isin].get(fwd_date)
            t_close = _safe_float(cand.get("last_price"))
            fwd_close = _safe_float(fwd_bar.get("close")) if fwd_bar else None
            if t_close is None or fwd_close is None or t_close <= 0:
                transitions[pstate]["unresolved"] += 1
                continue

            if lc_t["lifecycle_state"] == "CONFIRMED":
                total_confirmed += 1
                if fwd_close < t_close:
                    false_confirmations += 1

            ret_pct = ((fwd_close - t_close) / t_close) * 100.0
            if ret_pct >= 2.0:
                transitions[pstate]["progressed_or_confirmed"] += 1
            elif ret_pct <= -3.0:
                transitions[pstate]["invalidated"] += 1
            elif ret_pct < 0.0:
                transitions[pstate]["deteriorated"] += 1
            else:
                transitions[pstate]["unchanged"] += 1

    return {
        "status": "AVAILABLE",
        "session_count": len(sessions),
        "checkpoint_range": f"{sessions[start_idx]} -> {sessions[end_idx - 1]}",
        "lookahead_sessions": lookahead_sessions,
        "total_evaluated": total_evaluated,
        "total_confirmed": total_confirmed,
        "false_confirmations": false_confirmations,
        "transitions": transitions,
        "sample_size_warning": (
            f"Descriptive historical check only across {len(sessions)} sessions; insufficient for statistical prediction."
        ),
        "order_execution_enabled": False,
    }
