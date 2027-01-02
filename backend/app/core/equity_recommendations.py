"""Deterministic, evidence-backed NSE Equity Discovery & Recommendation Engine."""

from __future__ import annotations

import copy
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.app.core.market_scanner import (
    _load_nse_eod_dataset,
    run_scanner_walkforward_evaluation,
    scan_public_nse_eod,
)

EQUITY_DECISIONS = ("BUY", "WATCH", "NO_TRADE", "INSUFFICIENT_HISTORY", "UNAVAILABLE")
EQUITY_STRATEGY_VERSION = "eq_swing_breakout_v1"
REASON_VOLUME_EVIDENCE_UNAVAILABLE = "VOLUME_EVIDENCE_UNAVAILABLE"
REASON_VOLUME_CONFIRMATION_BELOW_THRESHOLD = "VOLUME_CONFIRMATION_BELOW_THRESHOLD"
REASON_DOWNTREND_REGIME_HOLD = "DOWNTREND_REGIME_HOLD"
_WF_CACHE_LOCK = threading.Lock()
_WF_CACHE: Dict[Tuple[str, str, float, str], Dict[str, Any]] = {}


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
        return out if out == out else None
    except (TypeError, ValueError):
        return None


def _build_equity_ranking(
    cand: Mapping[str, Any],
    *,
    regime: str,
    freshness: str,
) -> Dict[str, Any]:
    """Compute transparent 7-dimension ranking separate from the qualification decision."""
    comp = cand.get("component_scores") or {}
    breakout_s = _safe_float(comp.get("trend_breakout_score")) or 0.0
    candle_s = _safe_float(comp.get("candle_quality_score"))
    rs_s = _safe_float(comp.get("relative_strength_score")) or 0.0
    vol_s = _safe_float(comp.get("volume_confirmation_score"))
    deliv_s = _safe_float(comp.get("delivery_participation_score"))
    risk_pen = _safe_float(cand.get("risk_penalty")) or 0.0
    turnover = _safe_float(cand.get("turnover_cr")) or 0.0
    completeness = _safe_float(cand.get("evidence_completeness_pct")) or 0.0

    # Component scores from market_scanner are already 0..100
    technical_quality = round(
        min(100.0, max(0.0, (0.7 * breakout_s + 0.3 * candle_s) if candle_s is not None else breakout_s)),
        2,
    )
    momentum = round(min(100.0, max(0.0, rs_s)), 2)

    if vol_s is not None and deliv_s is not None:
        volume_participation: Optional[float] = round(min(100.0, max(0.0, 0.5 * vol_s + 0.5 * deliv_s)), 2)
    elif vol_s is not None:
        volume_participation = round(min(100.0, max(0.0, vol_s)), 2)
    else:
        volume_participation = None

    if regime == "UPTREND":
        regime_alignment = 90.0
    elif regime == "SIDEWAYS":
        regime_alignment = 60.0
    elif regime == "DOWNTREND":
        regime_alignment = 25.0
    elif regime in ("TRANSITION", "INSUFFICIENT_PIVOTS", "UNAVAILABLE"):
        regime_alignment = 0.0
    else:
        regime_alignment = 0.0

    liquidity = round(min(100.0, max(0.0, (turnover / 25.0) * 100.0)), 2) if turnover > 0 else 0.0
    risk_quality = round(max(0.0, 100.0 - risk_pen * 4.0), 2)
    data_quality = round(completeness if freshness == "HISTORICAL_EOD" else min(completeness, 50.0), 2)

    vol_for_composite = volume_participation if volume_participation is not None else 35.0
    composite = round(
        0.25 * technical_quality
        + 0.20 * regime_alignment
        + 0.15 * momentum
        + 0.15 * vol_for_composite
        + 0.10 * liquidity
        + 0.10 * risk_quality
        + 0.05 * data_quality,
        2,
    )
    return {
        "technical_quality": technical_quality,
        "regime_alignment": regime_alignment,
        "momentum": momentum,
        "volume_participation": volume_participation,
        "volume_participation_status": "AVAILABLE" if volume_participation is not None else "UNAVAILABLE",
        "liquidity": liquidity,
        "risk_quality": risk_quality,
        "data_quality_and_freshness": data_quality,
        "composite_rank_score": composite,
        "calibrated_probability": None,
        "probability_status": "UNVALIDATED_NO_CALIBRATED_PROBABILITY",
    }


