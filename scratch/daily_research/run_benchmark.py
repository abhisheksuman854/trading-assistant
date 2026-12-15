#!/usr/bin/env python3
"""
Isolated Daily Historical Research Benchmark (Office Mac).

Reads normalized daily NSE Index, CM (EQ), and F&O datasets from
/tmp/tradelens_public_data/daily_research/normalized/ and runs Phase 4 & Phase 5
experiments without modifying any production code or databases.
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DATA_DIR = Path("/tmp/tradelens_public_data/daily_research/normalized")
OUT_JSON = Path("/tmp/tradelens_public_data/daily_research/benchmark_results.json")


def load_csv(path: Path) -> List[Dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def compute_atr(bars: List[Dict[str, Any]], period: int = 14) -> List[Optional[float]]:
    atrs: List[Optional[float]] = [None] * len(bars)
    trs: List[float] = []
    for i, b in enumerate(bars):
        if i == 0:
            tr = b["high"] - b["low"]
        else:
            pc = bars[i - 1]["close"]
            tr = max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc))
        trs.append(tr)
        if i >= period - 1:
            atrs[i] = sum(trs[i - period + 1 : i + 1]) / period
    return atrs


def analyze_candle_anatomy(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    atrs = compute_atr(bars, 14)
    counts = {
        "total_bars": len(bars),
        "zero_range_bars": 0,
        "bullish_pin_bar": 0,
        "bearish_pin_bar": 0,
        "doji": 0,
        "bullish_engulfing": 0,
        "bearish_engulfing": 0,
        "inside_bar": 0,
        "unstructured_candle": 0,
        "red_bullish_rejection": 0,
        "green_bearish_rejection": 0,
    }
    body_ratios, upper_ratios, lower_ratios, close_locs, range_atrs = [], [], [], [], []

    for i, b in enumerate(bars):
        o, h, l, c = b["open"], b["high"], b["low"], b["close"]
        rng = h - l
        if rng <= 0:
            counts["zero_range_bars"] += 1
            continue
        body = abs(c - o)
        u_wick = h - max(o, c)
        l_wick = min(o, c) - l
        br = body / rng
        ur = u_wick / rng
        lr = l_wick / rng
        cl = (c - l) / rng

        body_ratios.append(br)
        upper_ratios.append(ur)
        lower_ratios.append(lr)
        close_locs.append(cl)

        atr = atrs[i]
        if atr and atr > 0:
            ratr = rng / atr
            range_atrs.append(ratr)
            if ratr < 0.50 or (br < 0.25 and ur > 0.25 and lr > 0.25):
                counts["unstructured_candle"] += 1

        if lr >= 0.60 and br <= 0.30 and cl >= 0.65:
            counts["bullish_pin_bar"] += 1
            if c < o:
                counts["red_bullish_rejection"] += 1
        if ur >= 0.60 and br <= 0.30 and cl <= 0.35:
            counts["bearish_pin_bar"] += 1
            if c > o:
                counts["green_bearish_rejection"] += 1
        if br <= 0.10:
            counts["doji"] += 1

        if i > 0:
            p = bars[i - 1]
            p_body = abs(p["close"] - p["open"])
            if h <= p["high"] and l >= p["low"]:
                counts["inside_bar"] += 1
            if p["close"] < p["open"] and c > o and o <= p["close"] and c >= p["open"] and body > p_body:
                counts["bullish_engulfing"] += 1
            if p["close"] > p["open"] and c < o and o >= p["close"] and c <= p["open"] and body > p_body:
                counts["bearish_engulfing"] += 1

    def avg(xs: List[float]) -> Optional[float]:
        return round(sum(xs) / len(xs), 4) if xs else None

    return {
        "counts": counts,
        "averages": {
            "body_range_ratio": avg(body_ratios),
            "upper_wick_ratio": avg(upper_ratios),
            "lower_wick_ratio": avg(lower_ratios),
            "close_location": avg(close_locs),
            "range_atr_ratio": avg(range_atrs),
        },
    }


def analyze_structure_and_patterns(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Lookahead-free confirmed pivot detection (k=2 right-side bars).
    A pivot at index j is only added to confirmed_highs/lows at t = j + 2.
    """
    atrs = compute_atr(bars, 14)
    confirmed_highs: List[Tuple[int, float]] = []
    confirmed_lows: List[Tuple[int, float]] = []

    regime_counts = {"UPTREND": 0, "DOWNTREND": 0, "SIDEWAYS": 0, "INSUFFICIENT_PIVOTS": 0}
    bos_bull = 0
    bos_bear = 0
    choch_bull = 0
    choch_bear = 0
    breakout_failures = 0
    pivot_r1_rejections = 0
    pivot_s1_bounces = 0
    equal_body_pairs = 0
    bull_flags = 0
    bear_flags = 0
    m_patterns = 0
    w_patterns = 0

    regime_by_bar: List[str] = ["INSUFFICIENT_PIVOTS"] * len(bars)
    pending_breakout: Optional[Tuple[int, str, float]] = None  # (bar_idx, 'UP'|'DOWN', level)

    for t in range(len(bars)):
        # Confirm pivot at j = t - 2 using strictly closed bars <= t
        j = t - 2
        if j >= 2:
            if (
                bars[j]["high"] > bars[j - 1]["high"]
                and bars[j]["high"] > bars[j - 2]["high"]
                and bars[j]["high"] > bars[j + 1]["high"]
                and bars[j]["high"] > bars[j + 2]["high"]
            ):
                confirmed_highs.append((j, bars[j]["high"]))
            if (
                bars[j]["low"] < bars[j - 1]["low"]
                and bars[j]["low"] < bars[j - 2]["low"]
                and bars[j]["low"] < bars[j + 1]["low"]
                and bars[j]["low"] < bars[j + 2]["low"]
            ):
                confirmed_lows.append((j, bars[j]["low"]))

        # Regime classification from last 2 confirmed highs & lows
        if len(confirmed_highs) >= 2 and len(confirmed_lows) >= 2:
            h1, h2 = confirmed_highs[-2][1], confirmed_highs[-1][1]
            l1, l2 = confirmed_lows[-2][1], confirmed_lows[-1][1]
            if h2 > h1 * 1.001 and l2 > l1 * 1.001:
                reg = "UPTREND"
            elif h2 < h1 * 0.999 and l2 < l1 * 0.999:
                reg = "DOWNTREND"
            else:
                reg = "SIDEWAYS"
        else:
            reg = "INSUFFICIENT_PIVOTS"
        regime_by_bar[t] = reg
        regime_counts[reg] += 1

        c = bars[t]["close"]
        # Check pending breakout failure (within 1-3 bars)
        if pending_breakout is not None:
            b_idx, b_dir, b_lvl = pending_breakout
            if t - b_idx <= 3:
                if (b_dir == "UP" and c < b_lvl) or (b_dir == "DOWN" and c > b_lvl):
                    breakout_failures += 1
                    pending_breakout = None
            else:
                pending_breakout = None

        # BOS / CHoCH check on close[t] vs most recent confirmed swing
        if t > 0 and confirmed_highs and confirmed_lows:
            last_sh = confirmed_highs[-1][1]
            last_sl = confirmed_lows[-1][1]
            pc = bars[t - 1]["close"]
            if pc <= last_sh and c > last_sh:
                if reg == "UPTREND":
                    bos_bull += 1
                else:
                    choch_bull += 1
                pending_breakout = (t, "UP", last_sh)
            elif pc >= last_sl and c < last_sl:
                if reg == "DOWNTREND":
                    bos_bear += 1
                else:
                    choch_bear += 1
                pending_breakout = (t, "DOWN", last_sl)

        # Floor Pivot R1 rejection / S1 bounce from t-1
        if t > 0:
            p = bars[t - 1]
            pp = (p["high"] + p["low"] + p["close"]) / 3.0
            r1 = 2 * pp - p["low"]
            s1 = 2 * pp - p["high"]
            if bars[t]["high"] >= r1 and c < r1:
                pivot_r1_rejections += 1
            if bars[t]["low"] <= s1 and c > s1:
                pivot_s1_bounces += 1

            # Equal-body candle pairs
            b1 = abs(p["close"] - p["open"])
            b2 = abs(bars[t]["close"] - bars[t]["open"])
            r1_rng = p["high"] - p["low"]
            r2_rng = bars[t]["high"] - bars[t]["low"]
            if r1_rng > 0 and r2_rng > 0 and max(b1, b2) > 0:
                if (b1 / r1_rng) >= 0.55 and (b2 / r2_rng) >= 0.55 and abs(b1 - b2) / max(b1, b2) <= 0.15:
                    equal_body_pairs += 1

        # Bull / Bear Flag (5-bar impulse >= 1.5*ATR, 4-bar tight flag <= 0.65*impulse, breakout on t)
        atr = atrs[t]
        if t >= 10 and atr and atr > 0:
            imp_start = bars[t - 9]["close"]
            imp_end = bars[t - 4]["close"]
            imp_move = imp_end - imp_start
            flag_high = max(b["high"] for b in bars[t - 4 : t])
            flag_low = min(b["low"] for b in bars[t - 4 : t])
            flag_rng = flag_high - flag_low
            if imp_move >= 1.5 * atr and flag_rng <= 0.65 * imp_move and c > flag_high:
                bull_flags += 1
            elif -imp_move >= 1.5 * atr and flag_rng <= 0.65 * abs(imp_move) and c < flag_low:
                bear_flags += 1

        # M / W check (last 2 confirmed highs within 1.0%, intervening low neckline broken)
        if len(confirmed_highs) >= 2 and confirmed_lows:
            (i1, sh1), (i2, sh2) = confirmed_highs[-2], confirmed_highs[-1]
            if 5 <= (i2 - i1) <= 25 and abs(sh1 - sh2) / sh1 <= 0.01:
                mids = [lv for (li, lv) in confirmed_lows if i1 < li < i2]
                if mids and bars[t - 1]["close"] >= min(mids) and c < min(mids):
                    m_patterns += 1
        if len(confirmed_lows) >= 2 and confirmed_highs:
            (i1, sl1), (i2, sl2) = confirmed_lows[-2], confirmed_lows[-1]
            if 5 <= (i2 - i1) <= 25 and abs(sl1 - sl2) / sl1 <= 0.01:
                mids = [hv for (hi, hv) in confirmed_highs if i1 < hi < i2]
                if mids and bars[t - 1]["close"] <= max(mids) and c > max(mids):
                    w_patterns += 1

    # Clustered S/R zones (0.5% tolerance)
    all_pivots = [v for _, v in confirmed_highs] + [v for _, v in confirmed_lows]
    zones: List[Dict[str, Any]] = []
    for lvl in sorted(all_pivots):
        placed = False
        for z in zones:
            if abs(lvl - z["center"]) / z["center"] <= 0.005:
                z["touches"] += 1
                z["center"] = (z["center"] * (z["touches"] - 1) + lvl) / z["touches"]
                placed = True
                break
        if not placed:
            zones.append({"center": lvl, "touches": 1})
    multi_touch_zones = [z for z in zones if z["touches"] >= 2]

    return {
        "confirmed_highs": len(confirmed_highs),
        "confirmed_lows": len(confirmed_lows),
        "regime_bar_counts": regime_counts,
        "bos_bull": bos_bull,
        "bos_bear": bos_bear,
        "choch_bull": choch_bull,
        "choch_bear": choch_bear,
        "breakout_failures": breakout_failures,
        "pivot_r1_rejections": pivot_r1_rejections,
        "pivot_s1_bounces": pivot_s1_bounces,
        "multi_touch_sr_zones": len(multi_touch_zones),
        "equal_body_pairs": equal_body_pairs,
        "bull_flags": bull_flags,
        "bear_flags": bear_flags,
        "m_patterns": m_patterns,
        "w_patterns": w_patterns,
        "regime_by_bar": regime_by_bar,
    }


