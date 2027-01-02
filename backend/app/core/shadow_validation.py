"""Shadow validation diagnostics for Phase 2D-B.

Provides strictly descriptive, read-only diagnostics without modifying
production strategy decisions, ranking weights, or the original walk-forward
baseline metrics:
- Decision-cohort separation (BUY, WATCH, NO_TRADE, INSUFFICIENT_HISTORY, UNAVAILABLE)
- Same-symbol overlapping holding window diagnostics
- Daily equal-weight mark-to-market portfolio shadow simulation
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

DECISION_COHORTS: Tuple[str, ...] = (
    "BUY",
    "WATCH",
    "NO_TRADE",
    "INSUFFICIENT_HISTORY",
    "UNAVAILABLE",
)


def _cohort_metrics(
    cohort_name: str,
    resolved: Sequence[Mapping[str, Any]],
    unresolved: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    res_n = len(resolved)
    unres_n = len(unresolved)
    total_n = res_n + unres_n

    if cohort_name == "BUY" and res_n == 0:
        status = "INSUFFICIENT_BUY_HISTORY"
    elif res_n > 0:
        status = "AVAILABLE"
    elif total_n > 0:
        status = "UNRESOLVED_ONLY"
    else:
        status = "NO_SIGNALS"

    unique_symbols = len({str(r.get("symbol") or "") for r in list(resolved) + list(unresolved) if r.get("symbol")})
    unique_dates = len({str(r.get("signal_date") or "") for r in list(resolved) + list(unresolved) if r.get("signal_date")})

    if res_n == 0:
        return {
            "cohort": cohort_name,
            "status": status,
            "total_signals": total_n,
            "resolved_signals": 0,
            "unresolved_signals": unres_n,
            "win_rate_pct": None,
            "avg_gross_return_pct": None,
            "median_gross_return_pct": None,
            "avg_net_return_pct": None,
            "median_net_return_pct": None,
            "profit_factor": None,
            "profit_factor_status": "NO_RESOLVED_TRADES",
            "unique_symbols": unique_symbols,
            "unique_signal_dates": unique_dates,
            "note": (
                "No resolved BUY-eligible signals in this historical window; never substitute WATCH for BUY."
                if cohort_name == "BUY"
                else None
            ),
        }

    grosses = [float(r["gross_return_pct"]) for r in resolved]
    nets = [float(r["net_return_pct"]) for r in resolved]
    wins = sum(1 for x in nets if x > 0)
    gross_profit = sum(x for x in nets if x > 0)
    gross_loss = abs(sum(x for x in nets if x < 0))
    if gross_loss > 0:
        pf: Optional[float] = round(gross_profit / gross_loss, 4)
        pf_status = "CALCULATED"
    elif gross_profit > 0:
        pf = None
        pf_status = "INFINITE_NO_LOSSES"
    else:
        pf = 0.0
        pf_status = "ZERO_PROFIT_AND_LOSS"

    return {
        "cohort": cohort_name,
        "status": status,
        "total_signals": total_n,
        "resolved_signals": res_n,
        "unresolved_signals": unres_n,
        "win_rate_pct": round((wins / res_n) * 100.0, 2),
        "avg_gross_return_pct": round(statistics.mean(grosses), 4),
        "median_gross_return_pct": round(statistics.median(grosses), 4),
        "avg_net_return_pct": round(statistics.mean(nets), 4),
        "median_net_return_pct": round(statistics.median(nets), 4),
        "profit_factor": pf,
        "profit_factor_status": pf_status,
        "unique_symbols": unique_symbols,
        "unique_signal_dates": unique_dates,
        "note": None,
    }


def compute_decision_cohort_diagnostics(
    resolved_trades: Sequence[Mapping[str, Any]],
    unresolved_records: Sequence[Mapping[str, Any]] = (),
) -> Dict[str, Any]:
    """Separate signal-time BUY, WATCH, NO_TRADE, INSUFFICIENT_HISTORY, and UNAVAILABLE cohorts."""
    res_by_cohort: Dict[str, List[Mapping[str, Any]]] = {c: [] for c in DECISION_COHORTS}
    unres_by_cohort: Dict[str, List[Mapping[str, Any]]] = {c: [] for c in DECISION_COHORTS}

    for tr in resolved_trades:
        dec = str(tr.get("decision") or "UNAVAILABLE").upper()
        key = dec if dec in res_by_cohort else "UNAVAILABLE"
        res_by_cohort[key].append(tr)

    for ur in unresolved_records:
        dec = str(ur.get("decision") or "UNAVAILABLE").upper()
        key = dec if dec in unres_by_cohort else "UNAVAILABLE"
        unres_by_cohort[key].append(ur)

    cohorts = {
        c: _cohort_metrics(c, res_by_cohort[c], unres_by_cohort[c])
        for c in DECISION_COHORTS
    }

    return {
        "methodology": "POINT_IN_TIME_SIGNAL_DATE_DECISION_CLASSIFICATION",
        "buy_history_status": cohorts["BUY"]["status"],
        "substitutes_watch_for_buy": False,
        "unresolved_reasons": dict(Counter(str(u.get("reason") or "UNKNOWN") for u in unresolved_records)),
        "cohorts": cohorts,
    }


def compute_same_symbol_overlap_diagnostics(
    resolved_trades: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Identify repeated entries and overlapping holding windows for the same symbol."""
    by_symbol: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for tr in resolved_trades:
        sym = str(tr.get("symbol") or "UNKNOWN")
        by_symbol[sym].append(tr)

    repeated_symbols: List[Dict[str, Any]] = []
    overlapping_pairs: List[Dict[str, Any]] = []
    max_concurrent = 0
    dedup_shadow_trades: List[Mapping[str, Any]] = []

    for sym in sorted(by_symbol.keys()):
        rows = sorted(
            by_symbol[sym],
            key=lambda r: (str(r.get("entry_date") or ""), str(r.get("signal_date") or "")),
        )
        if len(rows) > 1:
            repeated_symbols.append({
                "symbol": sym,
                "count": len(rows),
                "signal_dates": [str(r.get("signal_date") or "") for r in rows],
            })

        # Pairwise overlap check using [entry_date, exit_date] inclusive intervals
        for i in range(len(rows)):
            ei = str(rows[i].get("entry_date") or "")
            xi = str(rows[i].get("exit_date") or "")
            for j in range(i + 1, len(rows)):
                ej = str(rows[j].get("entry_date") or "")
                xj = str(rows[j].get("exit_date") or "")
                if ei and xi and ej and xj and ej <= xi:
                    overlapping_pairs.append({
                        "symbol": sym,
                        "first_signal_date": str(rows[i].get("signal_date") or ""),
                        "first_holding_interval": f"{ei}..{xi}",
                        "second_signal_date": str(rows[j].get("signal_date") or ""),
                        "second_holding_interval": f"{ej}..{xj}",
                    })

        # Peak concurrent windows for this symbol via sweep line
        events: List[Tuple[str, int]] = []
        for r in rows:
            en = str(r.get("entry_date") or "")
            ex = str(r.get("exit_date") or "")
            if en and ex:
                events.append((en, 1))
                events.append((ex, -1))
        # Process entries (+1) before exits (-1) on the same date to count same-day overlap
        events.sort(key=lambda ev: (ev[0], -ev[1]))
        cur = 0
        for _, delta in events:
            cur += delta
            if cur > max_concurrent:
                max_concurrent = cur

        # Deterministic deduplicated shadow view: keep earliest entry while open
        last_exit = ""
        for r in rows:
            en = str(r.get("entry_date") or "")
            ex = str(r.get("exit_date") or "")
            if not last_exit or (en and en > last_exit):
                dedup_shadow_trades.append(r)
                last_exit = ex

    dedup_nets = [float(r["net_return_pct"]) for r in dedup_shadow_trades]
    dedup_wins = sum(1 for x in dedup_nets if x > 0)
    dedup_pos = sum(x for x in dedup_nets if x > 0)
    dedup_neg = abs(sum(x for x in dedup_nets if x < 0))
    dedup_pf: Optional[float] = (
        round(dedup_pos / dedup_neg, 4)
        if dedup_neg > 0
        else (None if dedup_pos > 0 else 0.0)
    )

    return {
        "total_trade_windows": len(resolved_trades),
        "unique_symbols": len(by_symbol),
        "symbols_with_repeated_entries_count": len(repeated_symbols),
        "symbols_with_repeated_entries": repeated_symbols[:25],
        "overlapping_same_symbol_pairs_count": len(overlapping_pairs),
        "overlapping_same_symbol_pairs_sample": overlapping_pairs[:25],
        "max_concurrent_same_symbol_windows": max_concurrent,
        "independence_warning": (
            "Overlapping same-symbol holding windows are NOT independent observations."
            if overlapping_pairs
            else "No overlapping same-symbol holding windows detected."
        ),
        "deduplicated_shadow_view": {
            "methodology": "GREEDY_EARLIEST_ENTRY_NO_SAME_SYMBOL_OVERLAP",
            "trade_count": len(dedup_shadow_trades),
            "dropped_overlapping_count": len(resolved_trades) - len(dedup_shadow_trades),
            "win_rate_pct": round((dedup_wins / len(dedup_shadow_trades)) * 100.0, 2) if dedup_shadow_trades else None,
            "avg_net_return_pct": round(statistics.mean(dedup_nets), 4) if dedup_nets else None,
            "median_net_return_pct": round(statistics.median(dedup_nets), 4) if dedup_nets else None,
            "profit_factor": dedup_pf,
        },
    }