def classify_equity_candidate(
    cand: Mapping[str, Any],
    *,
    market_regime: str,
    freshness_status: str = "HISTORICAL_EOD",
) -> Dict[str, Any]:
    """Deterministically classify a single NSE equity candidate without fabricating prices/levels."""
    symbol = str(cand.get("symbol") or "").strip() or "UNKNOWN"
    isin = str(cand.get("isin") or "").strip() or None
    last_price = _safe_float(cand.get("last_price"))
    risk_flags = list(cand.get("risk_flags") or [])
    missing_flags = list(cand.get("missing_data_flags") or [])
    qual_reasons = list(cand.get("qualification_reasons") or [])
    rej_reasons = list(cand.get("rejection_reasons") or [])
    category = str(cand.get("category") or "")
    breakout_status = str(cand.get("breakout_status") or "UNAVAILABLE")
    rs_info = cand.get("relative_strength") or {}
    vol_info = cand.get("volume_confirmation") or {}
    deliv_info = cand.get("delivery_participation") or {}
    turnover = _safe_float(cand.get("turnover_cr"))
    decision_reason_code: Optional[str] = None

    # Data sufficiency & availability gates first
    if last_price is None or last_price <= 0 or freshness_status == "UNAVAILABLE":
        decision = "UNAVAILABLE"
        explanation = f"UNAVAILABLE: Valid EOD price data is absent for {symbol}."
    elif (
        "INSUFFICIENT_20D_HISTORY" in missing_flags
        or "INSUFFICIENT_HISTORY" in risk_flags
        or any("INSUFFICIENT" in r.upper() for r in rej_reasons)
    ):
        decision = "INSUFFICIENT_HISTORY"
        explanation = (
            f"INSUFFICIENT_HISTORY: {symbol} lacks the minimum 20D historical sessions required for evaluation."
        )
    elif (
        "INVALID_OHLCV_RELATIONSHIP" in risk_flags
        or "SUSPICIOUS_CA_DISCONTINUITY" in risk_flags
        or "LOW_LIQUIDITY" in risk_flags
        or category in ("REJECTED", "WEAK_OR_DETERIORATING", "FAILURE_RISK")
        or len(rej_reasons) > 0
    ):
        decision = "NO_TRADE"
        reason_str = rej_reasons[0] if rej_reasons else (
            f"Flagged as {category or ', '.join(risk_flags)}"
        )
        explanation = f"NO_TRADE: {symbol} rejected — {reason_str}"
    elif breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT" and len(risk_flags) == 0:
        rs_20d = _safe_float(rs_info.get("vs_nifty_20d_pct")) or 0.0
        vol_ratio = _safe_float(vol_info.get("volume_ratio_20d"))
        deliv_pct = _safe_float(deliv_info.get("delivery_pct"))

        if market_regime == "UPTREND" and rs_20d > 0 and vol_ratio is not None and vol_ratio >= 1.2:
            decision = "BUY"
            explanation = (
                f"BUY (Research Signal, Historical EOD): {symbol} confirmed a 20D high breakout in an UPTREND "
                f"market regime with +{rs_20d:.2f}% 20D relative strength vs NIFTY 50."
            )
        elif market_regime == "UPTREND" and rs_20d > 0 and vol_ratio is None:
            decision = "WATCH"
            decision_reason_code = REASON_VOLUME_EVIDENCE_UNAVAILABLE
            if "MISSING_VOLUME_CONFIRMATION" not in missing_flags:
                missing_flags.append("MISSING_VOLUME_CONFIRMATION")
            explanation = (
                "Volume data is unavailable. The breakout is not eligible for BUY confirmation until volume evidence is available."
            )
        elif market_regime == "UPTREND" and rs_20d > 0 and vol_ratio < 1.2:
            decision = "WATCH"
            decision_reason_code = REASON_VOLUME_CONFIRMATION_BELOW_THRESHOLD
            explanation = (
                "Volume confirmation is below the required 1.2x level."
            )
        elif market_regime == "DOWNTREND":
            decision = "WATCH"
            decision_reason_code = REASON_DOWNTREND_REGIME_HOLD
            explanation = (
                f"WATCH (Counter-Trend): {symbol} shows a confirmed 20D breakout (+{rs_20d:.2f}% vs NIFTY), "
                "but broader NIFTY 50 regime is DOWNTREND — wait for market-regime confirmation or pullback support."
            )
        else:
            decision = "WATCH"
            explanation = (
                f"WATCH: {symbol} confirmed a 20D breakout, awaiting UPTREND regime/volume confirmation "
                f"(regime={market_regime})."
            )
    elif breakout_status in ("APPROACHING_BREAKOUT", "APPROACHING_20D_HIGH", "EARLY_STRENGTH") and len(risk_flags) == 0:
        decision = "WATCH"
        explanation = (
            f"WATCH: {symbol} is approaching a 20D breakout ({breakout_status}) — confirmation close above "
            "prior 20D high is still required."
        )
    else:
        decision = "NO_TRADE"
        explanation = f"NO_TRADE: {symbol} does not meet breakout and risk-quality thresholds."

    # Structural reference levels ONLY from documented historical fields (never fabricated entry/SL/target)
    sma_20 = _safe_float(cand.get("sma_20"))
    prior_20d_high = _safe_float(cand.get("prior_20d_closing_high"))
    structural_levels = {
        "last_eod_close": last_price,
        "reference_20d_sma": round(sma_20, 2) if sma_20 is not None else None,
        "reference_20d_closing_high": round(prior_20d_high, 2) if prior_20d_high is not None else None,
        "level_semantics": "HISTORICAL_EOD_REFERENCE_ONLY_NOT_ORDER_PRICES",
    }

    rs_20d_val = _safe_float(rs_info.get("vs_nifty_20d_pct"))
    vol_ratio_val = _safe_float(vol_info.get("volume_ratio_20d"))
    deliv_pct_val = _safe_float(deliv_info.get("delivery_pct"))

    upgrade_reqs: List[str] = []
    inv_reqs: List[str] = []
    if decision == "WATCH":
        if breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT":
            if market_regime == "DOWNTREND":
                upgrade_reqs.append("Broader NIFTY 50 regime shifts from DOWNTREND to UPTREND")
            elif market_regime in ("SIDEWAYS", "TRANSITION", "INSUFFICIENT_PIVOTS", "UNAVAILABLE"):
                upgrade_reqs.append(
                    f"Broader NIFTY 50 regime shifts from {market_regime} to UPTREND "
                    "(non-UPTREND breakouts remain WATCH-only)"
                )
            elif market_regime == "UPTREND":
                if rs_20d_val is None or rs_20d_val <= 0:
                    upgrade_reqs.append("20D relative strength vs NIFTY 50 turns positive (> 0.00%)")
                if vol_ratio_val is None:
                    upgrade_reqs.append(
                        "Verified volume evidence (>= 1.20x 20D average) required before BUY confirmation"
                    )
                elif vol_ratio_val < 1.2:
                    upgrade_reqs.append(f"Volume expansion >= 1.20x 20D average (currently {vol_ratio_val:.2f}x)")
            else:
                upgrade_reqs.append(f"Verified NIFTY 50 market regime required (currently {market_regime})")
        elif breakout_status in ("APPROACHING_BREAKOUT", "APPROACHING_20D_HIGH", "EARLY_STRENGTH"):
            if prior_20d_high is not None:
                upgrade_reqs.append(f"Daily EOD close above prior 20D closing high ₹{prior_20d_high:.2f}")
            else:
                missing_flags.append("MISSING_20D_HIGH_ENTRY_REFERENCE")
            if market_regime == "DOWNTREND":
                upgrade_reqs.append("Broader NIFTY 50 regime shifts from DOWNTREND to UPTREND or RANGE")
            if vol_ratio_val is not None and vol_ratio_val < 1.2:
                upgrade_reqs.append(f"Volume expansion >= 1.20x 20D average (currently {vol_ratio_val:.2f}x)")
    elif decision == "BUY":
        if prior_20d_high is not None and last_price is not None:
            upgrade_reqs.append(
                f"Confirmed daily EOD close ₹{last_price:.2f} above prior 20D closing high ₹{prior_20d_high:.2f} (regime: {market_regime})"
            )
        else:
            missing_flags.append("MISSING_20D_HIGH_ENTRY_REFERENCE")

    if decision in ("BUY", "WATCH"):
        if sma_20 is not None and sma_20 > 0:
            inv_reqs.append(f"Structural invalidation reference: daily EOD close below 20-day SMA ₹{sma_20:.2f}")
        else:
            missing_flags.append("MISSING_20D_SMA_INVALIDATION_LEVEL")
        if decision == "BUY" and market_regime == "UPTREND":
            inv_reqs.append("Broader NIFTY 50 regime deteriorates to DOWNTREND")

    ranking = _build_equity_ranking(cand, regime=market_regime, freshness=freshness_status)
    from backend.app.core.decision_timing import evaluate_swing_decision_timing

    lc_map = {
        "BUY": "CONFIRMED",
        "WATCH": "DEVELOPING",
        "INSUFFICIENT_HISTORY": "INSUFFICIENT_DATA",
        "UNAVAILABLE": "UNAVAILABLE",
        "NO_TRADE": "INVALIDATED" if ("FAILURE_RISK" == category or len(rej_reasons) > 0) else "WEAKENING",
    }
    swing_timing = evaluate_swing_decision_timing(
        symbol=symbol,
        lifecycle_state=lc_map.get(decision, "UNAVAILABLE"),
        market_regime=market_regime,
        data_freshness=freshness_status,
        session_date=cand.get("observation_date"),
        breakout_status=breakout_status,
        last_price=last_price,
        sma_20=sma_20,
        rs_20d=rs_20d_val,
        vol_ratio=vol_ratio_val,
        deliv_pct=deliv_pct_val,
        risk_flags=risk_flags,
        supporting_evidence=qual_reasons,
        warning_conditions=rej_reasons,
        missing_evidence=missing_flags,
        strengthening_conditions=upgrade_reqs,
        invalidation_conditions=inv_reqs,
    )
    from backend.app.core.data_freshness import classify_price_freshness

    price_prov = classify_price_freshness(
        price=last_price,
        source=str(cand.get("data_source") or "PUBLIC_NSE_EOD"),
        session_date=cand.get("observation_date"),
        observation_timestamp=None,
        declared_freshness=freshness_status,
        insufficient_history=(decision == "INSUFFICIENT_HISTORY"),
    )
    return {
        "symbol": symbol,
        "isin": isin,
        "exchange": str(cand.get("exchange") or "NSE"),
        "sector": cand.get("sector"),
        "observation_date": cand.get("observation_date"),
        "data_freshness": freshness_status,
        "data_source": cand.get("data_source") or "PUBLIC_NSE_EOD",
        "price_provenance": price_prov,
        "decision": decision,
        "decision_reason_code": decision_reason_code,
        "strategy_version": EQUITY_STRATEGY_VERSION,
        "breakout_status": breakout_status,
        "market_regime": market_regime,
        "last_eod_close": last_price,
        "daily_change_pct": _safe_float(cand.get("daily_change_pct")),
        "turnover_cr": turnover,
        "structural_levels": structural_levels,
        "entry_condition": "; ".join(upgrade_reqs) if upgrade_reqs else None,
        "invalidation_condition": "; ".join(inv_reqs) if inv_reqs else None,
        "stop_loss_reference": None,
        "target_reference": None,
        "risk_reward_ratio": None,
        "indicator_evidence": {
            "above_20_sma": cand.get("above_20_sma"),
            "rs_vs_nifty_20d_pct": _safe_float(rs_info.get("vs_nifty_20d_pct")),
            "rs_vs_nifty_5d_pct": _safe_float(rs_info.get("vs_nifty_5d_pct")),
            "volume_ratio_vs_20d": _safe_float(vol_info.get("volume_ratio_20d")),
            "delivery_pct": _safe_float(deliv_info.get("delivery_pct")),
            "evidence_completeness_pct": _safe_float(cand.get("evidence_completeness_pct")),
        },
        "qualification_reasons": qual_reasons,
        "rejection_reasons": rej_reasons,
        "risk_flags": risk_flags,
        "missing_evidence": missing_flags,
        "explanation": explanation,
        "decision_timing": {
            "primary_decision_state": swing_timing["decision_state"],
            "primary_horizon": "SWING",
            "primary_explanation": swing_timing["explanation"],
            "swing": swing_timing,
        },
        "setup_progression": {
            "progression_state": (
                "INVALIDATED"
                if lc_map.get(decision) == "INVALIDATED"
                else (
                    "DETERIORATING"
                    if lc_map.get(decision) == "WEAKENING"
                    else (
                        "INSUFFICIENT_EVIDENCE"
                        if lc_map.get(decision) in ("INSUFFICIENT_DATA", "UNAVAILABLE")
                        else "UNCHANGED"
                    )
                )
            ),
            "decision_state": swing_timing["decision_state"],
            "explanation": swing_timing["explanation"],
            "order_execution_enabled": False,
        },
        "ranking": ranking,
        "order_execution_enabled": False,
    }