def simulate_equity_strategy(
    universe_bars: Dict[str, List[Dict[str, Any]]],
    split_idx_by_date: Dict[str, int],
    dev_end_date: str,
    enhanced: bool = False,
    cost_bps_roundtrip: float = 10.0,
    horizon_bars: int = 10,
) -> Dict[str, Any]:
    """
    Baseline: Daily Prior-20-Day High Breakout (Long) on closed bar t, entry Open[t+1].
      SL = Entry - 1.0 * ATR(14)[t], Target = Entry + 2.0 * ATR(14)[t].
    Enhanced: Adds body_ratio >= 0.45, close_location >= 0.65, and volume >= 1.2 * AvgVol20[t].
    Conservative stop-first resolution if both SL and Target touched on same bar.
    """
    trades: List[Dict[str, Any]] = []

    for sym, bars in universe_bars.items():
        if len(bars) < 30:
            continue
        atrs = compute_atr(bars, 14)
        active_until = -1

        for t in range(20, len(bars) - 1):
            if t <= active_until:
                continue
            atr = atrs[t]
            if not atr or atr <= 0:
                continue

            prev_20_high = max(b["high"] for b in bars[t - 20 : t])
            b = bars[t]
            if b["close"] <= prev_20_high:
                continue

            if enhanced:
                rng = b["high"] - b["low"]
                if rng <= 0:
                    continue
                body_ratio = abs(b["close"] - b["open"]) / rng
                close_loc = (b["close"] - b["low"]) / rng
                avg_vol_20 = sum(x["volume"] for x in bars[t - 20 : t]) / 20.0
                if body_ratio < 0.45 or close_loc < 0.65 or avg_vol_20 <= 0 or b["volume"] < 1.2 * avg_vol_20:
                    continue

            entry_bar = bars[t + 1]
            entry = entry_bar["open"]
            if entry <= 0:
                continue
            sl = entry - 1.0 * atr
            tgt = entry + 2.0 * atr

            mfe = 0.0
            mae = 0.0
            outcome = "UNRESOLVED"
            exit_price = None
            exit_idx = min(t + horizon_bars, len(bars) - 1)

            for k in range(t + 1, exit_idx + 1):
                bk = bars[k]
                mfe = max(mfe, (bk["high"] - entry) / entry * 100.0)
                mae = min(mae, (bk["low"] - entry) / entry * 100.0)
                # Stop-first conservative rule
                if bk["low"] <= sl:
                    outcome = "LOSS"
                    exit_price = sl
                    exit_idx = k
                    break
                if bk["high"] >= tgt:
                    outcome = "WIN"
                    exit_price = tgt
                    exit_idx = k
                    break

            if outcome == "UNRESOLVED" and (t + horizon_bars) < len(bars):
                # Horizon expired at close[t + horizon_bars]
                outcome = "EXPIRED_HORIZON"
                exit_price = bars[exit_idx]["close"]

            net_ret_pct = None
            if exit_price is not None:
                gross_pct = (exit_price - entry) / entry * 100.0
                net_ret_pct = gross_pct - (cost_bps_roundtrip / 100.0)

            active_until = exit_idx
            period = "DEV" if b["date"] <= dev_end_date else "OOS"
            trades.append({
                "symbol": sym,
                "signal_date": b["date"],
                "entry_date": entry_bar["date"],
                "exit_date": bars[exit_idx]["date"],
                "period": period,
                "outcome": outcome,
                "net_ret_pct": net_ret_pct,
                "mfe_pct": round(mfe, 4),
                "mae_pct": round(mae, 4),
            })

    def summarize(subset: List[Dict[str, Any]]) -> Dict[str, Any]:
        resolved = [x for x in subset if x["net_ret_pct"] is not None]
        wins = [x["net_ret_pct"] for x in resolved if x["net_ret_pct"] > 0]
        losses = [x["net_ret_pct"] for x in resolved if x["net_ret_pct"] <= 0]
        unresolved = sum(1 for x in subset if x["outcome"] == "UNRESOLVED")

        # Chronological equity curve by exit_date for max drawdown
        eq = 100.0
        peak = 100.0
        max_dd = 0.0
        for x in sorted(resolved, key=lambda r: (r["exit_date"], r["symbol"])):
            eq *= 1.0 + (x["net_ret_pct"] / 100.0)
            peak = max(peak, eq)
            dd = (peak - eq) / peak * 100.0
            max_dd = max(max_dd, dd)

        gross_profit = sum(wins)
        gross_loss = abs(sum(losses))
        pf = round(gross_profit / gross_loss, 3) if gross_loss > 0 else None
        exp = round(sum(x["net_ret_pct"] for x in resolved) / len(resolved), 4) if resolved else None
        return {
            "observations": len(subset),
            "resolved_or_expired": len(resolved),
            "unresolved_dataset_end": unresolved,
            "win_count": len(wins),
            "loss_count": len(losses),
            "win_rate_pct": round(len(wins) / len(resolved) * 100.0, 2) if resolved else None,
            "avg_win_pct": round(sum(wins) / len(wins), 4) if wins else None,
            "avg_loss_pct": round(sum(losses) / len(losses), 4) if losses else None,
            "expectancy_pct": exp,
            "profit_factor": pf,
            "max_drawdown_pct": round(max_dd, 3),
            "avg_mfe_pct": round(sum(x["mfe_pct"] for x in subset) / len(subset), 3) if subset else None,
            "avg_mae_pct": round(sum(x["mae_pct"] for x in subset) / len(subset), 3) if subset else None,
        }

    return {
        "all": summarize(trades),
        "dev": summarize([t for t in trades if t["period"] == "DEV"]),
        "oos": summarize([t for t in trades if t["period"] == "OOS"]),
    }


