"""Read-only historical walk-forward failure attribution & cohort quality analyzer."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

from backend.app.core.market_scanner import (
    DEFAULT_BREAKOUT_LOOKBACK,
    DEFAULT_DISCONTINUITY_PCT,
    DEFAULT_MIN_TURNOVER_CR,
    OBS_UNAVAILABLE,
    SCANNER_DISCLOSURES,
    compute_trade_performance_metrics,
    evaluate_market_scan,
    is_valid_ohlcv_bar,
)


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
        return out if out == out else None
    except (TypeError, ValueError):
        return None


def _turnover_band(turnover_cr: Optional[float]) -> str:
    if turnover_cr is None:
        return "UNAVAILABLE"
    if turnover_cr < 1.0:
        return "BELOW_1_CR"
    if turnover_cr < 5.0:
        return "1_TO_5_CR"
    if turnover_cr < 25.0:
        return "5_TO_25_CR"
    return "25_PLUS_CR"


def _volume_band(vol_ratio: Optional[float]) -> str:
    if vol_ratio is None:
        return "UNAVAILABLE"
    if vol_ratio >= 2.0:
        return "HIGH_VOL_>=2.0X"
    if vol_ratio >= 1.2:
        return "MODERATE_VOL_1.2_TO_2.0X"
    return "LOW_VOL_<1.2X"


def _rs_band(rs_20d: Optional[float]) -> str:
    if rs_20d is None:
        return "UNAVAILABLE"
    if rs_20d >= 10.0:
        return "STRONG_RS_>=10PCT"
    if rs_20d >= 0.0:
        return "MODERATE_RS_0_TO_10PCT"
    return "NEGATIVE_RS_<0PCT"


def _trend_band(above_20_sma: Any) -> str:
    if above_20_sma is True:
        return "ABOVE_20_SMA"
    if above_20_sma is False:
        return "BELOW_20_SMA"
    return "UNAVAILABLE"


def _summarize_cohort(records: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    resolved = [r for r in records if r["resolved"]]
    excluded_cnt = len(records) - len(resolved)
    metrics = compute_trade_performance_metrics(resolved)
    return {
        "signal_count": len(records),
        "resolved_count": len(resolved),
        "excluded_count": excluded_cnt,
        "small_sample_unreliable": len(resolved) < 30,
        "win_rate_pct": metrics["win_rate_pct"],
        "avg_gross_return_pct": metrics["avg_gross_return_pct"],
        "avg_net_return_pct": metrics["avg_net_return_pct"],
        "profit_factor": metrics["profit_factor"],
        "profit_factor_status": metrics["profit_factor_status"],
        "median_net_return_pct": metrics["median_net_return_pct"],
        "largest_losing_trade_pct": metrics["largest_losing_trade_pct"],
        "max_drawdown_pct": metrics["max_drawdown_pct"],
        "equity_curve_convention": metrics["equity_curve_convention"],
    }


def _group_by_dimension(records: Sequence[Mapping[str, Any]], key: str) -> Dict[str, Dict[str, Any]]:
    buckets: Dict[str, List[Mapping[str, Any]]] = {}
    for rec in records:
        label = str(rec.get(key) or "UNAVAILABLE")
        buckets.setdefault(label, []).append(rec)
    return {
        label: _summarize_cohort(items)
        for label, items in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    }


def analyze_walkforward_failure_attribution(
    *,
    session_dates: Sequence[str],
    bars_by_isin_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    indices_by_name_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    delivery_records: Sequence[Mapping[str, Any]] = (),
    holding_sessions: int = 5,
    round_trip_cost_bps: float = 20.0,
    min_turnover_cr: float = DEFAULT_MIN_TURNOVER_CR,
) -> Dict[str, Any]:
    """Reconcile exact walk-forward signals and attribute losses across observable cohorts."""
    ordered = sorted(set(session_dates))
    min_needed = DEFAULT_BREAKOUT_LOOKBACK + holding_sessions + 5
    if len(ordered) < min_needed:
        return {
            "status": OBS_UNAVAILABLE,
            "reason": f"INSUFFICIENT_SESSIONS_FOR_WALKFORWARD:need>={min_needed},have={len(ordered)}",
            "total_signals": 0,
            "resolved_trades": 0,
            "unresolved_or_excluded": 0,
            "cohorts": {},
            "disclosures": list(SCANNER_DISCLOSURES),
        }

    records: List[Dict[str, Any]] = []
    for t_idx in range(DEFAULT_BREAKOUT_LOOKBACK, len(ordered) - holding_sessions):
        sig_date = ordered[t_idx]
        entry_date = ordered[t_idx + 1]
        exit_date = ordered[t_idx + holding_sessions]

        scan = evaluate_market_scan(
            session_date=sig_date,
            session_dates=ordered[: t_idx + 1],
            bars_by_isin_date=bars_by_isin_date,
            indices_by_name_date=indices_by_name_date,
            delivery_records=delivery_records,
            min_turnover_cr=min_turnover_cr,
            limit=25,
        )
        regime = str(((scan.get("market_overview") or {}).get("regime") or {}).get("regime") or "UNAVAILABLE")

        for cand in scan.get("candidates", []):
            if cand.get("category") != "CONFIRMED_BREAKOUT":
                continue

            turnover = _safe_float(cand.get("turnover_cr"))
            vol_ratio = _safe_float((cand.get("volume_confirmation") or {}).get("volume_ratio_20d"))
            rs_20d = _safe_float((cand.get("relative_strength") or {}).get("vs_nifty_20d_pct"))
            risk_flags = list(cand.get("risk_flags") or [])

            base_rec: Dict[str, Any] = {
                "signal_date": sig_date,
                "entry_date": entry_date,
                "exit_date": exit_date,
                "isin": cand.get("isin"),
                "symbol": cand.get("symbol"),
                "signal_classification": str(cand.get("breakout_status") or "UNAVAILABLE"),
                "market_regime": regime,
                "liquidity_band": _turnover_band(turnover),
                "volume_band": _volume_band(vol_ratio),
                "relative_strength_band": _rs_band(rs_20d),
                "trend_alignment": _trend_band(cand.get("above_20_sma")),
                "risk_flag_status": "HAS_RISK_FLAGS" if risk_flags else "NO_RISK_FLAGS",
                "resolved": False,
                "gross_return_pct": None,
                "net_return_pct": None,
            }

            isin = str(cand.get("isin") or "")
            bmap = bars_by_isin_date.get(isin, {})
            entry_bar = bmap.get(entry_date)
            exit_bar = bmap.get(exit_date)
            if not entry_bar or not exit_bar or not is_valid_ohlcv_bar(entry_bar) or not is_valid_ohlcv_bar(exit_bar):
                records.append(base_rec)
                continue

            window_bars = [bmap.get(ordered[k]) for k in range(t_idx, t_idx + holding_sessions + 1)]
            ca_broken = False
            for k in range(1, len(window_bars)):
                b0, b1 = window_bars[k - 1], window_bars[k]
                if not b0 or not b1:
                    ca_broken = True
                    break
                c0, c1 = float(b0["close"]), float(b1["close"])
                if c0 > 0 and abs(c1 / c0 - 1.0) * 100.0 >= DEFAULT_DISCONTINUITY_PCT:
                    ca_broken = True
                    break
            if ca_broken:
                records.append(base_rec)
                continue

            entry_px = float(entry_bar["open"])
            exit_px = float(exit_bar["close"])
            if entry_px <= 0:
                records.append(base_rec)
                continue

            gross_ret_pct = ((exit_px - entry_px) / entry_px) * 100.0
            net_ret_pct = gross_ret_pct - (round_trip_cost_bps / 100.0)
            base_rec["resolved"] = True
            base_rec["gross_return_pct"] = round(gross_ret_pct, 4)
            base_rec["net_return_pct"] = round(net_ret_pct, 4)
            records.append(base_rec)

    resolved_list = [r for r in records if r["resolved"]]
    excluded_cnt = len(records) - len(resolved_list)
    cohorts = {
        "signal_classification": _group_by_dimension(records, "signal_classification"),
        "market_regime": _group_by_dimension(records, "market_regime"),
        "liquidity_band": _group_by_dimension(records, "liquidity_band"),
        "volume_band": _group_by_dimension(records, "volume_band"),
        "relative_strength_band": _group_by_dimension(records, "relative_strength_band"),
        "trend_alignment": _group_by_dimension(records, "trend_alignment"),
        "risk_flag_status": _group_by_dimension(records, "risk_flag_status"),
    }

    return {
        "status": "AVAILABLE" if resolved_list else "NO_QUALIFYING_TRADES",
        "holding_sessions": holding_sessions,
        "round_trip_cost_bps": round_trip_cost_bps,
        "total_signals": len(records),
        "resolved_trades": len(resolved_list),
        "unresolved_or_excluded": excluded_cnt,
        "overall": _summarize_cohort(records),
        "cohorts": cohorts,
        "disclosures": list(SCANNER_DISCLOSURES),
    }
