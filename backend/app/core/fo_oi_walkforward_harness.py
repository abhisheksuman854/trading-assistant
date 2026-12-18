"""Standalone, deterministic synthetic walk-forward research harness (stdlib only).

Verifies the mechanics of comparing:
  - Model A: Baseline features (price + volume + delivery + regime) on all baseline-eligible samples.
  - Model B: Baseline features restricted to matched verified-OI samples.
  - Model C: Baseline + verified F&O OI features on the exact same matched samples as B.

ALL DATA IS SYNTHETIC. Synthetic results NEVER establish real-market predictive validity.
"""

from __future__ import annotations

import math
import random
from datetime import date, timedelta
from statistics import median
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.app.core.fo_oi_intelligence import (
    consolidate_fo_records,
    evaluate_futures_oi,
    evaluate_options_oi_distribution,
    validate_and_normalize_fo_record,
)
from backend.app.core.udiff_fo_adapter import adapt_udiff_fo_row


COST_BPS_SCENARIOS: Tuple[int, ...] = (10, 20, 30, 50)
DEFAULT_HORIZONS: Tuple[int, ...] = (1, 3, 5)


def _trading_dates(start: date, count: int) -> List[str]:
    out: List[str] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def generate_synthetic_research_dataset(
    *,
    seed: int = 42,
    num_sessions: int = 45,
    symbols: Tuple[str, ...] = ("NIFTY", "BANKNIFTY", "RELIANCE"),
) -> Dict[str, Any]:
    """Generate deterministic SYNTHETIC equity, regime, and UDiFF-adapted F&O records."""
    rng = random.Random(seed)
    sessions = _trading_dates(date(2026, 10, 1), num_sessions)
    expiry_near = sessions[min(len(sessions) - 1, 20)]
    expiry_far = (date.fromisoformat(sessions[-1]) + timedelta(days=20)).isoformat()

    regimes: Dict[str, str] = {}
    for idx, sdt in enumerate(sessions):
        regimes[sdt] = ("UPTREND", "SIDEWAYS", "DOWNTREND")[(idx // 10) % 3]

    equity_bars: Dict[str, List[Dict[str, Any]]] = {sym: [] for sym in symbols}
    fo_records: List[Dict[str, Any]] = []

    for sym_idx, sym in enumerate(symbols):
        px = 24000.0 if sym == "NIFTY" else (51000.0 if sym == "BANKNIFTY" else 1300.0)
        fut_inst = "IDF" if sym in ("NIFTY", "BANKNIFTY") else "STF"
        opt_inst = "IDO" if sym in ("NIFTY", "BANKNIFTY") else "STO"
        oi_base = 100000 + sym_idx * 25000

        for idx, sdt in enumerate(sessions):
            ret = rng.uniform(-0.015, 0.015)
            o_px = round(px * (1.0 + rng.uniform(-0.004, 0.004)), 2)
            c_px = round(o_px * (1.0 + ret), 2)
            h_px = round(max(o_px, c_px) * (1.0 + rng.uniform(0.001, 0.008)), 2)
            l_px = round(min(o_px, c_px) * (1.0 - rng.uniform(0.001, 0.008)), 2)
            vol = rng.randint(10000, 50000)
            px = c_px

            # Inject missing delivery on one session to test missing-data preservation
            miss_deliv = (idx == 8 and sym_idx == 0)
            deliv_qty = None if miss_deliv else int(vol * rng.uniform(0.35, 0.65))
            deliv_pct = None if miss_deliv else round((deliv_qty / vol) * 100.0, 2)

            equity_bars[sym].append({
                "data_kind": "SYNTHETIC",
                "symbol": sym,
                "session_date": sdt,
                "open": o_px,
                "high": h_px,
                "low": l_px,
                "close": c_px,
                "volume": vol,
                "delivery_qty": deliv_qty,
                "delivery_pct": deliv_pct,
            })

            exp = expiry_near if sdt <= expiry_near else expiry_far
            oi_val = max(1000, oi_base + rng.randint(-15000, 15000))
            coi_val = oi_val - oi_base
            oi_base = oi_val

            # Deliberate edge cases: missing OI (idx==12), unverified unit (idx==15),
            # mixed units (idx==18), missing exchange (idx==21)
            raw_oi = "" if (idx == 12 and sym_idx == 0) else str(oi_val)
            raw_unit = None if (idx == 15 and sym_idx == 0) else "SHARES"
            raw_exch = None if (idx == 21 and sym_idx == 0) else "NSE"

            fo_records.append(
                adapt_udiff_fo_row(
                    {
                        "TradDt": sdt,
                        "FinInstrmTp": fut_inst,
                        "TckrSymb": sym,
                        "XpryDt": exp,
                        "StrkPric": "",
                        "OptnTp": "",
                        "OpnPric": str(o_px),
                        "HghPric": str(h_px),
                        "LwPric": str(l_px),
                        "ClsPric": str(c_px),
                        "SttlmPric": str(round(c_px * 1.001, 2)),
                        "UndrlygPric": str(c_px),
                        "TtlTradgVol": str(vol),
                        "OpnIntrst": raw_oi,
                        "ChngInOpnIntrst": str(coi_val),
                    },
                    source_file=f"SYNTHETIC_FO_{sdt}.csv",
                    source_exchange=raw_exch,
                    source_oi_unit=raw_unit,
                )
            )

            strike_base = round(c_px / 100.0) * 100.0
            for k_idx, strike in enumerate((strike_base - 100.0, strike_base, strike_base + 100.0)):
                for opt_tp in ("CE", "PE"):
                    opt_unit = "LOTS" if (idx == 18 and sym_idx == 0 and opt_tp == "PE") else raw_unit
                    fo_records.append(
                        adapt_udiff_fo_row(
                            {
                                "TradDt": sdt,
                                "FinInstrmTp": opt_inst,
                                "TckrSymb": sym,
                                "XpryDt": exp,
                                "StrkPric": str(strike),
                                "OptnTp": opt_tp,
                                "OpnPric": "100.0",
                                "HghPric": "110.0",
                                "LwPric": "90.0",
                                "ClsPric": "105.0",
                                "SttlmPric": "105.0",
                                "UndrlygPric": str(c_px),
                                "TtlTradgVol": "5000",
                                "OpnIntrst": raw_oi if (k_idx == 0 and opt_tp == "CE") else str(rng.randint(5000, 40000)),
                                "ChngInOpnIntrst": "500",
                            },
                            source_file=f"SYNTHETIC_FO_{sdt}.csv",
                            source_exchange=raw_exch,
                            source_oi_unit=opt_unit,
                        )
                    )

        # Future-dated record beyond all sessions (must never enter causal features)
        future_dt = (date.fromisoformat(sessions[-1]) + timedelta(days=5)).isoformat()
        fo_records.append(
            adapt_udiff_fo_row(
                {
                    "TradDt": future_dt,
                    "FinInstrmTp": fut_inst,
                    "TckrSymb": sym,
                    "XpryDt": expiry_far,
                    "StrkPric": "",
                    "OptnTp": "",
                    "ClsPric": "99999.0",
                    "SttlmPric": "99999.0",
                    "UndrlygPric": "99999.0",
                    "TtlTradgVol": "999999",
                    "OpnIntrst": "9999999",
                    "ChngInOpnIntrst": "9999999",
                },
                source_file=f"SYNTHETIC_FUTURE_{future_dt}.csv",
                source_exchange="NSE",
                source_oi_unit="SHARES",
            )
        )

    return {
        "data_kind": "SYNTHETIC",
        "seed": seed,
        "sessions": sessions,
        "market_regimes": regimes,
        "equity_bars": equity_bars,
        "fo_records": fo_records,
    }


_EXCLUSION_PRECEDENCE: Tuple[str, ...] = (
    "MISSING_EXCHANGE",
    "MIXED_OI_UNITS",
    "UNVERIFIED_OI_UNIT",
    "MISSING_OI",
    "CONFLICTING_DUPLICATES",
    "INVALID_OI",
    "NEGATIVE_OI",
    "EXPIRED_CONTRACT",
    "MISSING_PREVIOUS_FUTURES_OI",
)


def _collect_fo_exclusion_reasons(
    symbol: str,
    target_session_date: str,
    causal_fo: Sequence[Mapping[str, Any]],
    fut_eval: Mapping[str, Any],
    opt_eval: Mapping[str, Any],
    fut_oi_pct_change: Optional[float],
    options_pcr: Optional[float],
) -> Tuple[Optional[str], Dict[str, int]]:
    """Collect structured F&O exclusion reason counts without guessing from empty outputs."""
    counts: Dict[str, int] = {}
    sym_u = symbol.strip().upper()
    target_rows = [
        r for r in causal_fo
        if str(r.get("underlying_symbol") or r.get("symbol") or "").strip().upper() == sym_u
        and str(r.get("session_date") or r.get("date") or "").strip() == target_session_date
    ]
    _, excluded_rows = consolidate_fo_records(target_rows)
    for rec in excluded_rows:
        st = str(rec.get("validation_status") or "UNKNOWN_VALIDATION_ERROR")
        counts[st] = counts.get(st, 0) + 1
        for flag in rec.get("quality_flags", []):
            if flag == "OI_UNIT_UNVERIFIED":
                counts["UNVERIFIED_OI_UNIT"] = counts.get("UNVERIFIED_OI_UNIT", 0) + 1

    if opt_eval.get("status") == "OK" and opt_eval.get("expiries"):
        first_exp_key = sorted(opt_eval["expiries"].keys())[0]
        exp0 = opt_eval["expiries"][first_exp_key]
        agg_st = exp0.get("aggregation_status")
        pcr_st = exp0.get("pcr_status")
        if agg_st == "UNAVAILABLE_MIXED_UNITS":
            counts["MIXED_OI_UNITS"] = counts.get("MIXED_OI_UNITS", 0) + 1
        elif agg_st == "UNAVAILABLE_UNVERIFIED_UNITS":
            counts["UNVERIFIED_OI_UNIT"] = counts.get("UNVERIFIED_OI_UNIT", 0) + 1
        elif pcr_st and pcr_st != "OK":
            counts[str(pcr_st)] = counts.get(str(pcr_st), 0) + 1

    if fut_eval.get("status") == "OK" and fut_eval.get("contracts") and fut_oi_pct_change is None:
        counts["MISSING_PREVIOUS_FUTURES_OI"] = counts.get("MISSING_PREVIOUS_FUTURES_OI", 0) + 1

    if fut_oi_pct_change is not None and options_pcr is not None:
        return None, counts

    for reason in _EXCLUSION_PRECEDENCE:
        if counts.get(reason, 0) > 0:
            return reason, counts
    if counts:
        return sorted(counts.keys())[0], counts
    return "NO_ELIGIBLE_FO_RECORDS", counts


def prepare_features_for_session(
    symbol: str,
    target_session_date: str,
    equity_bars: Sequence[Mapping[str, Any]],
    market_regimes: Mapping[str, str],
    fo_records: Sequence[Mapping[str, Any]],
    *,
    exchange: str = "NSE",
) -> Dict[str, Any]:
    """Prepare strictly causal baseline and F&O OI features as of EOD target_session_date."""
    causal_bars = sorted(
        [b for b in equity_bars if str(b.get("session_date")) <= target_session_date],
        key=lambda b: str(b["session_date"]),
    )
    curr = next((b for b in causal_bars if b["session_date"] == target_session_date), None)

    ret_1d: Optional[float] = None
    ret_5d: Optional[float] = None
    rel_volume: Optional[float] = None
    delivery_pct: Optional[float] = None
    regime = market_regimes.get(target_session_date)

    if curr is not None and len(causal_bars) >= 6:
        c_t = float(curr["close"])
        c_1 = float(causal_bars[-2]["close"])
        c_5 = float(causal_bars[-6]["close"])
        if c_1 > 0:
            ret_1d = round((c_t / c_1) - 1.0, 6)
        if c_5 > 0:
            ret_5d = round((c_t / c_5) - 1.0, 6)
        prev_vols = [float(b["volume"]) for b in causal_bars[-6:-1] if b.get("volume") is not None]
        if len(prev_vols) == 5 and sum(prev_vols) > 0 and curr.get("volume") is not None:
            rel_volume = round(float(curr["volume"]) / (sum(prev_vols) / 5.0), 6)
        if curr.get("delivery_pct") is not None:
            delivery_pct = float(curr["delivery_pct"])

    baseline_eligible = all(v is not None for v in (ret_1d, ret_5d, rel_volume, delivery_pct, regime))

    # Strictly causal F&O slice <= target_session_date
    causal_fo = [
        r for r in fo_records
        if r.get("session_date") is not None and str(r.get("session_date")) <= target_session_date
    ]
    fut_eval = evaluate_futures_oi(causal_fo, target_session_date, underlying_symbol=symbol, exchange=exchange)
    opt_eval = evaluate_options_oi_distribution(causal_fo, target_session_date, underlying_symbol=symbol, exchange=exchange)

    fut_oi_pct_change: Optional[float] = None
    fut_quadrant: Optional[str] = None
    fut_basis: Optional[float] = None
    days_to_expiry: Optional[int] = None
    is_rollover: Optional[bool] = None

    if fut_eval["status"] == "OK" and fut_eval["contracts"]:
        c0 = sorted(fut_eval["contracts"], key=lambda x: x["expiry_date"])[0]
        if c0["previous_oi"] is not None and c0["previous_oi"] > 0 and c0["oi_change"] is not None:
            fut_oi_pct_change = round(c0["oi_change"] / c0["previous_oi"], 6)
        fut_quadrant = c0["price_oi_quadrant"]
        fut_basis = c0["basis"] if c0["basis_status"] == "OK" else None
        days_to_expiry = c0["days_to_expiry"]
        is_rollover = c0["is_rollover_window"]

    options_pcr: Optional[float] = None
    options_top_call_conc: Optional[float] = None
    pcr_status = "UNAVAILABLE"
    aggregation_status = "UNAVAILABLE"

    if opt_eval["status"] == "OK" and opt_eval["expiries"]:
        first_exp_key = sorted(opt_eval["expiries"].keys())[0]
        exp0 = opt_eval["expiries"][first_exp_key]
        aggregation_status = exp0["aggregation_status"]
        pcr_status = exp0["pcr_status"]
        if aggregation_status == "OK" and pcr_status == "OK":
            options_pcr = exp0["pcr"]
            if exp0["total_call_oi"] and exp0["top_call_oi_strikes"]:
                options_top_call_conc = round(exp0["top_call_oi_strikes"][0]["oi"] / exp0["total_call_oi"], 6)

    fo_oi_verified = (fut_oi_pct_change is not None) and (options_pcr is not None)
    fo_exclusion_reason, fo_exclusion_reason_counts = _collect_fo_exclusion_reasons(
        symbol,
        target_session_date,
        causal_fo,
        fut_eval,
        opt_eval,
        fut_oi_pct_change,
        options_pcr,
    )

    return {
        "data_kind": "SYNTHETIC",
        "symbol": symbol,
        "session_date": target_session_date,
        "baseline_eligible": baseline_eligible,
        "fo_oi_verified": fo_oi_verified,
        "fo_exclusion_reason": fo_exclusion_reason,
        "fo_exclusion_reasons": sorted(fo_exclusion_reason_counts.keys()),
        "fo_exclusion_reason_counts": fo_exclusion_reason_counts,
        "features": {
            "ret_1d": ret_1d,
            "ret_5d": ret_5d,
            "rel_volume": rel_volume,
            "delivery_pct": delivery_pct,
            "market_regime": regime,
            "futures_oi_pct_change": fut_oi_pct_change,
            "futures_price_oi_quadrant": fut_quadrant,
            "futures_basis": fut_basis,
            "days_to_expiry": days_to_expiry,
            "is_rollover_window": is_rollover,
            "options_pcr": options_pcr,
            "options_top_call_concentration": options_top_call_conc,
        },
        "provenance": {
            "causal_cutoff": target_session_date,
            "options_aggregation_status": aggregation_status,
            "options_pcr_status": pcr_status,
        },
    }


def compute_forward_labels(
    bars_for_symbol: Sequence[Mapping[str, Any]],
    signal_idx: int,
    horizons: Tuple[int, ...] = DEFAULT_HORIZONS,
) -> Dict[str, Any]:
    """Compute forward returns R_H and downside MAE_H from earliest entry Open[T+1]."""
    max_h = max(horizons)
    if signal_idx + 1 >= len(bars_for_symbol):
        return {
            "label_start_session": None,
            "label_end_session": None,
            **{f"R_{h}": None for h in horizons},
            **{f"MAE_{h}": None for h in horizons},
        }

    entry_open = float(bars_for_symbol[signal_idx + 1]["open"])
    if entry_open <= 0:
        return {
            "label_start_session": bars_for_symbol[signal_idx + 1]["session_date"],
            "label_end_session": None,
            **{f"R_{h}": None for h in horizons},
            **{f"MAE_{h}": None for h in horizons},
        }

    out: Dict[str, Any] = {
        "label_start_session": bars_for_symbol[signal_idx + 1]["session_date"],
        "label_end_session": (
            bars_for_symbol[signal_idx + max_h]["session_date"]
            if signal_idx + max_h < len(bars_for_symbol)
            else None
        ),
    }
    for h in horizons:
        if signal_idx + h < len(bars_for_symbol):
            close_h = float(bars_for_symbol[signal_idx + h]["close"])
            lows = [float(bars_for_symbol[signal_idx + k]["low"]) for k in range(1, h + 1)]
            out[f"R_{h}"] = round((close_h / entry_open) - 1.0, 6)
            out[f"MAE_{h}"] = round((min(lows) / entry_open) - 1.0, 6)
        else:
            out[f"R_{h}"] = None
            out[f"MAE_{h}"] = None
    return out


def generate_walk_forward_splits(
    sessions: Sequence[str],
    *,
    train_window: int = 15,
    test_window: int = 5,
    step: int = 5,
    max_horizon: int = 5,
    embargo_sessions: int = 5,
) -> List[Dict[str, Any]]:
    """Generate chronological walk-forward splits with label purging and embargo."""
    splits: List[Dict[str, Any]] = []
    n = len(sessions)
    embargo = max(embargo_sessions, max_horizon)

    test_start_idx = train_window + embargo
    while test_start_idx + test_window <= n:
        test_end_idx = test_start_idx + test_window - 1
        raw_train_start = max(0, test_start_idx - embargo - train_window)
        raw_train_end = test_start_idx - 1

        kept_train: List[str] = []
        purged_overlap: List[str] = []
        embargoed: List[str] = []

        for t_idx in range(raw_train_start, raw_train_end + 1):
            label_end_idx = t_idx + max_horizon
            if label_end_idx >= test_start_idx:
                purged_overlap.append(sessions[t_idx])
            elif t_idx >= test_start_idx - embargo:
                embargoed.append(sessions[t_idx])
            else:
                kept_train.append(sessions[t_idx])

        splits.append({
            "train_sessions": kept_train,
            "purged_overlap_sessions": purged_overlap,
            "embargoed_sessions": embargoed,
            "test_sessions": list(sessions[test_start_idx : test_end_idx + 1]),
            "train_bounds": (kept_train[0], kept_train[-1]) if kept_train else None,
            "test_bounds": (sessions[test_start_idx], sessions[test_end_idx]),
            "max_horizon": max_horizon,
            "embargo_sessions": embargo,
        })
        test_start_idx += step

    return splits


def build_matched_samples(observations: Sequence[Mapping[str, Any]], *, target_key: str = "R_1") -> Dict[str, Any]:
    """Construct Group A (all baseline), Group B (matched baseline), and Group C (matched enhanced)."""
    group_a = [
        o for o in observations
        if o["baseline_eligible"] and o["labels"].get(target_key) is not None
    ]
    group_b = [o for o in group_a if o["fo_oi_verified"]]
    group_c = list(group_b)

    excluded_missing_oi = sum(
        1 for o in group_a if not o["fo_oi_verified"] and o["fo_exclusion_reason"] == "MISSING_OI"
    )
    excluded_unverified_units = sum(
        1
        for o in group_a
        if not o["fo_oi_verified"]
        and o["fo_exclusion_reason"] in ("UNVERIFIED_OI_UNIT", "MIXED_OI_UNITS", "UNVERIFIED_OR_MIXED_OI_UNITS")
    )
    excluded_missing_exchange = sum(
        1 for o in group_a if not o["fo_oi_verified"] and o["fo_exclusion_reason"] == "MISSING_EXCHANGE"
    )

    return {
        "group_a_all_baseline": group_a,
        "group_b_matched_baseline": group_b,
        "group_c_matched_enhanced": group_c,
        "coverage": {
            "total_baseline_coverage": len(group_a),
            "verified_oi_coverage": len(group_b),
            "excluded_missing_oi": excluded_missing_oi,
            "excluded_unverified_units": excluded_unverified_units,
            "excluded_missing_exchange": excluded_missing_exchange,
            "matched_sample_count": len(group_c),
        },
    }


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (pos - lo) * (sorted_vals[hi] - sorted_vals[lo])


def _compute_series_drawdown(
    ordered_pairs: Sequence[Tuple[float, float]],
    positive_threshold: float,
) -> float:
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for yt, yp in ordered_pairs:
        r = yt if yp > positive_threshold else 0.0
        equity *= (1.0 + r)
        if equity > peak:
            peak = equity
        dd = (peak - equity) / peak if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
    return round(max_dd, 6)


def evaluate_predictions(
    y_true: Sequence[float],
    y_pred: Sequence[float],
    mae_values: Sequence[float],
    *,
    cost_bps_list: Sequence[int] = COST_BPS_SCENARIOS,
    positive_threshold: float = 0.0,
    symbols: Optional[Sequence[str]] = None,
    session_dates: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Compute deterministic return, risk, OOS R^2, per-symbol drawdown, and cost-adjusted metrics."""
    n = len(y_true)
    length_mismatch = (
        len(y_pred) != n
        or len(mae_values) != n
        or (symbols is not None and len(symbols) != n)
        or (session_dates is not None and len(session_dates) != n)
    )
    if length_mismatch:
        return {
            "sample_size": 0,
            "status": "INVALID_LENGTH_MISMATCH",
            "r2_status": "UNAVAILABLE_INVALID_INPUT",
            "oos_r2": None,
            "mean_return": None,
            "median_return": None,
            "iqr_return": None,
            "directional_accuracy": None,
            "directional_accuracy_policy": "STRICT_SIGN_AGREEMENT_EXCLUDING_THRESHOLD_TIES",
            "directional_tie_count": 0,
            "false_positive_rate": None,
            "hypothetical_max_drawdown": None,
            "hypothetical_drawdown_status": "UNAVAILABLE_INVALID_INPUT",
            "per_symbol_hypothetical_max_drawdown": {},
            "worst_mae": None,
            "mean_mae": None,
            "trade_entry_rule": f"y_pred > {positive_threshold}",
            "eligible_observation_count": 0,
            "entered_trade_count": 0,
            "non_entered_observation_count": 0,
            "cost_scenarios": {},
        }
    if n == 0:
        return {
            "sample_size": 0,
            "status": "INSUFFICIENT_SAMPLES",
            "r2_status": "UNAVAILABLE_INSUFFICIENT_SAMPLES",
            "oos_r2": None,
            "mean_return": None,
            "median_return": None,
            "iqr_return": None,
            "directional_accuracy": None,
            "directional_accuracy_policy": "STRICT_SIGN_AGREEMENT_EXCLUDING_THRESHOLD_TIES",
            "directional_tie_count": 0,
            "false_positive_rate": None,
            "hypothetical_max_drawdown": None,
            "hypothetical_drawdown_status": "UNAVAILABLE_INSUFFICIENT_SAMPLES",
            "per_symbol_hypothetical_max_drawdown": {},
            "worst_mae": None,
            "mean_mae": None,
            "trade_entry_rule": f"y_pred > {positive_threshold}",
            "eligible_observation_count": 0,
            "entered_trade_count": 0,
            "non_entered_observation_count": 0,
            "cost_scenarios": {},
        }

    s_true = sorted(y_true)
    mean_y = sum(y_true) / n
    med_y = float(median(s_true))
    iqr_y = round(_quantile(s_true, 0.75) - _quantile(s_true, 0.25), 6)

    dir_hits = sum(
        1
        for yt, yp in zip(y_true, y_pred)
        if (yt > positive_threshold and yp > positive_threshold)
        or (yt < positive_threshold and yp < positive_threshold)
    )
    dir_ties = sum(1 for yt, yp in zip(y_true, y_pred) if yt == positive_threshold or yp == positive_threshold)
    dir_acc = round(dir_hits / n, 6)

    negatives = [(yt, yp) for yt, yp in zip(y_true, y_pred) if yt <= positive_threshold]
    if negatives:
        fp = sum(1 for _, yp in negatives if yp > positive_threshold)
        fpr: Optional[float] = round(fp / len(negatives), 6)
    else:
        fpr = None

    ss_tot = sum((yt - mean_y) ** 2 for yt in y_true)
    ss_res = sum((yt - yp) ** 2 for yt, yp in zip(y_true, y_pred))
    if n < 2 or ss_tot == 0.0:
        oos_r2: Optional[float] = None
        r2_status = "UNAVAILABLE_ZERO_VARIANCE" if n >= 2 else "UNAVAILABLE_INSUFFICIENT_SAMPLES"
    else:
        oos_r2 = round(1.0 - (ss_res / ss_tot), 6)
        r2_status = "OK"

    # Per-symbol chronological hypothetical drawdown; never combine multi-symbol curves without portfolio weights.
    per_symbol_dd: Dict[str, float] = {}
    if symbols is not None:
        grouped: Dict[str, List[Tuple[str, int, float, float]]] = {}
        for idx, (sym, yt, yp) in enumerate(zip(symbols, y_true, y_pred)):
            sdt = str(session_dates[idx]) if session_dates is not None else f"{idx:08d}"
            grouped.setdefault(str(sym), []).append((sdt, idx, yt, yp))
        for sym, rows in sorted(grouped.items()):
            rows_sorted = sorted(rows, key=lambda r: (r[0], r[1]))
            per_symbol_dd[sym] = _compute_series_drawdown([(r[2], r[3]) for r in rows_sorted], positive_threshold)

        if len(grouped) > 1:
            max_dd: Optional[float] = None
            dd_status = "UNAVAILABLE_PORTFOLIO_AGGREGATION_UNDEFINED"
        else:
            max_dd = next(iter(per_symbol_dd.values()))
            dd_status = "OK"
    else:
        if session_dates is not None:
            ordered = sorted(
                [(str(session_dates[i]), i, y_true[i], y_pred[i]) for i in range(n)],
                key=lambda r: (r[0], r[1]),
            )
            max_dd = _compute_series_drawdown([(r[2], r[3]) for r in ordered], positive_threshold)
        else:
            max_dd = _compute_series_drawdown(list(zip(y_true, y_pred)), positive_threshold)
        dd_status = "OK"

    # Cost model: deduct hypothetical round-trip cost (bps / 10000) only on entered trades (yp > positive_threshold)
    entered_mask = [yp > positive_threshold for yp in y_pred]
    entered_trade_count = sum(1 for m in entered_mask if m)
    non_entered_count = n - entered_trade_count
    entered_gross_rets = [yt for yt, m in zip(y_true, entered_mask) if m]
    gross_entered_sum = round(sum(entered_gross_rets), 6)

    cost_scenarios: Dict[str, Dict[str, Any]] = {}
    for bps in cost_bps_list:
        cost = bps / 10000.0
        net_entered = [yt - cost for yt in entered_gross_rets]
        net_entered_sum = round(sum(net_entered), 6)
        avg_per_trade = round(sum(net_entered) / entered_trade_count, 6) if entered_trade_count > 0 else None
        avg_per_eligible = round(sum(net_entered) / n, 6)
        eligible_net_series = [(yt - cost) if m else 0.0 for yt, m in zip(y_true, entered_mask)]
        cost_scenarios[f"{bps}bps"] = {
            "cost_bps": bps,
            "cost_assumption_status": "HYPOTHETICAL_ROUND_TRIP_BPS",
            "eligible_observation_count": n,
            "entered_trade_count": entered_trade_count,
            "non_entered_observation_count": non_entered_count,
            "gross_return_over_entered_trades": gross_entered_sum,
            "net_return_over_entered_trades": net_entered_sum,
            "avg_net_return_per_entered_trade": avg_per_trade,
            "avg_net_contribution_per_eligible_observation": avg_per_eligible,
            "entered_trade_denominator": "entered_trade_count",
            "eligible_observation_denominator": "eligible_observation_count",
            "mean_net_return": avg_per_eligible,
            "median_net_return": round(float(median(eligible_net_series)), 6),
        }

    return {
        "sample_size": n,
        "status": "OK",
        "r2_status": r2_status,
        "oos_r2": oos_r2,
        "mean_return": round(mean_y, 6),
        "median_return": round(med_y, 6),
        "iqr_return": iqr_y,
        "directional_accuracy": dir_acc,
        "directional_accuracy_policy": "STRICT_SIGN_AGREEMENT_EXCLUDING_THRESHOLD_TIES",
        "directional_tie_count": dir_ties,
        "false_positive_rate": fpr,
        "hypothetical_max_drawdown": max_dd,
        "hypothetical_drawdown_status": dd_status,
        "per_symbol_hypothetical_max_drawdown": per_symbol_dd,
        "worst_mae": round(min(mae_values), 6),
        "mean_mae": round(sum(mae_values) / n, 6),
        "trade_entry_rule": f"y_pred > {positive_threshold}",
        "eligible_observation_count": n,
        "entered_trade_count": entered_trade_count,
        "non_entered_observation_count": non_entered_count,
        "cost_scenarios": cost_scenarios,
    }


def _fit_simple_linear_score(
    train_obs: Sequence[Mapping[str, Any]],
    feature_keys: Sequence[str],
    target_key: str,
) -> Tuple[float, Dict[str, float], Dict[str, float]]:
    """Stdlib-only mean-centered univariate-slope ensemble trained strictly on train_obs.

    Any feature containing missing (``None``) values in ``train_obs`` is excluded for that fold
    (weight=0.0) using training-only data, never silently converted to zero.
    """
    y_vals = [float(o["labels"][target_key]) for o in train_obs if o["labels"].get(target_key) is not None]
    if not y_vals:
        return 0.0, {fk: 0.0 for fk in feature_keys}, {fk: 0.0 for fk in feature_keys}
    y_mean = sum(y_vals) / len(y_vals)
    weights: Dict[str, float] = {}
    train_means: Dict[str, float] = {}
    active_keys = [
        fk for fk in feature_keys
        if all(o["features"].get(fk) is not None for o in train_obs)
    ]
    for fk in feature_keys:
        if fk not in active_keys:
            weights[fk] = 0.0
            train_means[fk] = 0.0
            continue
        xs = [float(o["features"][fk]) for o in train_obs]
        x_mean = sum(xs) / len(xs)
        train_means[fk] = x_mean
        denom = sum((x - x_mean) ** 2 for x in xs)
        if denom == 0.0:
            weights[fk] = 0.0
        else:
            cov = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, y_vals))
            weights[fk] = (cov / denom) / max(1, len(active_keys))
    return y_mean, weights, train_means


def _predict_simple_linear_score(obs: Mapping[str, Any], y_mean: float, weights: Mapping[str, float], train_means: Mapping[str, float]) -> float:
    score = y_mean
    for fk, w in weights.items():
        if w == 0.0:
            continue
        val = obs["features"].get(fk)
        if val is None:
            continue
        score += w * (float(val) - train_means[fk])
    return score


def _summarize_fold_deltas(deltas: Sequence[Optional[float]]) -> Dict[str, Any]:
    """Compute strictly descriptive fold-delta statistics without claiming statistical significance."""
    valid = [d for d in deltas if d is not None]
    unavail = len(deltas) - len(valid)
    if not valid:
        return {
            "evaluated_folds_count": 0,
            "unavailable_folds_count": unavail,
            "summary_status": "UNAVAILABLE_NO_EVALUATED_FOLDS",
            "is_statistical_significance": False,
            "mean_fold_delta": None,
            "median_fold_delta": None,
            "min_fold_delta": None,
            "max_fold_delta": None,
            "fold_delta_iqr": None,
            "positive_deltas_count": 0,
            "negative_deltas_count": 0,
            "zero_deltas_count": 0,
        }
    s_valid = sorted(valid)
    return {
        "evaluated_folds_count": len(valid),
        "unavailable_folds_count": unavail,
        "summary_status": "OK",
        "is_statistical_significance": False,
        "mean_fold_delta": round(sum(valid) / len(valid), 6),
        "median_fold_delta": round(float(median(s_valid)), 6),
        "min_fold_delta": round(s_valid[0], 6),
        "max_fold_delta": round(s_valid[-1], 6),
        "fold_delta_iqr": round(_quantile(s_valid, 0.75) - _quantile(s_valid, 0.25), 6),
        "positive_deltas_count": sum(1 for d in valid if d > 0),
        "negative_deltas_count": sum(1 for d in valid if d < 0),
        "zero_deltas_count": sum(1 for d in valid if d == 0),
    }


def _diff_opt(enhanced: Optional[float], baseline: Optional[float]) -> Optional[float]:
    if enhanced is None or baseline is None:
        return None
    return round(enhanced - baseline, 6)


def run_synthetic_walkforward_experiment(
    *,
    seed: int = 42,
    num_sessions: int = 45,
    target_key: str = "R_1",
    mae_key: str = "MAE_1",
    observations_override: Optional[Sequence[Mapping[str, Any]]] = None,
    sessions_override: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Run deterministic synthetic walk-forward comparison (A, B, and C) with full disclosures."""
    if observations_override is not None and sessions_override is not None:
        all_obs = list(observations_override)
        sessions = list(sessions_override)
    else:
        dataset = generate_synthetic_research_dataset(seed=seed, num_sessions=num_sessions)
        sessions = dataset["sessions"]
        all_obs = []
        for sym, bars in dataset["equity_bars"].items():
            for idx, bar in enumerate(bars):
                feats = prepare_features_for_session(
                    sym,
                    bar["session_date"],
                    bars,
                    dataset["market_regimes"],
                    dataset["fo_records"],
                )
                labels = compute_forward_labels(bars, idx)
                all_obs.append({**feats, "labels": labels})

    matched = build_matched_samples(all_obs, target_key=target_key)
    splits = generate_walk_forward_splits(sessions, train_window=15, test_window=5, step=5, max_horizon=5, embargo_sessions=5)

    baseline_keys = ("ret_1d", "ret_5d", "rel_volume", "delivery_pct")
    enhanced_keys = baseline_keys + ("futures_oi_pct_change", "options_pcr")

    def _run_group(group_obs: Sequence[Mapping[str, Any]], fkeys: Sequence[str]) -> Dict[str, Any]:
        y_true_all: List[float] = []
        y_pred_all: List[float] = []
        mae_all: List[float] = []
        symbols_all: List[str] = []
        dates_all: List[str] = []
        for sp in splits:
            tr_set = set(sp["train_sessions"])
            te_set = set(sp["test_sessions"])
            tr = [o for o in group_obs if o["session_date"] in tr_set]
            te = [o for o in group_obs if o["session_date"] in te_set]
            if not tr or not te:
                continue
            y_mean, weights, tr_means = _fit_simple_linear_score(tr, fkeys, target_key)
            for o in te:
                y_true_all.append(float(o["labels"][target_key]))
                y_pred_all.append(_predict_simple_linear_score(o, y_mean, weights, tr_means))
                mae_all.append(float(o["labels"][mae_key]))
                symbols_all.append(str(o["symbol"]))
                dates_all.append(str(o["session_date"]))
        return evaluate_predictions(y_true_all, y_pred_all, mae_all, symbols=symbols_all, session_dates=dates_all)

    eval_a = _run_group(matched["group_a_all_baseline"], baseline_keys)
    eval_b = _run_group(matched["group_b_matched_baseline"], baseline_keys)
    eval_c = _run_group(matched["group_c_matched_enhanced"], enhanced_keys)

    # Fold-by-fold matched evaluation (B vs C on identical observations)
    fold_results: List[Dict[str, Any]] = []
    for fold_idx, sp in enumerate(splits):
        tr_set = set(sp["train_sessions"])
        te_set = set(sp["test_sessions"])
        tr_b = [o for o in matched["group_b_matched_baseline"] if o["session_date"] in tr_set]
        te_b = [o for o in matched["group_b_matched_baseline"] if o["session_date"] in te_set]
        tr_c = [o for o in matched["group_c_matched_enhanced"] if o["session_date"] in tr_set]
        te_c = [o for o in matched["group_c_matched_enhanced"] if o["session_date"] in te_set]

        if not tr_b or not te_b:
            fold_b = evaluate_predictions([], [], [])
        else:
            yb_m, wb, trb_m = _fit_simple_linear_score(tr_b, baseline_keys, target_key)
            fold_b = evaluate_predictions(
                [float(o["labels"][target_key]) for o in te_b],
                [_predict_simple_linear_score(o, yb_m, wb, trb_m) for o in te_b],
                [float(o["labels"][mae_key]) for o in te_b],
                symbols=[str(o["symbol"]) for o in te_b],
                session_dates=[str(o["session_date"]) for o in te_b],
            )

        if not tr_c or not te_c:
            fold_c = evaluate_predictions([], [], [])
        else:
            yc_m, wc, trc_m = _fit_simple_linear_score(tr_c, enhanced_keys, target_key)
            fold_c = evaluate_predictions(
                [float(o["labels"][target_key]) for o in te_c],
                [_predict_simple_linear_score(o, yc_m, wc, trc_m) for o in te_c],
                [float(o["labels"][mae_key]) for o in te_c],
                symbols=[str(o["symbol"]) for o in te_c],
                session_dates=[str(o["session_date"]) for o in te_c],
            )

        fold_results.append({
            "fold_index": fold_idx,
            "train_session_count": len(sp["train_sessions"]),
            "purged_session_count": len(sp["purged_overlap_sessions"]),
            "embargoed_session_count": len(sp["embargoed_sessions"]),
            "test_session_count": len(sp["test_sessions"]),
            "baseline_train_obs_count": len(tr_b),
            "enhanced_train_obs_count": len(tr_c),
            "baseline_test_obs_count": len(te_b),
            "enhanced_test_obs_count": len(te_c),
            "matched_observation_count": len(te_b) if len(te_b) == len(te_c) else 0,
            "baseline_status": fold_b["status"],
            "enhanced_status": fold_c["status"],
            "baseline_r2_status": fold_b["r2_status"],
            "enhanced_r2_status": fold_c["r2_status"],
            "baseline_oos_r2": fold_b["oos_r2"],
            "enhanced_oos_r2": fold_c["oos_r2"],
            "baseline_directional_accuracy": fold_b["directional_accuracy"],
            "enhanced_directional_accuracy": fold_c["directional_accuracy"],
            "baseline_mean_return": fold_b["mean_return"],
            "enhanced_mean_return": fold_c["mean_return"],
            "baseline_mean_mae": fold_b["mean_mae"],
            "enhanced_mean_mae": fold_c["mean_mae"],
            "deltas": {
                "oos_r2_delta": _diff_opt(fold_c["oos_r2"], fold_b["oos_r2"]),
                "directional_accuracy_delta": _diff_opt(fold_c["directional_accuracy"], fold_b["directional_accuracy"]),
                "mean_return_delta": _diff_opt(fold_c["mean_return"], fold_b["mean_return"]),
                "mean_mae_delta": _diff_opt(fold_c["mean_mae"], fold_b["mean_mae"]),
            },
        })

    fold_summary = {
        "total_folds_count": len(fold_results),
        "oos_r2_delta_summary": _summarize_fold_deltas([f["deltas"]["oos_r2_delta"] for f in fold_results]),
        "directional_accuracy_delta_summary": _summarize_fold_deltas([f["deltas"]["directional_accuracy_delta"] for f in fold_results]),
        "statistical_limitations": [
            "Walk-forward folds share overlapping training windows and are not statistically independent.",
            "Five folds are insufficient for statistical inference or hypothesis rejection.",
            "Daily financial observations exhibit serial dependence across adjacent sessions.",
            "Fold-delta IQR is a descriptive spread summary only, not a confidence interval or significance test.",
        ],
    }

    delta_r2 = (
        round(eval_c["oos_r2"] - eval_b["oos_r2"], 6)
        if (eval_c["oos_r2"] is not None and eval_b["oos_r2"] is not None)
        else None
    )
    delta_dir_acc = (
        round(eval_c["directional_accuracy"] - eval_b["directional_accuracy"], 6)
        if (eval_c["directional_accuracy"] is not None and eval_b["directional_accuracy"] is not None)
        else None
    )

    return {
        "data_kind": "SYNTHETIC",
        "predictive_validity": "NOT_ESTABLISHED",
        "real_market_research": "NOT_PERFORMED",
        "seed": seed,
        "target_key": target_key,
        "mae_key": mae_key,
        "splits_count": len(splits),
        "splits": splits,
        "coverage": matched["coverage"],
        "cost_model": "HYPOTHETICAL_PER_TRADE_ROUND_TRIP_BPS_ONLY_ON_Y_PRED_GT_THRESHOLD",
        "evaluations": {
            "A_all_baseline": eval_a,
            "B_matched_baseline": eval_b,
            "C_matched_enhanced": eval_c,
        },
        "fold_results": fold_results,
        "fold_summary": fold_summary,
        "incremental_b_vs_c": {
            "matched_sample_count": matched["coverage"]["matched_sample_count"],
            "delta_oos_r2": delta_r2,
            "delta_directional_accuracy": delta_dir_acc,
        },
    }