def analyze_fo_daily(fo_rows: List[Dict[str, str]]) -> Dict[str, Any]:
    by_sym_date: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for r in fo_rows:
        by_sym_date[(r["symbol"], r["date"])].append({
            "inst_type": r["inst_type"],
            "expiry": r["expiry"],
            "strike": float(r["strike"]) if r["strike"] else None,
            "option_type": r["option_type"],
            "close": float(r["close"]),
            "settle": float(r["settle_price"]),
            "underlying": float(r["underlying_price"]),
            "volume": int(r["volume"]),
            "oi": int(r["oi"]),
            "coi": int(r["change_in_oi"]),
        })

    results: Dict[str, Any] = {}
    for sym in ("NIFTY", "BANKNIFTY"):
        dates = sorted({d for (s, d) in by_sym_date.keys() if s == sym})
        basis_vals = []
        pcr_vals = []
        rollover_events = 0
        prev_front_exp = None
        opt_total = 0
        opt_zero_vol = 0

        for d in dates:
            rows = by_sym_date[(sym, d)]
            futs = [x for x in rows if x["inst_type"] == "IDF" and x["expiry"] >= d and x["close"] > 0]
            if futs:
                futs.sort(key=lambda x: x["expiry"])
                front = futs[0]
                if prev_front_exp and front["expiry"] != prev_front_exp:
                    rollover_events += 1
                prev_front_exp = front["expiry"]
                if front["underlying"] > 0:
                    basis_vals.append((front["close"] - front["underlying"]) / front["underlying"] * 100.0)

            opts = [x for x in rows if x["inst_type"] == "IDO"]
            opt_total += len(opts)
            opt_zero_vol += sum(1 for x in opts if x["volume"] == 0)
            ce_oi = sum(x["oi"] for x in opts if x["option_type"] == "CE")
            pe_oi = sum(x["oi"] for x in opts if x["option_type"] == "PE")
            if ce_oi > 0:
                pcr_vals.append(pe_oi / ce_oi)

        results[sym] = {
            "sessions": len(dates),
            "front_month_rollovers": rollover_events,
            "avg_futures_basis_pct": round(sum(basis_vals) / len(basis_vals), 4) if basis_vals else None,
            "min_futures_basis_pct": round(min(basis_vals), 4) if basis_vals else None,
            "max_futures_basis_pct": round(max(basis_vals), 4) if basis_vals else None,
            "avg_pcr_oi": round(sum(pcr_vals) / len(pcr_vals), 3) if pcr_vals else None,
            "options_contract_rows": opt_total,
            "options_zero_vol_rows": opt_zero_vol,
            "options_traded_pct": round((opt_total - opt_zero_vol) / opt_total * 100.0, 2) if opt_total else None,
        }
    return results


