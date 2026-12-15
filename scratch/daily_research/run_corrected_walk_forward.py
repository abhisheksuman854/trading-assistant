#!/usr/bin/env python3
"""
502-Session Corrected Daily Breakout Walk-Forward Benchmark (Offline Research Only).

Reads ISIN-keyed NSE CM EQ data and NSE Index data from:
  /tmp/tradelens_public_data/daily_research_500_sessions/
Writes all outputs under:
  /tmp/tradelens_public_data/daily_research_500_sessions/benchmark/

Does NOT modify any production code, databases, or existing datasets.
"""

from __future__ import annotations

import csv
import json
import math
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _default_research_root() -> Path:
    raw = str(os.environ.get("TRADELENS_RESEARCH_DATA_ROOT", "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "Library" / "Application Support" / "TradeLens AI" / "research"


ARCHIVE_DIR = _default_research_root() / "archive_502"
BENCH_DIR = ARCHIVE_DIR / "benchmark"


def load_indices(path: Path) -> Tuple[List[str], Dict[str, Dict[str, float]]]:
    bars_by_date: Dict[str, Dict[str, float]] = {}
    with path.open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r["index_name"].strip() == "Nifty 50":
                bars_by_date[r["date"].strip()] = {
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                }
    all_dates = sorted(bars_by_date.keys())
    return all_dates, bars_by_date


def classify_nifty_regimes(
    all_dates: List[str], nifty_by_date: Dict[str, Dict[str, float]]
) -> Dict[str, str]:
    """
    Lookahead-free k=2 confirmed pivot regime classifier.
    Returns one of: UPTREND, DOWNTREND, SIDEWAYS, TRANSITION, INSUFFICIENT_PIVOTS.
    """
    bars = [nifty_by_date[d] for d in all_dates]
    sh: List[Tuple[int, float]] = []
    sl: List[Tuple[int, float]] = []
    base_reg: List[str] = []

    for t in range(len(bars)):
        j = t - 2
        if j >= 2:
            if (
                bars[j]["high"] > bars[j - 1]["high"]
                and bars[j]["high"] > bars[j - 2]["high"]
                and bars[j]["high"] > bars[j + 1]["high"]
                and bars[j]["high"] > bars[j + 2]["high"]
            ):
                sh.append((j, bars[j]["high"]))
            if (
                bars[j]["low"] < bars[j - 1]["low"]
                and bars[j]["low"] < bars[j - 2]["low"]
                and bars[j]["low"] < bars[j + 1]["low"]
                and bars[j]["low"] < bars[j + 2]["low"]
            ):
                sl.append((j, bars[j]["low"]))

        if len(sh) >= 2 and len(sl) >= 2:
            h1, h2 = sh[-2][1], sh[-1][1]
            l1, l2 = sl[-2][1], sl[-1][1]
            if h2 > h1 * 1.001 and l2 > l1 * 1.001:
                reg = "UPTREND"
            elif h2 < h1 * 0.999 and l2 < l1 * 0.999:
                reg = "DOWNTREND"
            else:
                reg = "SIDEWAYS"
        else:
            reg = "INSUFFICIENT_PIVOTS"
        base_reg.append(reg)

    # Mark TRANSITION strictly causally when regime changes from t-1 to t (for t, t+1)
    final_map: Dict[str, str] = {}
    last_change_t = -999
    for t, d in enumerate(all_dates):
        if t > 0 and base_reg[t] != base_reg[t - 1] and base_reg[t - 1] != "INSUFFICIENT_PIVOTS":
            last_change_t = t
        if 0 <= (t - last_change_t) <= 1 and base_reg[t] != "INSUFFICIENT_PIVOTS":
            final_map[d] = "TRANSITION"
        else:
            final_map[d] = base_reg[t]
    return final_map


def load_isin_bars(
    cm_isin_csv: Path, all_dates: List[str]
) -> Tuple[Dict[str, Dict[str, Dict[str, Any]]], Dict[str, List[Tuple[str, str, float]]], List[Dict[str, Any]]]:
    """
    Loads ISIN-keyed EQ bars indexed by date, plus detects unverified >35% overnight
    price discontinuities (e.g. unadjusted splits/bonuses/demergers) to exclude their
    [-20, +10]-session windows.
    """
    date_to_idx = {d: i for i, d in enumerate(all_dates)}
    bars_by_isin_date: Dict[str, Dict[str, Dict[str, Any]]] = defaultdict(dict)
    ordered_by_isin: Dict[str, List[Tuple[str, float, float]]] = defaultdict(list)

    with cm_isin_csv.open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            dt = r["date"]
            if dt not in date_to_idx:
                continue
            isin = r["isin"]
            o = float(r["open"])
            h = float(r["high"])
            l = float(r["low"])
            c = float(r["close"])
            if o <= 0 or h < l or o > h or o < l or c > h or c < l:
                continue
            rec = {
                "date": dt,
                "isin": isin,
                "symbol": r["symbol"],
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": int(r["volume"]),
                "turnover": float(r["turnover"]),
            }
            bars_by_isin_date[isin][dt] = rec
            ordered_by_isin[isin].append((dt, o, c))

    ca_exclusions: List[Dict[str, Any]] = []
    excluded_windows: Dict[str, List[Tuple[int, int]]] = defaultdict(list)

    for isin, seq in ordered_by_isin.items():
        seq.sort(key=lambda x: x[0])
        for k in range(1, len(seq)):
            p_dt, _, p_c = seq[k - 1]
            c_dt, c_o, _ = seq[k]
            if p_c > 0 and abs(c_o - p_c) / p_c > 0.35:
                idx = date_to_idx[c_dt]
                excluded_windows[isin].append((max(0, idx - 20), min(len(all_dates) - 1, idx + 10)))
                ca_exclusions.append({
                    "isin": isin,
                    "symbol": bars_by_isin_date[isin][c_dt]["symbol"],
                    "discontinuity_date": c_dt,
                    "prev_date": p_dt,
                    "prev_close": p_c,
                    "open": c_o,
                    "pct_jump": round((c_o - p_c) / p_c * 100.0, 2),
                })

    return bars_by_isin_date, excluded_windows, ca_exclusions


def is_in_excluded_window(isin: str, t_idx: int, excluded_windows: Dict[str, List[Tuple[int, int]]]) -> bool:
    for lo, hi in excluded_windows.get(isin, []):
        if lo <= t_idx <= hi:
            return True
    return False


def compute_trailing_atr(bars: List[Dict[str, Any]], period: int = 14) -> Optional[float]:
    if len(bars) < period + 1:
        return None
    trs: List[float] = []
    # Use last `period` true ranges ending at bars[-1]
    start = len(bars) - period
    for i in range(start, len(bars)):
        b = bars[i]
        pc = bars[i - 1]["close"]
        trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    return sum(trs) / period


def evaluate_bar_exit(
    bar: Dict[str, Any], sl: float, tgt: float, is_entry_bar: bool
) -> Tuple[Optional[str], Optional[float]]:
    """
    Deterministic single-bar exit rule:
    - On k > entry_bar: if open <= sl -> LOSS at open; if open >= tgt -> WIN at open.
    - Otherwise check low <= sl (stop-first if both touched), then high >= tgt.
    """
    if not is_entry_bar:
        if bar["open"] <= sl:
            return "LOSS", bar["open"]
        if bar["open"] >= tgt:
            return "WIN", bar["open"]
    if bar["low"] <= sl:
        return "LOSS", sl
    if bar["high"] >= tgt:
        return "WIN", tgt
    return None, None


def run_portfolio_simulation(
    all_dates: List[str],
    bars_by_isin_date: Dict[str, Dict[str, Dict[str, Any]]],
    excluded_windows: Dict[str, List[Tuple[int, int]]],
    reg_map: Dict[str, str],
    start_idx: int,
    end_idx: int,
    enhanced: bool = False,
    regime_gate: Optional[str] = None,
    cost_bps: float = 10.0,
    max_slots: int = 10,
    initial_capital: float = 1_000_000.0,
    purge_tail_sessions: int = 0,
    record_snapshots: bool = False,
) -> Dict[str, Any]:
    """
    Runs a capital-constrained MTM portfolio simulation from all_dates[start_idx..end_idx].
    If purge_tail_sessions > 0, no new signals are entered in the last `purge_tail_sessions`
    of the window so trades resolve cleanly inside the fold.
    """
    half_cost = (cost_bps / 2.0) / 10000.0
    cash = initial_capital
    open_pos: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []
    rejected_capacity: List[Dict[str, Any]] = []
    daily_equity: List[Dict[str, Any]] = []
    universe_snapshots: Dict[str, List[str]] = {}
    ca_blocked_signals = 0
    missing_next_bar_skips = 0
    total_turnover_traded = 0.0

    last_signal_t = end_idx - 1 - purge_tail_sessions

    for t in range(start_idx, end_idx + 1):
        d = all_dates[t]

        # 1. Process exits on today's bar `d` for positions already open (entry_idx < t)
        # Note: positions entered at today's open (entry_idx == t) are evaluated below after entry.
        still_open: List[Dict[str, Any]] = []
        for p in open_pos:
            isin = p["isin"]
            bar = bars_by_isin_date[isin].get(d)
            if bar is None:
                p["stale_days"] += 1
                # Check if horizon expired while suspended
                if t >= p["max_exit_idx"]:
                    p["status"] = "UNRESOLVED_SUSPENDED"
                    still_open.append(p)
                else:
                    still_open.append(p)
                continue

            p["last_price"] = bar["close"]
            p["last_price_date"] = d
            p["stale_days"] = 0
            p["mfe_pct"] = max(p["mfe_pct"], (bar["high"] - p["entry_price"]) / p["entry_price"] * 100.0)
            p["mae_pct"] = min(p["mae_pct"], (bar["low"] - p["entry_price"]) / p["entry_price"] * 100.0)

            outcome, exit_p = evaluate_bar_exit(bar, p["sl"], p["tgt"], is_entry_bar=False)
            if outcome is None and t >= p["max_exit_idx"]:
                outcome = "EXPIRED_HORIZON"
                exit_p = bar["close"]

            if outcome is not None and exit_p is not None:
                gross_proceeds = p["shares"] * exit_p
                net_proceeds = gross_proceeds * (1.0 - half_cost)
                cash += net_proceeds
                total_turnover_traded += gross_proceeds
                net_ret_pct = (net_proceeds - p["cost_basis"]) / p["cost_basis"] * 100.0
                closed_trades.append({
                    "isin": isin,
                    "symbol": p["symbol"],
                    "signal_date": p["signal_date"],
                    "entry_date": p["entry_date"],
                    "exit_date": d,
                    "entry_price": p["entry_price"],
                    "exit_price": exit_p,
                    "sl": p["sl"],
                    "tgt": p["tgt"],
                    "holding_bars": t - p["entry_idx"] + 1,
                    "regime": p["regime"],
                    "outcome": outcome,
                    "net_ret_pct": net_ret_pct,
                    "mfe_pct": round(p["mfe_pct"], 4),
                    "mae_pct": round(p["mae_pct"], 4),
                })
            else:
                still_open.append(p)
        open_pos = still_open

        # 2. Enter pending signals scheduled for today's open (t)
        if t > start_idx:
            # Signals generated on t-1 are stored in pending_signals_for_t
            pass

        # Actually, let's execute pending entries from t-1 BEFORE step 1?
        # Wait: at date t, entries happen at Open[t] and can hit SL/Target on bar t itself!
        # Let's structure the loop cleanly:
        # At date t:
        #   (A) Open pending signals from t-1 at Open[t], then evaluate bar t for ALL open positions (with is_entry_bar=True for newly opened, False for carried).
        #   (B) Mark-to-market at Close[t].
        #   (C) After Close[t], scan universe on closed bar t to queue signals for Open[t+1].
        # Let's rewrite steps 1-3 in this exact chronological order!
        break

    # Clean chronological implementation
    cash = initial_capital
    open_pos = []
    closed_trades = []
    rejected_capacity = []
    daily_equity = []
    universe_snapshots = {}
    ca_blocked_signals = 0
    missing_next_bar_skips = 0
    total_turnover_traded = 0.0
    pending_signals: List[Dict[str, Any]] = []

    for t in range(start_idx, end_idx + 1):
        d = all_dates[t]

        # (A) Open pending signals from t-1 at Open[t]
        open_isins = {p["isin"] for p in open_pos}
        for sig in pending_signals:
            isin = sig["isin"]
            if isin in open_isins:
                continue
            bar = bars_by_isin_date[isin].get(d)
            if bar is None or bar["open"] <= 0:
                missing_next_bar_skips += 1
                continue
            if len(open_pos) >= max_slots:
                rejected_capacity.append({"signal_date": sig["signal_date"], "isin": isin, "symbol": sig["symbol"]})
                continue

            # MTM equity estimate at open using previous mark for open positions
            est_eq = cash + sum(p["shares"] * p["last_price"] for p in open_pos)
            target_alloc = est_eq / max_slots
            alloc = min(cash, target_alloc)
            if alloc <= 1.0:
                rejected_capacity.append({"signal_date": sig["signal_date"], "isin": isin, "symbol": sig["symbol"]})
                continue

            entry_p = bar["open"]
            gross_alloc = alloc / (1.0 + half_cost)
            shares = gross_alloc / entry_p
            cash -= alloc
            total_turnover_traded += gross_alloc

            sl = entry_p - 1.0 * sig["atr"]
            tgt = entry_p + 2.0 * sig["atr"]
            open_pos.append({
                "isin": isin,
                "symbol": bar["symbol"],
                "signal_date": sig["signal_date"],
                "entry_date": d,
                "entry_idx": t,
                "max_exit_idx": min(t + 9, end_idx) if purge_tail_sessions > 0 else t + 9,
                "entry_price": entry_p,
                "sl": sl,
                "tgt": tgt,
                "shares": shares,
                "cost_basis": alloc,
                "last_price": entry_p,
                "last_price_date": d,
                "stale_days": 0,
                "regime": sig["regime"],
                "mfe_pct": 0.0,
                "mae_pct": 0.0,
                "just_entered": True,
                "status": "OPEN",
            })
            open_isins.add(isin)

        # (B) Evaluate bar `d` for all open positions
        still_open = []
        for p in open_pos:
            isin = p["isin"]
            is_new = p.pop("just_entered", False)
            bar = bars_by_isin_date[isin].get(d)
            if bar is None:
                p["stale_days"] += 1
                if t >= p["max_exit_idx"]:
                    p["status"] = "UNRESOLVED_SUSPENDED"
                still_open.append(p)
                continue

            p["last_price"] = bar["close"]
            p["last_price_date"] = d
            p["stale_days"] = 0
            p["mfe_pct"] = max(p["mfe_pct"], (bar["high"] - p["entry_price"]) / p["entry_price"] * 100.0)
            p["mae_pct"] = min(p["mae_pct"], (bar["low"] - p["entry_price"]) / p["entry_price"] * 100.0)

            outcome, exit_p = evaluate_bar_exit(bar, p["sl"], p["tgt"], is_entry_bar=is_new)
            if outcome is None and t >= p["max_exit_idx"]:
                outcome = "EXPIRED_HORIZON"
                exit_p = bar["close"]

            if outcome is not None and exit_p is not None:
                gross_proceeds = p["shares"] * exit_p
                net_proceeds = gross_proceeds * (1.0 - half_cost)
                cash += net_proceeds
                total_turnover_traded += gross_proceeds
                net_ret_pct = (net_proceeds - p["cost_basis"]) / p["cost_basis"] * 100.0
                closed_trades.append({
                    "isin": isin,
                    "symbol": p["symbol"],
                    "signal_date": p["signal_date"],
                    "entry_date": p["entry_date"],
                    "exit_date": d,
                    "entry_price": round(p["entry_price"], 4),
                    "exit_price": round(exit_p, 4),
                    "sl": round(p["sl"], 4),
                    "tgt": round(p["tgt"], 4),
                    "holding_bars": t - p["entry_idx"] + 1,
                    "regime": p["regime"],
                    "outcome": outcome,
                    "net_ret_pct": net_ret_pct,
                    "mfe_pct": round(p["mfe_pct"], 4),
                    "mae_pct": round(p["mae_pct"], 4),
                })
            else:
                still_open.append(p)
        open_pos = still_open

        # (C) Daily MTM valuation at Close[d]
        pos_val = sum(p["shares"] * p["last_price"] for p in open_pos)
        eq = cash + pos_val
        daily_equity.append({
            "date": d,
            "equity": round(eq, 2),
            "cash": round(cash, 2),
            "open_positions": len(open_pos),
            "exposure_pct": round(pos_val / eq * 100.0, 2) if eq > 0 else 0.0,
            "regime": reg_map[d],
        })

        # (D) After Close[d], build point-in-time Top-100 universe and scan for signals for Open[t+1]
        pending_signals = []
        if t <= last_signal_t and t >= 20:
            reg_t = reg_map[d]
            if regime_gate is not None and reg_t != regime_gate:
                continue

            # Point-in-time Top-100 eligible EQ ISINs using strictly [t-20 : t]
            eligible: List[Tuple[float, str, str]] = []
            for isin, date_map in bars_by_isin_date.items():
                if d not in date_map:
                    continue
                if is_in_excluded_window(isin, t, excluded_windows):
                    continue
                hist_20 = [date_map[all_dates[k]] for k in range(t - 20, t) if all_dates[k] in date_map]
                if len(hist_20) < 18:
                    continue
                avg_turn = sum(x["turnover"] for x in hist_20) / len(hist_20)
                eligible.append((avg_turn, date_map[d]["symbol"], isin))

            eligible.sort(key=lambda x: (-x[0], x[1]))
            top100 = eligible[:100]
            if record_snapshots:
                universe_snapshots[d] = [x[2] for x in top100]

            for avg_turn, sym, isin in top100:
                date_map = bars_by_isin_date[isin]
                cur = date_map[d]
                hist_20 = [date_map[all_dates[k]] for k in range(t - 20, t) if all_dates[k] in date_map]
                prev_20_high = max(x["high"] for x in hist_20)
                if cur["close"] <= prev_20_high:
                    continue

                if enhanced:
                    rng = cur["high"] - cur["low"]
                    if rng <= 0:
                        continue
                    br = abs(cur["close"] - cur["open"]) / rng
                    cl = (cur["close"] - cur["low"]) / rng
                    avg_vol = sum(x["volume"] for x in hist_20) / len(hist_20)
                    if br < 0.45 or cl < 0.65 or avg_vol <= 0 or cur["volume"] < 1.2 * avg_vol:
                        continue

                # ATR(14) strictly using closed bars <= t
                atr_bars = [date_map[all_dates[k]] for k in range(max(0, t - 20), t + 1) if all_dates[k] in date_map]
                atr = compute_trailing_atr(atr_bars, 14)
                if not atr or atr <= 0:
                    continue

                pending_signals.append({
                    "isin": isin,
                    "symbol": sym,
                    "signal_date": d,
                    "atr": atr,
                    "regime": reg_t,
                    "avg_turn": avg_turn,
                })

    # Compute portfolio & trade statistics
    eq_vals = [x["equity"] for x in daily_equity]
    peak = initial_capital
    max_dd = 0.0
    daily_rets = []
    for i, eq in enumerate(eq_vals):
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100.0)
        if i > 0 and eq_vals[i - 1] > 0:
            daily_rets.append((eq - eq_vals[i - 1]) / eq_vals[i - 1])

    ann_vol = (
        math.sqrt(sum((r - sum(daily_rets) / len(daily_rets)) ** 2 for r in daily_rets) / (len(daily_rets) - 1))
        * math.sqrt(252)
        * 100.0
        if len(daily_rets) > 1
        else 0.0
    )

    n = len(closed_trades)
    wins = [x["net_ret_pct"] for x in closed_trades if x["net_ret_pct"] > 0]
    losses = [x["net_ret_pct"] for x in closed_trades if x["net_ret_pct"] <= 0]
    wr = (len(wins) / n * 100.0) if n else None
    exp = (sum(x["net_ret_pct"] for x in closed_trades) / n) if n else None
    se_exp = (
        math.sqrt(sum((x["net_ret_pct"] - exp) ** 2 for x in closed_trades) / (n - 1)) / math.sqrt(n)
        if n > 1 and exp is not None
        else None
    )
    gp = sum(wins)
    gl = abs(sum(losses))

    unresolved_report = [
        {
            "isin": p["isin"],
            "symbol": p["symbol"],
            "entry_date": p["entry_date"],
            "last_price": p["last_price"],
            "last_price_date": p["last_price_date"],
            "stale_days": p["stale_days"],
            "capital_tied_up": round(p["shares"] * p["last_price"], 2),
            "status": p["status"],
        }
        for p in open_pos
    ]

    return {
        "summary": {
            "sessions": len(daily_equity),
            "start_date": all_dates[start_idx],
            "end_date": all_dates[end_idx],
            "signals_executed": n + len(open_pos),
            "closed_trades": n,
            "unresolved_open": len(open_pos),
            "skipped_capacity": len(rejected_capacity),
            "skipped_missing_next_bar": missing_next_bar_skips,
            "win_rate_pct": round(wr, 2) if wr is not None else None,
            "expectancy_pct": round(exp, 4) if exp is not None else None,
            "expectancy_se_pct": round(se_exp, 4) if se_exp is not None else None,
            "profit_factor": round(gp / gl, 3) if gl > 0 else None,
            "avg_win_pct": round(sum(wins) / len(wins), 4) if wins else None,
            "avg_loss_pct": round(sum(losses) / len(losses), 4) if losses else None,
            "avg_holding_bars": round(sum(x["holding_bars"] for x in closed_trades) / n, 2) if n else None,
            "portfolio_return_pct": round((eq_vals[-1] - initial_capital) / initial_capital * 100.0, 3) if eq_vals else 0.0,
            "portfolio_max_drawdown_pct": round(max_dd, 3),
            "annualized_vol_pct": round(ann_vol, 2),
            "avg_exposure_pct": round(sum(x["exposure_pct"] for x in daily_equity) / len(daily_equity), 2) if daily_equity else 0.0,
            "total_turnover_inr": round(total_turnover_traded, 2),
        },
        "closed_trades": closed_trades,
        "unresolved_positions": unresolved_report,
        "daily_equity": daily_equity,
        "universe_snapshots": universe_snapshots,
    }


def main() -> None:
    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    all_dates, nifty_by_date = load_indices(ARCHIVE_DIR / "normalized/indices_daily.csv")
    reg_map = classify_nifty_regimes(all_dates, nifty_by_date)
    bars_by_isin_date, excluded_windows, ca_exclusions = load_isin_bars(
        BENCH_DIR / "cm_eq_isin_502.csv", all_dates
    )

    # Exact pre-specified fold boundaries:
    # Warm-up: 0..61 (62 sessions: 2024-12-02 to 2025-02-28)
    # 11 non-overlapping 40-session OOS folds: 62..501 (440 sessions)
    warmup_end = 61
    folds = []
    for k in range(11):
        s_i = 62 + k * 40
        e_i = s_i + 39
        folds.append({
            "fold": k + 1,
            "start_idx": s_i,
            "end_idx": e_i,
            "start_date": all_dates[s_i],
            "end_date": all_dates[e_i],
        })

    variants = [
        ("A_Baseline", False, None),
        ("B_Enhanced", True, None),
        ("C_Baseline_Uptrend", False, "UPTREND"),
        ("D_Enhanced_Uptrend", True, "UPTREND"),
    ]

    results: Dict[str, Any] = {
        "sessions_total": len(all_dates),
        "warmup": {"start_date": all_dates[0], "end_date": all_dates[warmup_end], "sessions": warmup_end + 1},
        "folds": folds,
        "corporate_action_exclusions": {
            "events_count": len(ca_exclusions),
            "unique_isins_affected": len({x["isin"] for x in ca_exclusions}),
            "sample_events": ca_exclusions[:15],
        },
        "continuous_oos": {},
        "fold_level": {},
        "cost_sensitivity": {},
        "regime_breakdown": {},
    }

    for name, enh, gate in variants:
        cont = run_portfolio_simulation(
            all_dates,
            bars_by_isin_date,
            excluded_windows,
            reg_map,
            start_idx=62,
            end_idx=501,
            enhanced=enh,
            regime_gate=gate,
            cost_bps=10.0,
            record_snapshots=(name == "A_Baseline"),
        )
        results["continuous_oos"][name] = cont["summary"]

        # Regime breakdown across continuous OOS closed trades
        by_reg: Dict[str, List[float]] = defaultdict(list)
        for tr in cont["closed_trades"]:
            by_reg[tr["regime"]].append(tr["net_ret_pct"])
        results["regime_breakdown"][name] = {
            r: {
                "trades": len(vals),
                "win_rate_pct": round(sum(1 for v in vals if v > 0) / len(vals) * 100.0, 2),
                "expectancy_pct": round(sum(vals) / len(vals), 4),
            }
            for r, vals in sorted(by_reg.items())
        }

        # Top-winner sensitivity
        if cont["closed_trades"]:
            top_tr = max(cont["closed_trades"], key=lambda x: x["net_ret_pct"])
            rem = [x["net_ret_pct"] for x in cont["closed_trades"] if x is not top_tr]
            results["continuous_oos"][name]["excl_top1_winner"] = {
                "removed": f"{top_tr['symbol']} ({top_tr['signal_date']}, {top_tr['net_ret_pct']:.2f}%)",
                "expectancy_pct": round(sum(rem) / len(rem), 4) if rem else None,
            }

        # Save equity curve and sample trades for A & B
        (BENCH_DIR / f"equity_curve_{name}.json").write_text(json.dumps(cont["daily_equity"], indent=2))
        (BENCH_DIR / f"trades_{name}.json").write_text(json.dumps(cont["closed_trades"], indent=2))
        if cont["universe_snapshots"]:
            (BENCH_DIR / "universe_snapshots.json").write_text(json.dumps(cont["universe_snapshots"]))

        # Standalone fold-level evaluation (10-session purge at fold end)
        fold_res = []
        for f in folds:
            fr = run_portfolio_simulation(
                all_dates,
                bars_by_isin_date,
                excluded_windows,
                reg_map,
                start_idx=f["start_idx"],
                end_idx=f["end_idx"],
                enhanced=enh,
                regime_gate=gate,
                cost_bps=10.0,
                purge_tail_sessions=10,
            )
            fold_res.append({"fold": f["fold"], **fr["summary"]})
        results["fold_level"][name] = fold_res

        # Cost sensitivity (20, 30, 50 bps)
        cs = {}
        for bps in (10.0, 20.0, 30.0, 50.0):
            cr = run_portfolio_simulation(
                all_dates,
                bars_by_isin_date,
                excluded_windows,
                reg_map,
                start_idx=62,
                end_idx=501,
                enhanced=enh,
                regime_gate=gate,
                cost_bps=bps,
            )
            cs[f"{int(bps)}bps"] = {
                "portfolio_return_pct": cr["summary"]["portfolio_return_pct"],
                "expectancy_pct": cr["summary"]["expectancy_pct"],
            }
        results["cost_sensitivity"][name] = cs

    (BENCH_DIR / "walk_forward_results.json").write_text(json.dumps(results, indent=2))
    print("Continuous OOS Summary:")
    print(json.dumps(results["continuous_oos"], indent=2))


if __name__ == "__main__":
    main()