def simulate_daily_equal_weight_portfolio(
    resolved_trades: Sequence[Mapping[str, Any]],
    ordered_dates: Sequence[str],
    bars_by_isin_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    *,
    round_trip_cost_bps: float = 20.0,
    unresolved_records: Sequence[Mapping[str, Any]] = (),
    sequential_trade_max_drawdown_pct: Optional[float] = None,
) -> Dict[str, Any]:
    """Descriptive daily equal-weight mark-to-market portfolio shadow simulation.

    Uses normalized unit equity (1.0) without inventing a currency capital amount.
    Applies round-trip transaction cost exactly once per completed trade on exit_date.
    """
    cost_frac = float(round_trip_cost_bps) / 10000.0
    excl_reasons = dict(Counter(str(u.get("reason") or "UNKNOWN") for u in unresolved_records))

    if not resolved_trades or not ordered_dates:
        return {
            "status": "NOT_AVAILABLE",
            "reason": "NO_RESOLVED_TRADES_OR_DATES",
            "capital_assumption": "NORMALIZED_UNIT_EQUITY_1.0_NO_CURRENCY_AMOUNT_INVENTED",
            "position_slot_limit": None,
            "excluded_or_unresolved_trades": len(unresolved_records),
            "excluded_reasons": excl_reasons,
            "baseline_comparison": {
                "sequential_trade_max_drawdown_pct": sequential_trade_max_drawdown_pct,
                "label": "TRADE_SEQUENCE_STATISTIC_NOT_PORTFOLIO_DRAWDOWN",
            },
        }

    min_entry = min(str(t["entry_date"]) for t in resolved_trades)
    max_exit = max(str(t["exit_date"]) for t in resolved_trades)
    active_dates = [d for d in ordered_dates if min_entry <= d <= max_exit]
    if not active_dates:
        return {
            "status": "NOT_AVAILABLE",
            "reason": "NO_OVERLAPPING_CALENDAR_DATES",
            "capital_assumption": "NORMALIZED_UNIT_EQUITY_1.0_NO_CURRENCY_AMOUNT_INVENTED",
            "position_slot_limit": None,
            "excluded_or_unresolved_trades": len(unresolved_records),
            "excluded_reasons": excl_reasons,
        }

    date_index = {d: i for i, d in enumerate(ordered_dates)}
    equity = 1.0
    peak_equity = 1.0
    max_dd_pct = 0.0
    max_simultaneous = 0
    days_open = 0
    missing_marks = 0
    cost_applied_count = 0
    daily_series: List[Dict[str, Any]] = []

    for d in active_dates:
        d_idx = date_index[d]
        prev_d = ordered_dates[d_idx - 1] if d_idx > 0 else None
        open_positions = [
            t for t in resolved_trades
            if str(t["entry_date"]) <= d <= str(t["exit_date"])
        ]
        n_open = len(open_positions)
        if n_open == 0:
            daily_series.append({
                "date": d,
                "open_positions": 0,
                "daily_return_pct": 0.0,
                "equity": round(equity, 6),
            })
            continue

        max_simultaneous = max(max_simultaneous, n_open)
        days_open += 1
        leg_returns: List[float] = []

        for t in open_positions:
            bmap = bars_by_isin_date.get(str(t["isin"]), {})
            cur_bar = bmap.get(d)
            if not cur_bar or cur_bar.get("close") is None:
                missing_marks += 1
                continue
            cur_close = float(cur_bar["close"])
            if cur_close <= 0:
                missing_marks += 1
                continue

            if d == str(t["entry_date"]):
                entry_open = float(cur_bar.get("open") or 0.0)
                if entry_open <= 0:
                    missing_marks += 1
                    continue
                leg_ret = (cur_close - entry_open) / entry_open
            else:
                prev_bar = bmap.get(prev_d) if prev_d else None
                prev_close = float(prev_bar["close"]) if prev_bar and prev_bar.get("close") is not None else 0.0
                if prev_close <= 0:
                    missing_marks += 1
                    continue
                leg_ret = (cur_close - prev_close) / prev_close

            if d == str(t["exit_date"]):
                leg_ret -= cost_frac
                cost_applied_count += 1

            leg_returns.append(leg_ret)

        if not leg_returns:
            return {
                "status": "NOT_AVAILABLE",
                "reason": "MISSING_DAILY_PRICE_MARKS",
                "missing_price_marks": missing_marks,
                "capital_assumption": "NORMALIZED_UNIT_EQUITY_1.0_NO_CURRENCY_AMOUNT_INVENTED",
                "position_slot_limit": None,
                "excluded_or_unresolved_trades": len(unresolved_records),
                "excluded_reasons": excl_reasons,
            }

        day_port_ret = sum(leg_returns) / len(leg_returns)
        equity = equity * (1.0 + day_port_ret)
        if equity > peak_equity:
            peak_equity = equity
        if peak_equity > 0:
            dd_pct = ((peak_equity - equity) / peak_equity) * 100.0
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

        daily_series.append({
            "date": d,
            "open_positions": n_open,
            "marked_positions": len(leg_returns),
            "daily_return_pct": round(day_port_ret * 100.0, 4),
            "equity": round(equity, 6),
        })

    return {
        "status": "AVAILABLE",
        "methodology": "DAILY_EQUAL_WEIGHT_MARK_TO_MARKET_DESCRIPTIVE_SHADOW",
        "capital_assumption": "NORMALIZED_UNIT_EQUITY_1.0_NO_CURRENCY_AMOUNT_INVENTED",
        "position_slot_limit": None,
        "cost_bps_per_completed_trade": float(round_trip_cost_bps),
        "cost_application": "APPLIED_ONCE_ON_EXIT_DATE",
        "cost_applied_trade_count": cost_applied_count,
        "max_simultaneous_positions": max_simultaneous,
        "days_with_open_positions": days_open,
        "total_calendar_sessions_covered": len(active_dates),
        "avg_exposure_utilization_pct": round((days_open / len(active_dates)) * 100.0, 2) if active_dates else 0.0,
        "missing_price_marks": missing_marks,
        "excluded_or_unresolved_trades": len(unresolved_records),
        "excluded_reasons": excl_reasons,
        "max_drawdown_pct": round(max_dd_pct, 4),
        "ending_equity_multiple": round(equity, 6),
        "daily_portfolio_returns": daily_series,
        "cumulative_equity_curve": [
            {"date": row["date"], "equity": row["equity"]} for row in daily_series
        ],
        "baseline_comparison": {
            "sequential_trade_max_drawdown_pct": sequential_trade_max_drawdown_pct,
            "label": "TRADE_SEQUENCE_STATISTIC_NOT_PORTFOLIO_DRAWDOWN",
        },
        "disclosure": (
            "Descriptive shadow simulation only; does not represent actual executable "
            "trading performance, slippage curves, or brokerage margin rules."
        ),
    }