def main() -> None:
    idx_raw = load_csv(DATA_DIR / "indices_daily.csv")
    cm_raw = load_csv(DATA_DIR / "cm_eq_daily.csv")
    fo_raw = load_csv(DATA_DIR / "fo_nifty_banknifty_daily.csv")

    # Organize indices
    idx_series: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in idx_raw:
        idx_series[r["index_name"]].append({
            "date": r["date"],
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": int(r["volume"]) if r["volume"] else 0,
        })
    for k in idx_series:
        idx_series[k].sort(key=lambda x: x["date"])

    # Organize CM EQ and select top 50 liquid equities by median turnover (without future leakage? Use full-sample liquidity filter or first-20d liquidity!)
    cm_series: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in cm_raw:
        if float(r["open"]) > 0 and float(r["high"]) >= float(r["low"]):
            cm_series[r["symbol"]].append({
                "date": r["date"],
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": int(r["volume"]),
                "turnover": float(r["turnover"]),
            })
    for k in cm_series:
        cm_series[k].sort(key=lambda x: x["date"])

    all_dates = sorted({b["date"] for b in idx_series["Nifty 50"]})
    split_idx = int(len(all_dates) * 0.60)
    dev_end_date = all_dates[split_idx - 1]
    oos_start_date = all_dates[split_idx]

    # Select top 100 liquid EQ symbols using ONLY the first 20 sessions (no future selection bias)
    first_20_dates = set(all_dates[:20])
    liq_scores = []
    for sym, bars in cm_series.items():
        if len(bars) >= int(len(all_dates) * 0.90):
            early_turn = [b["turnover"] for b in bars if b["date"] in first_20_dates]
            if early_turn:
                liq_scores.append((sum(early_turn) / len(early_turn), sym))
    liq_scores.sort(reverse=True)
    top100_syms = {sym for _, sym in liq_scores[:100]}
    top100_universe = {sym: cm_series[sym] for sym in top100_syms}

    out = {
        "sessions_total": len(all_dates),
        "date_start": all_dates[0],
        "date_end": all_dates[-1],
        "dev_period": {"start": all_dates[0], "end": dev_end_date, "sessions": split_idx},
        "oos_period": {"start": oos_start_date, "end": all_dates[-1], "sessions": len(all_dates) - split_idx},
        "indices": {},
        "top100_eq_baseline": simulate_equity_strategy(top100_universe, {}, dev_end_date, enhanced=False),
        "top100_eq_enhanced": simulate_equity_strategy(top100_universe, {}, dev_end_date, enhanced=True),
        "fo_daily": analyze_fo_daily(fo_raw),
    }

    for idx_name in ("Nifty 50", "Nifty Bank", "Nifty IT", "Nifty Auto", "Nifty Pharma"):
        if idx_name in idx_series:
            bars = idx_series[idx_name]
            anat = analyze_candle_anatomy(bars)
            struct = analyze_structure_and_patterns(bars)
            struct_summary = {k: v for k, v in struct.items() if k != "regime_by_bar"}
            out["indices"][idx_name] = {"anatomy": anat, "structure_and_patterns": struct_summary}

    OUT_JSON.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
