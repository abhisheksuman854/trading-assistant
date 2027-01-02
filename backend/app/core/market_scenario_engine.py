"""All-Market Scenario Engine (Phase 2H).

Provides a strictly additive, causal, beginner-friendly evaluation of the
current market scenario across all five canonical regimes:
  UPTREND, DOWNTREND, SIDEWAYS, TRANSITION, UNAVAILABLE

Does NOT modify production BUY rules, activate SIDEWAYS BUY, issue production
SELL recommendations, fabricate derivatives data, or invent confidence scores.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

CANONICAL_SCENARIO_REGIMES = ("UPTREND", "DOWNTREND", "SIDEWAYS", "TRANSITION", "UNAVAILABLE")


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
        return out if out == out else None
    except (TypeError, ValueError):
        return None


def _normalize_scenario_regime(raw_regime: Optional[str]) -> tuple[str, Optional[str]]:
    reg = str(raw_regime or "UNAVAILABLE").strip().upper()
    if reg in ("UPTREND", "DOWNTREND", "SIDEWAYS", "TRANSITION"):
        return reg, None
    if reg == "INSUFFICIENT_PIVOTS":
        return "UNAVAILABLE", "INSUFFICIENT_PIVOTS"
    return "UNAVAILABLE", reg if reg != "UNAVAILABLE" else "REGIME_UNAVAILABLE"


def build_data_availability_matrix(
    *,
    has_equity_ohlcv: bool,
    has_delivery: bool,
    has_indices: bool,
    session_count: int = 0,
    broker_authenticated: bool = False,
    ws_connected: bool = False,
    has_futures_data: bool = False,
    has_options_data: bool = False,
) -> Dict[str, str]:
    """Explicit truthful availability matrix (never invents missing sources)."""
    return {
        "nse_eod_equity_ohlcv": "AVAILABLE" if has_equity_ohlcv and session_count >= 21 else (
            "INSUFFICIENT_HISTORY" if has_equity_ohlcv else "UNAVAILABLE"
        ),
        "nse_eod_delivery": "AVAILABLE" if has_delivery else "UNAVAILABLE",
        "nse_eod_indices": "AVAILABLE" if has_indices else "UNAVAILABLE",
        "nse_eod_50d_200d_indicators": (
            "AVAILABLE" if session_count >= 200 else (
                "PARTIALLY_AVAILABLE" if session_count >= 50 else "INSUFFICIENT_HISTORY"
            )
        ),
        "nse_eod_equity_sector_mapping": "UNAVAILABLE",
        "angel_one_live_feed": "AVAILABLE" if (broker_authenticated and ws_connected) else "UNAVAILABLE",
        "groww_live_feed": "UNAVAILABLE",
        "zerodha_live_feed": "UNAVAILABLE",
        "futures_derivatives": "AVAILABLE" if has_futures_data else "UNAVAILABLE",
        "options_chain_iv_greeks": "AVAILABLE" if has_options_data else "UNAVAILABLE",
    }


def evaluate_market_scenario(
    *,
    raw_regime: Optional[str],
    session_date: Optional[str],
    data_source: str = "PUBLIC_NSE_EOD",
    data_freshness: str = "HISTORICAL_EOD",
    breadth_regime: Optional[str] = None,
    pct_above_20_sma: Optional[float] = None,
    advance_decline_ratio: Optional[float] = None,
    session_count: int = 0,
    final_buy_count: int = 0,
    stock_buy_ready_count: int = 0,
    sideways_shadow_status: Optional[str] = None,
    has_equity_ohlcv: bool = True,
    has_delivery: bool = True,
    has_indices: bool = True,
    broker_authenticated: bool = False,
    ws_connected: bool = False,
    has_futures_data: bool = False,
    has_options_data: bool = False,
) -> Dict[str, Any]:
    """Build a causal, read-only All-Market Scenario evaluation.

    Never promotes historical EOD values to LIVE and never generates fabricated
    probabilities, targets, stop-losses, or derivatives recommendations.
    """
    regime, regime_note = _normalize_scenario_regime(raw_regime)
    eff_freshness = (
        "HISTORICAL_EOD"
        if data_freshness == "HISTORICAL_EOD"
        else (
            "LIVE"
            if (data_freshness == "LIVE" and broker_authenticated and ws_connected)
            else ("UNAVAILABLE" if regime == "UNAVAILABLE" else "STALE_DATA")
        )
    )
    pct20 = _safe_float(pct_above_20_sma)
    ad = _safe_float(advance_decline_ratio)
    br = str(breadth_regime or "UNAVAILABLE").upper()

    # Evidence items explaining why the regime was selected
    supporting_evidence: List[str] = [f"Causal NIFTY 50 pivot regime: {raw_regime or 'UNAVAILABLE'}."]
    if br != "UNAVAILABLE":
        supporting_evidence.append(f"Breadth regime: {br}.")
    if pct20 is not None:
        supporting_evidence.append(f"Stocks above 20-DMA: {pct20:.2f}%.")
    if ad is not None:
        supporting_evidence.append(f"Advance/decline ratio: {ad:.2f}.")

    # Independent strategy evaluations (never mixed, never inventing trades)
    if regime == "UPTREND":
        bullish_status = "ELIGIBLE_ACTIVE" if final_buy_count > 0 else "WAIT_NO_STOCK_QUALIFIED"
        bullish_msg = (
            f"UPTREND permits bullish BUY evaluation. {final_buy_count} stock(s) currently qualify."
            if final_buy_count > 0
            else "UPTREND permits bullish BUY evaluation, but 0 stocks currently pass all stock-level gates."
        )
        summary = bullish_msg
    elif regime == "DOWNTREND":
        bullish_status = "WAIT_REGIME_BLOCKED"
        bullish_msg = (
            f"Market is in DOWNTREND; bullish BUY gate is blocked ({stock_buy_ready_count} stock(s) "
            "passed stock-level checks but remain WATCH)."
        )
        summary = (
            "Market is in a DOWNTREND. Bullish cash BUY setups are paused (WAIT), bearish cash "
            "analysis is research-only (no production SELL), and derivatives data is unavailable."
        )
    elif regime == "SIDEWAYS":
        bullish_status = "WAIT_REGIME_BLOCKED"
        bullish_msg = (
            "Market is SIDEWAYS; production BUY remains disabled (UPTREND-only). "
            "Counter-trend breakouts stay WATCH-only."
        )
        summary = (
            "Market is SIDEWAYS/range-bound. Production BUY remains paused; observe mean-reversion "
            "and failed-breakout research without forcing trades."
        )
    elif regime == "TRANSITION":
        bullish_status = "WAIT_REGIME_BLOCKED"
        bullish_msg = "Market is in TRANSITION between regimes; bullish BUY setups are paused."
        summary = (
            "Market is in TRANSITION with uncertain direction. Best action is WAIT until a clear "
            "causal trend establishes."
        )
    else:
        bullish_status = "UNAVAILABLE"
        bullish_msg = "Market regime is unavailable; bullish BUY evaluation is paused."
        summary = "Market regime data is unavailable or insufficient; WAIT for verified data."

    strategies = {
        "bullish_cash": {
            "strategy_id": "eq_swing_breakout_v1",
            "production_enabled": True,
            "status": bullish_status,
            "action_guidance": "BUY_IF_QUALIFIED" if (regime == "UPTREND" and final_buy_count > 0) else "WAIT",
            "explanation": bullish_msg,
        },
        "bearish_cash": {
            "strategy_id": "eq_bearish_research_v0",
            "production_enabled": False,
            "status": "SHORT_RESEARCH_ONLY" if (regime == "DOWNTREND" and has_equity_ohlcv) else (
                "BEARISH_WATCH" if has_equity_ohlcv else "UNAVAILABLE"
            ),
            "action_guidance": "RESEARCH_ONLY_NO_PRODUCTION_SELL",
            "data_readiness": "PARTIALLY_AVAILABLE" if has_equity_ohlcv else "UNAVAILABLE",
            "missing_requirements": [
                "short_selling_borrow_availability",
                "intraday_short_execution_margin_rules",
                "validated_breakdown_walkforward_history",
            ],
            "explanation": (
                "Bearish cash evaluation is strictly BEARISH_WATCH / SHORT_RESEARCH_ONLY. "
                "TradeLens does not issue production SELL recommendations before separate validation."
            ),
        },
        "sideways_cash": {
            "strategy_id": "eq_sideways_research_v0",
            "production_enabled": False,
            "status": "SIDEWAYS_RESEARCH_ONLY" if has_equity_ohlcv else "UNAVAILABLE",
            "action_guidance": "WAIT_NO_SIDEWAYS_BUY",
            "counterfactual_shadow_status": sideways_shadow_status or "UNAVAILABLE",
            "missing_requirements": [
                "validated_support_resistance_range_history",
                "mean_reversion_walkforward_across_multiple_ranges",
            ],
            "explanation": (
                "SIDEWAYS production BUY remains disabled. Existing counterfactual shadow "
                "evaluation is kept strictly separate from actual BUY signals."
            ),
        },
        "futures": {
            "strategy_id": "idx_futures_v0",
            "production_enabled": False,
            "status": "AVAILABLE_RESEARCH_ONLY" if has_futures_data else "DERIVATIVES_DATA_UNAVAILABLE",
            "action_guidance": "WAIT" if not has_futures_data else "RESEARCH_ONLY",
            "missing_requirements": [] if has_futures_data else [
                "futures_contract_expiry",
                "futures_basis_and_rollover",
                "futures_oi_and_volume",
                "margin_and_liquidity_context",
            ],
            "explanation": (
                "Real futures contract data (expiry, basis, OI, volume, rollover) is unavailable "
                "in the local EOD archive and no live broker stream is connected."
                if not has_futures_data
                else "Futures data available for read-only research."
            ),
        },
        "options": {
            "strategy_id": "idx_options_v0",
            "production_enabled": False,
            "status": "AVAILABLE_RESEARCH_ONLY" if has_options_data else "DERIVATIVES_DATA_UNAVAILABLE",
            "action_guidance": "WAIT" if not has_options_data else "RESEARCH_ONLY",
            "missing_requirements": [] if has_options_data else [
                "options_chain_ce_pe_prices",
                "strike_and_expiry_metadata",
                "implied_volatility_and_greeks",
                "options_oi_volume_and_bid_ask_spread",
                "theta_and_expiry_risk",
            ],
            "explanation": (
                "Strike-level option chain, CE/PE prices, IV, Greeks, and spreads are unavailable. "
                "TradeLens never infers option prices from spot prices or recommends PUTs solely "
                "because the market is bearish."
                if not has_options_data
                else "Options chain data available for read-only research."
            ),
        },
    }

    return {
        "scenario_regime": regime,
        "raw_regime": raw_regime or "UNAVAILABLE",
        "regime_note": regime_note,
        "session_date": session_date,
        "data_source": data_source,
        "data_freshness": eff_freshness,
        "is_live": eff_freshness == "LIVE",
        "summary": summary,
        "supporting_evidence": supporting_evidence,
        "calibrated_confidence_probability": None,
        "data_availability_matrix": build_data_availability_matrix(
            has_equity_ohlcv=has_equity_ohlcv,
            has_delivery=has_delivery,
            has_indices=has_indices,
            session_count=session_count,
            broker_authenticated=broker_authenticated,
            ws_connected=ws_connected,
            has_futures_data=has_futures_data,
            has_options_data=has_options_data,
        ),
        "strategies": strategies,
        "order_execution_enabled": False,
    }