def _build_market_context(
    scan: Optional[Mapping[str, Any]],
    *,
    market_regime: str = "UNAVAILABLE",
) -> Dict[str, Any]:
    """Build additive broad-market context from an existing evaluate_market_scan() result.

    Reuses already-computed breadth fields without duplicating calculations,
    never infers stock-sector membership, and fails closed to UNAVAILABLE.
    """
    if not scan or scan.get("status") != "AVAILABLE":
        return {
            "market_regime": "UNAVAILABLE",
            "breadth_regime": "UNAVAILABLE",
            "pct_above_20_sma": None,
            "advance_decline_ratio": None,
            "provenance": "UNAVAILABLE",
            "session_date": None,
            "data_status": "UNAVAILABLE",
            "summary": "Broad-market context is unavailable for this session.",
        }

    breadth = scan.get("breadth") or {}
    breadth_regime = str(breadth.get("breadth_regime") or "UNAVAILABLE")
    pct_above_20 = _safe_float(breadth.get("pct_above_20_sma"))
    ad_ratio = _safe_float(breadth.get("advance_decline_ratio"))
    provenance = str(breadth.get("provenance") or scan.get("data_source") or "UNAVAILABLE")
    session_date = scan.get("session_date")
    data_status = (
        str(scan.get("freshness_status") or "HISTORICAL_EOD")
        if breadth_regime != "UNAVAILABLE"
        else "UNAVAILABLE"
    )

    if breadth_regime == "UNAVAILABLE":
        summary = "Broad-market participation data is unavailable for this session."
    elif breadth_regime == "WEAK_RISK_OFF_BREADTH":
        if ad_ratio is not None and ad_ratio >= 1.0:
            summary = (
                "Market participation is weak despite positive daily advances. "
                "This setup faces an unfavourable broad-market environment."
            )
        else:
            summary = (
                "Broad-market participation is weak and risk-off. "
                "Breakout setups face an unfavourable market environment."
            )
    elif breadth_regime == "STRONG_CONSTRUCTIVE_BREADTH":
        if market_regime == "DOWNTREND":
            summary = (
                "Daily market participation is constructive, though the broader NIFTY 50 "
                "regime remains DOWNTREND."
            )
        else:
            summary = (
                "Broad-market participation is constructive. Market context does not "
                "independently confirm an individual stock setup."
            )
    elif breadth_regime == "NEUTRAL_TO_CONSTRUCTIVE_BREADTH":
        summary = (
            "Broad-market participation is neutral to constructive. Market context alone "
            "does not confirm a trade."
        )
    else:
        summary = (
            "Broad-market participation is mixed. Evaluate individual stock evidence "
            "alongside broader regime conditions."
        )

    return {
        "market_regime": str(market_regime or "UNAVAILABLE"),
        "breadth_regime": breadth_regime,
        "pct_above_20_sma": pct_above_20,
        "advance_decline_ratio": ad_ratio,
        "provenance": provenance,
        "session_date": session_date,
        "data_status": data_status,
        "summary": summary,
    }