def evaluate_sideways_counterfactual_shadow(
    sideways_candidates_evaluated: Sequence[Mapping[str, Any]],
    ordered_dates: Sequence[str],
    bars_by_isin_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    *,
    round_trip_cost_bps: float = 20.0,
) -> Dict[str, Any]:
    """Read-only counterfactual evaluator for hypothetical SIDEWAYS BUY rules.

    Evaluates what would have happened if the legacy RANGE-specific eligibility
    thresholds were applied to canonical SIDEWAYS historical candidates, strictly
    isolated from actual BUY cohorts.
    """
    thresholds = {
        "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
        "min_rs_20d_pct": 5.0,
        "min_delivery_pct": 45.0,
        "disqualifying_risk_flags_allowed": 0,
    }
    eligible_resolved: List[Mapping[str, Any]] = []
    eligible_unresolved: List[Mapping[str, Any]] = []
    total_sideways = len(sideways_candidates_evaluated)

    for rec in sideways_candidates_evaluated:
        if str(rec.get("market_regime") or "") != "SIDEWAYS":
            continue
        if str(rec.get("breakout_status") or "") != "CONFIRMED_20D_HIGH_BREAKOUT":
            continue
        risk_flags = rec.get("risk_flags") or []
        if len(risk_flags) > 0:
            continue
        rs_20d = rec.get("rs_20d")
        deliv_pct = rec.get("delivery_pct")
        if rs_20d is None or float(rs_20d) < 5.0:
            continue
        if deliv_pct is None or float(deliv_pct) < 45.0:
            continue
        if rec.get("resolved"):
            eligible_resolved.append(rec)
        else:
            eligible_unresolved.append(rec)

    res_n = len(eligible_resolved)
    unres_n = len(eligible_unresolved)
    hyp_total = res_n + unres_n

    if res_n == 0:
        return {
            "shadow_label": "SIDEWAYS_COUNTERFACTUAL_SHADOW",
            "is_actual_buy_trade": False,
            "disclaimer": "SHADOW ONLY — NOT A LIVE BUY SIGNAL",
            "status": "INSUFFICIENT_HISTORY",
            "thresholds": thresholds,
            "total_sideways_candidates_evaluated": total_sideways,
            "hypothetical_signals": hyp_total,
            "resolved_signals": 0,
            "unresolved_signals": unres_n,
            "win_rate_pct": None,
            "avg_gross_return_pct": None,
            "median_gross_return_pct": None,
            "avg_net_return_pct": None,
            "median_net_return_pct": None,
            "profit_factor": None,
            "profit_factor_status": "NO_RESOLVED_TRADES",
            "unique_symbols": len({str(r.get("symbol") or "") for r in eligible_unresolved if r.get("symbol")}),
            "unique_signal_dates": len({str(r.get("signal_date") or "") for r in eligible_unresolved if r.get("signal_date")}),
            "market_dates_covered": sorted({str(r.get("signal_date") or "") for r in eligible_unresolved if r.get("signal_date")}),
            "regime_coverage": ["SIDEWAYS"] if total_sideways > 0 else [],
            "same_symbol_overlap": None,
            "portfolio_simulation": None,
        }

    grosses = [float(r["gross_return_pct"]) for r in eligible_resolved]
    nets = [float(r["net_return_pct"]) for r in eligible_resolved]
    wins = sum(1 for x in nets if x > 0)
    gross_profit = sum(x for x in nets if x > 0)
    gross_loss = abs(sum(x for x in nets if x < 0))
    if gross_loss > 0:
        pf: Optional[float] = round(gross_profit / gross_loss, 4)
        pf_status = "CALCULATED"
    elif gross_profit > 0:
        pf = None
        pf_status = "INFINITE_NO_LOSSES"
    else:
        pf = 0.0
        pf_status = "ZERO_PROFIT_AND_LOSS"

    all_hyp = list(eligible_resolved) + list(eligible_unresolved)
    overlap = compute_same_symbol_overlap_diagnostics(eligible_resolved)
    port = simulate_daily_equal_weight_portfolio(
        eligible_resolved,
        ordered_dates,
        bars_by_isin_date,
        round_trip_cost_bps=round_trip_cost_bps,
        unresolved_records=eligible_unresolved,
    )

    return {
        "shadow_label": "SIDEWAYS_COUNTERFACTUAL_SHADOW",
        "is_actual_buy_trade": False,
        "disclaimer": "SHADOW ONLY — NOT A LIVE BUY SIGNAL",
        "status": "AVAILABLE",
        "thresholds": thresholds,
        "total_sideways_candidates_evaluated": total_sideways,
        "hypothetical_signals": hyp_total,
        "resolved_signals": res_n,
        "unresolved_signals": unres_n,
        "win_rate_pct": round((wins / res_n) * 100.0, 2),
        "avg_gross_return_pct": round(statistics.mean(grosses), 4),
        "median_gross_return_pct": round(statistics.median(grosses), 4),
        "avg_net_return_pct": round(statistics.mean(nets), 4),
        "median_net_return_pct": round(statistics.median(nets), 4),
        "profit_factor": pf,
        "profit_factor_status": pf_status,
        "unique_symbols": len({str(r.get("symbol") or "") for r in all_hyp if r.get("symbol")}),
        "unique_signal_dates": len({str(r.get("signal_date") or "") for r in all_hyp if r.get("signal_date")}),
        "market_dates_covered": sorted({str(r.get("signal_date") or "") for r in all_hyp if r.get("signal_date")}),
        "regime_coverage": ["SIDEWAYS"],
        "same_symbol_overlap": {
            "total_trade_windows": overlap["total_trade_windows"],
            "unique_symbols": overlap["unique_symbols"],
            "overlapping_same_symbol_pairs_count": overlap["overlapping_same_symbol_pairs_count"],
            "max_concurrent_same_symbol_windows": overlap["max_concurrent_same_symbol_windows"],
        },
        "portfolio_simulation": {
            "status": port.get("status"),
            "max_drawdown_pct": port.get("max_drawdown_pct"),
            "ending_equity_multiple": port.get("ending_equity_multiple"),
            "max_simultaneous_positions": port.get("max_simultaneous_positions"),
            "missing_price_marks": port.get("missing_price_marks"),
        },
    }

