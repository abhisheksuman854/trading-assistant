"""Multi-Horizon Trade Recommendation Engine (Phase 2I).

Provides strictly additive, evidence-backed classification across:
  - Horizons: INTRADAY, SWING, POSITIONAL
  - Directions: LONG, SHORT (research-only), NO_TRADE

Preserves existing production BUY rules (`eq_swing_breakout_v1`), never enables
production SHORT/SELL, never substitutes EOD for LIVE intraday candles, and never
fabricates prices, targets, stop-losses, risk/reward ratios, or probabilities.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

HORIZONS = ("INTRADAY", "SWING", "POSITIONAL")
DIRECTIONS = ("LONG", "SHORT", "NO_TRADE")

STRATEGY_SPECS: Dict[tuple[str, str], Dict[str, Any]] = {
    ("INTRADAY", "LONG"): {
        "strategy_id": "eq_intraday_long_v0",
        "production_enabled": False,
        "intended_horizon_sessions": 1,
        "time_expiry_rule": "Exit before session close (same trading day).",
    },
    ("INTRADAY", "SHORT"): {
        "strategy_id": "eq_intraday_short_v0",
        "production_enabled": False,
        "intended_horizon_sessions": 1,
        "time_expiry_rule": "Exit before session close (same trading day).",
    },
    ("SWING", "LONG"): {
        "strategy_id": "eq_swing_breakout_v1",
        "production_enabled": True,
        "intended_horizon_sessions": 5,
        "time_expiry_rule": "Evaluate exit at close[t+5] unless invalidated earlier.",
    },
    ("SWING", "SHORT"): {
        "strategy_id": "eq_swing_breakdown_research_v0",
        "production_enabled": False,
        "intended_horizon_sessions": 5,
        "time_expiry_rule": "Research-only 5-session evaluation window (no production SELL).",
    },
    ("POSITIONAL", "LONG"): {
        "strategy_id": "eq_positional_trend_v0",
        "production_enabled": False,
        "intended_horizon_sessions": 20,
        "time_expiry_rule": "20-session trend evaluation window (requires >=50 EOD sessions).",
    },
    ("POSITIONAL", "SHORT"): {
        "strategy_id": "eq_positional_downtrend_research_v0",
        "production_enabled": False,
        "intended_horizon_sessions": 20,
        "time_expiry_rule": "Research-only 20-session evaluation window (requires >=50 EOD sessions).",
    },
}


def build_multi_horizon_capability_matrix(
    *,
    eod_session_count: int,
    intraday_closed_candles: int = 0,
    broker_authenticated: bool = False,
    ws_connected: bool = False,
    in_market_hours: bool = False,
    resolved_swing_buy_count: int = 0,
) -> Dict[str, Any]:
    """Truthful capability matrix across INTRADAY, SWING, and POSITIONAL."""
    intraday_ready = (
        broker_authenticated
        and ws_connected
        and in_market_hours
        and intraday_closed_candles >= 20
    )
    return {
        "INTRADAY": {
            "status": "AVAILABLE" if intraday_ready else "UNAVAILABLE",
            "reason": (
                "LIVE_CLOSED_CANDLES_READY"
                if intraday_ready
                else "UNAVAILABLE_INSUFFICIENT_LIVE_OR_MULTI_DAY_INTRADAY_CANDLES"
            ),
            "closed_candles": intraday_closed_candles,
            "broker_authenticated": broker_authenticated,
            "ws_connected": ws_connected,
            "in_market_hours": in_market_hours,
        },
        "SWING": {
            "status": (
                "AVAILABLE"
                if (eod_session_count >= 21 and resolved_swing_buy_count > 0)
                else ("PARTIALLY_AVAILABLE" if eod_session_count >= 21 else "INSUFFICIENT_HISTORY")
            ),
            "reason": (
                "READY_WITH_RESOLVED_BUY_HISTORY"
                if (eod_session_count >= 21 and resolved_swing_buy_count > 0)
                else (
                    "EOD_SUFFICIENT_FOR_20D_SETUP_BUT_INSUFFICIENT_BUY_HISTORY"
                    if eod_session_count >= 21
                    else "INSUFFICIENT_20D_HISTORY"
                )
            ),
            "eod_sessions": eod_session_count,
            "resolved_buy_trades": resolved_swing_buy_count,
        },
        "POSITIONAL": {
            "status": (
                "PARTIALLY_AVAILABLE" if eod_session_count >= 50 else "INSUFFICIENT_HISTORY"
            ),
            "reason": (
                "50D_CONTEXT_AVAILABLE_NEEDS_200D_AND_VALIDATION"
                if eod_session_count >= 50
                else f"NEED_50_EOD_SESSIONS_HAVE_{eod_session_count}"
            ),
            "eod_sessions": eod_session_count,
        },
    }


def _holding_window_block(
    intended_sessions: int,
    *,
    resolved_durations: Sequence[int] = (),
) -> Dict[str, Any]:
    """Never present an unvalidated holding duration as a reliable prediction."""
    valid = sorted(int(d) for d in resolved_durations if isinstance(d, (int, float)) and d > 0)
    if len(valid) < 5:
        return {
            "intended_horizon_sessions": intended_sessions,
            "historical_median_holding_sessions": None,
            "sample_size": len(valid),
            "status": "EXPECTED_HOLDING_PERIOD_UNAVAILABLE",
            "note": (
                "Evaluation horizon only — not a guaranteed outcome. "
                "Insufficient resolved observations for historical median holding duration."
            ),
        }
    mid = len(valid) // 2
    median_val = float(valid[mid]) if len(valid) % 2 == 1 else (valid[mid - 1] + valid[mid]) / 2.0
    return {
        "intended_horizon_sessions": intended_sessions,
        "historical_median_holding_sessions": median_val,
        "sample_size": len(valid),
        "status": "DESCRIPTIVE_ONLY",
        "note": "Evaluation horizon and historical descriptive median — never a guaranteed outcome.",
    }


def build_multi_horizon_equity_view(
    equity_rec: Mapping[str, Any],
    *,
    eod_session_count: int = 0,
    intraday_closed_candles: int = 0,
    intraday_developing_candle_present: bool = False,
    broker_authenticated: bool = False,
    ws_connected: bool = False,
    in_market_hours: bool = False,
    resolved_swing_buy_durations: Sequence[int] = (),
) -> Dict[str, Any]:
    """Build additive multi-horizon view for one already-classified equity candidate.

    Reuses `equity_rec` directly without altering or duplicating production BUY rules.
    """
    symbol = str(equity_rec.get("symbol") or "UNKNOWN")
    decision = str(equity_rec.get("decision") or "UNAVAILABLE").upper()
    regime = str(equity_rec.get("market_regime") or "UNAVAILABLE").upper()
    freshness = str(equity_rec.get("data_freshness") or "UNAVAILABLE").upper()
    data_source = str(equity_rec.get("data_source") or "PUBLIC_NSE_EOD")
    session_date = equity_rec.get("observation_date")
    entry_cond = equity_rec.get("entry_condition")
    inval_cond = equity_rec.get("invalidation_condition")
    ind = equity_rec.get("indicator_evidence") or {}
    rs_20d = ind.get("rs_vs_nifty_20d_pct")
    vol_ratio = ind.get("volume_ratio_vs_20d")

    # 1. SWING LONG (mirrors production eq_swing_breakout_v1 verbatim)
    swing_long_dir = "LONG" if decision == "BUY" else "NO_TRADE"
    swing_long = {
        **STRATEGY_SPECS[("SWING", "LONG")],
        "horizon": "SWING",
        "direction": swing_long_dir,
        "production_decision": decision,
        "expected_holding_window": _holding_window_block(
            5, resolved_durations=resolved_swing_buy_durations
        ),
        "entry_condition": entry_cond or (
            "All UPTREND breakout conditions currently met (research-only; order execution disabled)."
            if decision == "BUY"
            else "Requires UPTREND regime + confirmed 20D breakout + positive 20D RS + volume >= 1.2x."
        ),
        "invalidation_condition": inval_cond or "Close back below reference 20-day SMA or regime deterioration.",
        "exit_condition": "Time exit at close[t+5] or earlier structural invalidation (research baseline).",
        "risk_reward_ratio": None,
        "evidence_quality": "AVAILABLE" if freshness == "HISTORICAL_EOD" else freshness,
        "validation_status": (
            "DESCRIPTIVE_ONLY" if len(resolved_swing_buy_durations) >= 5 else "INSUFFICIENT_BUY_HISTORY"
        ),
        "data_source": data_source,
        "data_freshness": freshness,
        "session_date": session_date,
        "beginner_explanation": (
            f"{symbol} meets existing UPTREND swing BUY conditions (Historical EOD research only)."
            if decision == "BUY"
            else f"{symbol} is currently {decision} for SWING LONG ({regime}); wait until all required conditions pass."
        ),
    }

    # 2. SWING SHORT (strictly research-only, never production SELL)
    bearish_watch = (
        regime == "DOWNTREND"
        and rs_20d is not None
        and float(rs_20d) < 0
        and vol_ratio is not None
        and float(vol_ratio) >= 1.2
    )
    swing_short = {
        **STRATEGY_SPECS[("SWING", "SHORT")],
        "horizon": "SWING",
        "direction": "SHORT" if bearish_watch else "NO_TRADE",
        "production_decision": "NO_TRADE",
        "research_status": "SHORT_RESEARCH_ONLY" if bearish_watch else "NO_SHORT_SETUP",
        "expected_holding_window": _holding_window_block(5),
        "entry_condition": "Confirmed support breakdown with lower highs/lows, negative RS, and volume confirmation.",
        "invalidation_condition": "Daily close reclaiming prior broken support or 20-day SMA.",
        "exit_condition": "Research-only 5-session evaluation window; no live short execution rules.",
        "risk_reward_ratio": None,
        "evidence_quality": "PARTIALLY_AVAILABLE",
        "validation_status": "INCOMPLETE_NOT_VALIDATED",
        "data_source": data_source,
        "data_freshness": freshness,
        "session_date": session_date,
        "beginner_explanation": (
            f"{symbol} shows bearish relative weakness for research only — TradeLens does NOT issue production SELL signals."
            if bearish_watch
            else f"No validated bearish swing research setup for {symbol}. Production SELL remains disabled."
        ),
    }

    # 3. INTRADAY (never substitutes EOD for LIVE)
    intraday_ok = (
        broker_authenticated
        and ws_connected
        and in_market_hours
        and intraday_closed_candles >= 20
    )
    intraday_view = {
        **STRATEGY_SPECS[("INTRADAY", "LONG")],
        "horizon": "INTRADAY",
        "direction": "NO_TRADE",
        "production_decision": "NO_TRADE",
        "expected_holding_window": _holding_window_block(1),
        "entry_condition": "Requires live closed intraday candles during NSE regular hours (09:15–15:30 IST).",
        "invalidation_condition": "Unavailable without verified live intraday structure.",
        "exit_condition": "Same-session exit prior to market close.",
        "risk_reward_ratio": None,
        "evidence_quality": "AVAILABLE" if intraday_ok else "UNAVAILABLE",
        "validation_status": "UNAVAILABLE_INSUFFICIENT_MULTI_DAY_INTRADAY_HISTORY",
        "data_source": "LIVE_WEBSOCKET" if intraday_ok else "NONE",
        "data_freshness": "LIVE" if intraday_ok else "UNAVAILABLE",
        "closed_candles": intraday_closed_candles,
        "developing_candle_present": intraday_developing_candle_present,
        "session_date": session_date,
        "beginner_explanation": (
            "Intraday signals require live closed candles during market hours. Historical EOD data is never used as live intraday data."
        ),
    }

    # 4. POSITIONAL (requires >=50 sessions for 50D context)
    pos_ready = eod_session_count >= 50
    positional_view = {
        **STRATEGY_SPECS[("POSITIONAL", "LONG")],
        "horizon": "POSITIONAL",
        "direction": "NO_TRADE",
        "production_decision": "NO_TRADE",
        "expected_holding_window": _holding_window_block(20),
        "entry_condition": "Requires >=50 verified EOD sessions for 50-day trend structure and multi-session breakout.",
        "invalidation_condition": "Unavailable while archive has fewer than 50 EOD sessions." if not pos_ready else "Close below 50-day moving average or trend breakdown.",
        "exit_condition": "20-session evaluation horizon or earlier structural invalidation.",
        "risk_reward_ratio": None,
        "evidence_quality": "PARTIALLY_AVAILABLE" if pos_ready else "INSUFFICIENT_HISTORY",
        "validation_status": "INSUFFICIENT_HISTORY",
        "data_source": data_source,
        "data_freshness": freshness if pos_ready else "INSUFFICIENT_HISTORY",
        "session_date": session_date,
        "beginner_explanation": (
            f"Positional analysis needs at least 50 EOD sessions (currently {eod_session_count})."
            if not pos_ready
            else "Positional strategy is research-only pending longer multi-regime validation."
        ),
    }

    return {
        "symbol": symbol,
        "horizons": {
            "INTRADAY": intraday_view,
            "SWING_LONG": swing_long,
            "SWING_SHORT": swing_short,
            "POSITIONAL": positional_view,
        },
        "order_execution_enabled": False,
    }