def evaluate_nse_equity_recommendations(
    data_root: Path,
    *,
    archive_source: str = "candidate_34",
    limit: Optional[int] = 20,
    min_turnover_cr: float = 1.0,
    include_rejected: bool = True,
    include_walkforward: bool = False,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    """Discover, classify, and rank NSE equity candidates from verified local EOD data."""
    norm_search = (search or "").strip().upper() or None
    scan = scan_public_nse_eod(
        data_root=data_root,
        limit=100,
        offset=0,
        include_rejected=include_rejected,
        min_turnover_cr=min_turnover_cr,
    )
    if scan.get("status") != "AVAILABLE":
        from backend.app.core.buy_readiness_funnel import build_buy_readiness_funnel
        from backend.app.core.market_scenario_engine import evaluate_market_scenario
        from backend.app.core.multi_horizon_engine import build_multi_horizon_capability_matrix

        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "status": "UNAVAILABLE",
            "strategy_version": EQUITY_STRATEGY_VERSION,
            "archive_source": archive_source,
            "data_source": "PUBLIC_NSE_EOD",
            "data_freshness": "UNAVAILABLE",
            "session_date": None,
            "market_regime": "UNAVAILABLE",
            "market_context": _build_market_context(None, market_regime="UNAVAILABLE"),
            "buy_readiness_funnel": build_buy_readiness_funnel(
                [],
                market_regime="UNAVAILABLE",
                session_date=None,
                data_source="PUBLIC_NSE_EOD",
                data_freshness="UNAVAILABLE",
            ),
            "market_scenario": evaluate_market_scenario(
                raw_regime="UNAVAILABLE",
                session_date=None,
                data_source="PUBLIC_NSE_EOD",
                data_freshness="UNAVAILABLE",
                has_equity_ohlcv=False,
                has_delivery=False,
                has_indices=False,
            ),
            "horizon_capabilities": build_multi_horizon_capability_matrix(
                eod_session_count=0,
            ),
            "universe_summary": {"total_instruments": 0, "eligible_evaluated": 0},
            "decision_counts": {d: 0 for d in EQUITY_DECISIONS},
            "buy_candidates": [],
            "watch_candidates": [],
            "rejected_samples": [],
            "no_actionable_reason": "Verified local NSE EOD archive is unavailable.",
            "historical_validation": {"status": "INSUFFICIENT_HISTORY"},
            "search_query": norm_search,
            "search_status": "DATA_UNAVAILABLE" if norm_search else None,
            "search_match_count": 0,
            "search_results": [],
            "order_execution_enabled": False,
            "research_only": True,
        }

    m_ov = scan.get("market_overview") or {}
    regime_info = m_ov.get("regime") or {}
    market_regime = str(regime_info.get("regime") or "UNAVAILABLE")
    market_context = _build_market_context(scan, market_regime=market_regime)
    freshness = str(scan.get("freshness_status") or "HISTORICAL_EOD")
    summary_counts = scan.get("summary_counts") or {}

    raw_pool: List[Mapping[str, Any]] = []
    raw_pool.extend(scan.get("candidates") or [])
    raw_pool.extend(scan.get("early_strength_candidates") or [])
    raw_pool.extend(scan.get("failure_risk_candidates") or [])
    raw_pool.extend(scan.get("weak_or_deteriorating_candidates") or [])
    if include_rejected:
        raw_pool.extend((scan.get("rejected_candidates") or [])[:25])

    # Deduplicate by (isin or symbol)
    seen = set()
    evaluated: List[Dict[str, Any]] = []
    for item in raw_pool:
        k = str(item.get("isin") or item.get("symbol") or "")
        if not k or k in seen:
            continue
        seen.add(k)
        evaluated.append(
            classify_equity_candidate(item, market_regime=market_regime, freshness_status=freshness)
        )

    from backend.app.core.opportunity_ranking import PRIORITY_GROUPS, score_opportunity

    _lc_by_dec = {
        "BUY": "CONFIRMED",
        "WATCH": "DEVELOPING",
        "INSUFFICIENT_HISTORY": "INSUFFICIENT_DATA",
        "UNAVAILABLE": "UNAVAILABLE",
        "NO_TRADE": "INVALIDATED",
    }
    for c in evaluated:
        c["opportunity_ranking"] = score_opportunity(
            {
                **c,
                "lifecycle_state": _lc_by_dec.get(c["decision"], "UNAVAILABLE"),
            }
        )

    evaluated.sort(
        key=lambda c: (
            0 if c["decision"] == "BUY" else (1 if c["decision"] == "WATCH" else 2),
            -(c["opportunity_ranking"]["ranking_score"]),
            -(c["ranking"]["composite_rank_score"]),
            c["symbol"],
            str(c.get("isin") or ""),
        )
    )
    priority_counts = {g: 0 for g in PRIORITY_GROUPS}
    for idx, c in enumerate(evaluated, start=1):
        c["opportunity_ranking"]["rank"] = idx
        pg = c["opportunity_ranking"]["priority_group"]
        priority_counts[pg] = priority_counts.get(pg, 0) + 1
    suitable_cnt = priority_counts["Top Opportunities"]
    eq_ranking_summary = {
        "priority_counts": priority_counts,
        "suitable_opportunities_count": suitable_cnt,
        "has_suitable_opportunities": suitable_cnt > 0,
        "suitability_banner": (
            f"NO SUITABLE OPPORTUNITIES CURRENTLY: 0 stocks satisfy all entry confirmation gates "
            f"(broader NIFTY 50 regime is {market_regime})."
            if suitable_cnt == 0
            else f"{suitable_cnt} stock(s) currently satisfy all entry confirmation gates."
        ),
        "score_scale_note": "0-100 relative priority score only; never a probability of profit or order instruction.",
        "order_execution_enabled": False,
    }

    buy_list = [c for c in evaluated if c["decision"] == "BUY"]
    watch_list = [c for c in evaluated if c["decision"] == "WATCH"]
    rejected_list = [c for c in evaluated if c["decision"] in ("NO_TRADE", "INSUFFICIENT_HISTORY", "UNAVAILABLE")]

    decision_counts = {d: 0 for d in EQUITY_DECISIONS}
    for c in evaluated:
        decision_counts[c["decision"]] = decision_counts.get(c["decision"], 0) + 1

    if not buy_list:
        if market_regime == "DOWNTREND":
            no_action_reason = (
                "0 BUY recommendations today: NIFTY 50 causal regime is DOWNTREND, so counter-trend 20D "
                "breakouts are held as WATCH rather than forced into BUY."
            )
        else:
            no_action_reason = (
                "0 BUY recommendations today: no NSE equity met all breakout, regime, volume, and liquidity rules."
            )
    else:
        no_action_reason = None

    walkforward: Dict[str, Any]
    if include_walkforward:
        cache_key = (str(data_root), str(archive_source), float(min_turnover_cr), str(scan.get("session_date") or ""))
        with _WF_CACHE_LOCK:
            cached_wf = _WF_CACHE.get(cache_key)
            if cached_wf is None:
                ds = _load_nse_eod_dataset(data_root)
                computed = run_scanner_walkforward_evaluation(
                    session_dates=ds.get("session_dates") or [],
                    bars_by_isin_date=ds.get("bars_by_isin_date") or {},
                    indices_by_name_date=ds.get("indices_by_name_date") or {},
                    delivery_records=ds.get("delivery_records") or [],
                    holding_sessions=5,
                    round_trip_cost_bps=20.0,
                    min_turnover_cr=min_turnover_cr,
                )
                if isinstance(computed, dict) and isinstance(computed.get("archive_provenance"), dict):
                    computed["archive_provenance"]["archive_source"] = archive_source
                _WF_CACHE[cache_key] = computed
                cached_wf = computed
            walkforward = copy.deepcopy(cached_wf)
    else:
        walkforward = {
            "status": "AVAILABLE_ON_REQUEST",
            "detail": "Pass include_walkforward=1 to execute causal EOD walk-forward validation across the archive.",
        }

    from backend.app.core.buy_readiness_funnel import build_buy_readiness_funnel
    from backend.app.core.market_scenario_engine import evaluate_market_scenario
    from backend.app.core.multi_horizon_engine import (
        build_multi_horizon_capability_matrix,
        build_multi_horizon_equity_view,
    )

    buy_readiness_funnel = build_buy_readiness_funnel(
        evaluated,
        market_regime=market_regime,
        session_date=scan.get("session_date"),
        data_source="PUBLIC_NSE_EOD",
        data_freshness=freshness,
    )
    arch_cov = m_ov.get("coverage") or {}
    session_count = int(arch_cov.get("session_count") or 0)
    resolved_buy_cnt = int(
        (((walkforward.get("decision_cohorts") or {}).get("cohorts") or {}).get("BUY") or {}).get("resolved_signals")
        or 0
    )
    sideways_shadow_status = (walkforward.get("sideways_counterfactual_shadow") or {}).get("status")

    market_scenario = evaluate_market_scenario(
        raw_regime=market_regime,
        session_date=scan.get("session_date"),
        data_source="PUBLIC_NSE_EOD",
        data_freshness=freshness,
        breadth_regime=market_context.get("breadth_regime"),
        pct_above_20_sma=market_context.get("pct_above_20_sma"),
        advance_decline_ratio=market_context.get("advance_decline_ratio"),
        session_count=session_count,
        final_buy_count=buy_readiness_funnel.get("final_buy_count", 0),
        stock_buy_ready_count=buy_readiness_funnel.get("stock_buy_ready_count", 0),
        sideways_shadow_status=sideways_shadow_status,
        has_equity_ohlcv=True,
        has_delivery=True,
        has_indices=True,
    )
    horizon_capabilities = build_multi_horizon_capability_matrix(
        eod_session_count=session_count,
        resolved_swing_buy_count=resolved_buy_cnt,
    )
    for c in evaluated:
        c["multi_horizon"] = build_multi_horizon_equity_view(
            c,
            eod_session_count=session_count,
        )

    search_results: List[Dict[str, Any]] = []
    search_status: Optional[str] = None
    if norm_search:
        search_results = [
            c
            for c in evaluated
            if norm_search in str(c.get("symbol") or "").upper()
            or norm_search in str(c.get("isin") or "").upper()
        ]
        search_results.sort(
            key=lambda c: (
                0 if str(c.get("symbol") or "").upper() == norm_search else 1,
                int((c.get("opportunity_ranking") or {}).get("rank") or 999999),
            )
        )
        if not search_results:
            search_status = "NOT_IN_EVALUATED_UNIVERSE"
        elif any(
            str(c.get("decision") or "").upper() not in ("UNAVAILABLE", "INSUFFICIENT_HISTORY")
            for c in search_results
        ):
            search_status = "FOUND"
        else:
            search_status = "DATA_UNAVAILABLE"

    return {
        "search_query": norm_search,
        "search_status": search_status,
        "search_match_count": len(search_results),
        "search_results": search_results,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "AVAILABLE",
        "strategy_version": EQUITY_STRATEGY_VERSION,
        "archive_source": archive_source,
        "data_source": "PUBLIC_NSE_EOD",
        "data_freshness": freshness,
        "session_date": scan.get("session_date"),
        "market_regime": market_regime,
        "market_context": market_context,
        "buy_readiness_funnel": buy_readiness_funnel,
        "market_scenario": market_scenario,
        "horizon_capabilities": horizon_capabilities,
        "market_overview": m_ov,
        "universe_summary": {
            "total_instruments": summary_counts.get("total_instruments", 0),
            "eligible_evaluated": summary_counts.get("eligible_evaluated", 0),
            "confirmed_breakouts": summary_counts.get("confirmed_breakouts", 0),
            "approaching_breakouts": summary_counts.get("approaching_breakouts", 0),
            "rejected_or_insufficient": summary_counts.get("rejected_or_insufficient", 0),
            "coverage": m_ov.get("coverage"),
        },
        "decision_counts": decision_counts,
        "ranking_summary": eq_ranking_summary,
        "buy_candidates": buy_list if limit is None else buy_list[:limit],
        "watch_candidates": watch_list if limit is None else watch_list[:limit],
        "rejected_samples": rejected_list if limit is None else rejected_list[:limit],
        "no_actionable_reason": no_action_reason,
        "historical_validation": walkforward,
        "order_execution_enabled": False,
        "research_only": True,
    }
