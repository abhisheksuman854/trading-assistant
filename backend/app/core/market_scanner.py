"""Provider-independent NSE Market-Wide Opportunity Scanner (stdlib only).

Builds evidence-backed market overview, breadth, early breakout/strength
detection, relative strength, volume/candle quality, verified delivery &
futures OI participation, and risk/failure intelligence over verified NSE
datasets without fabricating unavailable metrics or promising profits.
"""

from __future__ import annotations

import csv
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.data.base import DataStatus, verify_provenance_seal
from app.data.session_clock import IST_ZONE, IndianMarketSessionClock
from backend.app.core.breakout_intelligence import (
    DEFAULT_ATR_PERIOD,
    DEFAULT_BREAKOUT_LOOKBACK,
    DEFAULT_DISCONTINUITY_PCT,
    DEFAULT_SMA_LONG,
    DEFAULT_SMA_SHORT,
    _causal_atr,
    _trailing_sma,
    compute_universe_breadth,
    is_valid_ohlcv_bar,
    validate_bar_series,
)
from backend.app.core.delivery_intelligence import (
    combine_delivery_with_market_context,
    evaluate_delivery_history,
    normalize_session_date,
)
from backend.app.core.fo_oi_intelligence import evaluate_futures_oi
from backend.app.config.paths import resolve_research_data_root


# Unified observation classification categories
OBS_EXCHANGE_OBSERVED = "EXCHANGE_OBSERVED"
OBS_BROKER_QUOTE = "BROKER_QUOTE"
OBS_HISTORICAL = "HISTORICAL"
OBS_CALCULATED = "CALCULATED"
OBS_SIMULATED = "SIMULATED"
OBS_IMAGE_EXTRACTED = "IMAGE_EXTRACTED"
OBS_UNAVAILABLE = "UNAVAILABLE"

SUPPORTED_OBSERVATION_CATEGORIES: Tuple[str, ...] = (
    OBS_EXCHANGE_OBSERVED,
    OBS_BROKER_QUOTE,
    OBS_HISTORICAL,
    OBS_CALCULATED,
    OBS_SIMULATED,
    OBS_IMAGE_EXTRACTED,
    OBS_UNAVAILABLE,
)

DEFAULT_EXTENDED_BREAKOUT_LOOKBACK = 50
DEFAULT_RS_SHORT_WINDOW = 5
DEFAULT_RS_LONG_WINDOW = 20
DEFAULT_MIN_TURNOVER_CR = 1.0  # Minimum 1 Cr INR daily turnover liquidity screen
DEFAULT_APPROACHING_HIGH_PCT = -3.0

KNOWN_NSE_SECTOR_INDICES: Tuple[str, ...] = (
    "Nifty Bank",
    "Nifty IT",
    "Nifty Auto",
    "Nifty Pharma",
    "Nifty FMCG",
    "Nifty Metal",
    "Nifty Energy",
    "Nifty Realty",
    "Nifty Fin Service",
    "Nifty PSU Bank",
    "Nifty Private Bank",
    "Nifty Media",
    "Nifty Infra",
    "Nifty PSE",
    "Nifty Commodities",
    "Nifty Healthcare Index",
    "Nifty Consumer Durables",
    "Nifty Oil & Gas",
    "Nifty Midcap 50",
    "Nifty Midcap 100",
    "Nifty Smallcap 100",
)

SCANNER_DISCLOSURES: Tuple[str, ...] = (
    "Research-ranking scores order observable technical/participation evidence only; they are NOT probabilities of profit or guaranteed outcomes.",
    "Entry prices, stop-losses, targets, win rates, and expectancy are intentionally omitted (never fabricated).",
    "Daily public NSE EOD prices are unadjusted exchange close prices; >=35% overnight price jumps are screened as potential unverified corporate-action discontinuities.",
    "Delivery percentage and futures OI measure market activity only and do not establish institutional or insider buying/selling intent.",
    "Calculated indicators (SMA, ATR, relative strength, volume ratio, research scores) carry CALCULATED provenance and are never raw exchange observations.",
)


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip().replace(",", "")
    if not s or s.lower() in {"-", "na", "n/a", "null", "none", "nan", "inf", "-inf"}:
        return None
    try:
        out = float(s)
        return out if (out == out and abs(out) != float("inf")) else None
    except ValueError:
        return None


def _safe_int(val: Any) -> Optional[int]:
    f = _safe_float(val)
    if f is None or not f.is_integer():
        return None
    return int(f)


def _clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, value))


def _pct_return(curr: Optional[float], prev: Optional[float]) -> Optional[float]:
    if curr is None or prev is None or prev <= 0 or curr <= 0:
        return None
    return round(((curr - prev) / prev) * 100.0, 4)


def _find_benchmark_bars(
    indices_by_name_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    preferred_names: Sequence[str] = ("Nifty 50", "NIFTY 50", "NIFTY50"),
) -> Tuple[Optional[str], Dict[str, Mapping[str, Any]]]:
    lowered = {k.strip().lower(): k for k in indices_by_name_date.keys()}
    for name in preferred_names:
        matched_key = lowered.get(name.strip().lower())
        if matched_key:
            return matched_key, dict(indices_by_name_date[matched_key])
    return None, {}


def classify_nifty_pivot_regime(
    ordered_dates: Sequence[str],
    benchmark_by_date: Mapping[str, Mapping[str, Any]],
    target_date: str,
) -> Dict[str, Any]:
    """Causal k=2 confirmed-pivot market regime classifier strictly <= target_date."""
    causal_dates = [d for d in sorted(ordered_dates) if d <= target_date and d in benchmark_by_date]
    bars: List[Dict[str, float]] = []
    valid_dates: List[str] = []
    for d in causal_dates:
        raw = benchmark_by_date[d]
        o, h, l, c = _safe_float(raw.get("open")), _safe_float(raw.get("high")), _safe_float(raw.get("low")), _safe_float(raw.get("close"))
        if None in (o, h, l, c) or o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
            continue
        bars.append({"open": float(o), "high": float(h), "low": float(l), "close": float(c)})
        valid_dates.append(d)

    if target_date not in valid_dates:
        return {
            "regime": OBS_UNAVAILABLE,
            "reason": "BENCHMARK_MISSING_TARGET_SESSION",
            "confirmed_swing_highs": 0,
            "confirmed_swing_lows": 0,
        }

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

    last_change_t = -999
    final_reg = "INSUFFICIENT_PIVOTS"
    for t in range(len(valid_dates)):
        if t > 0 and base_reg[t] != base_reg[t - 1] and base_reg[t - 1] != "INSUFFICIENT_PIVOTS":
            last_change_t = t
        if 0 <= (t - last_change_t) <= 1 and base_reg[t] != "INSUFFICIENT_PIVOTS":
            final_reg = "TRANSITION"
        else:
            final_reg = base_reg[t]

    return {
        "regime": final_reg,
        "confirmed_swing_highs": len(sh),
        "confirmed_swing_lows": len(sl),
        "sessions_evaluated": len(valid_dates),
        "provenance": OBS_CALCULATED,
    }


def _compute_extended_breadth(
    session_date: str,
    session_dates: Sequence[str],
    bars_by_isin_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    *,
    discontinuity_threshold_pct: float = DEFAULT_DISCONTINUITY_PCT,
) -> Dict[str, Any]:
    """Compute base 20D/50D SMA breadth + 50D closing highs/lows and regime descriptor."""
    base = compute_universe_breadth(
        session_date,
        session_dates,
        bars_by_isin_date,
        historical_membership_verified=False,
        universe_label="LOCAL_VERIFIED_NSE_EOD",
        discontinuity_threshold_pct=discontinuity_threshold_pct,
    )

    causal = [d for d in sorted(session_dates) if d <= session_date]
    new_50d_highs = 0
    new_50d_lows = 0
    eligible_50d_high_low = 0
    if session_date in causal and len(causal) >= DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1:
        for isin, bmap in bars_by_isin_date.items():
            val50, bars50 = validate_bar_series(
                isin,
                bmap,
                causal,
                session_date,
                required_window=DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1,
                discontinuity_threshold_pct=discontinuity_threshold_pct,
            )
            if val50.is_valid and len(bars50) >= DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1:
                closes = [b["close"] for b in bars50]
                prior_50 = closes[-(DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1):-1]
                eligible_50d_high_low += 1
                if closes[-1] > max(prior_50):
                    new_50d_highs += 1
                if closes[-1] < min(prior_50):
                    new_50d_lows += 1

    pct20 = base.get("pct_above_20_sma")
    ad_ratio = base.get("advance_decline_ratio")
    if base.get("status") != "OK":
        breadth_regime = OBS_UNAVAILABLE
    elif isinstance(pct20, (int, float)) and isinstance(ad_ratio, (int, float)):
        if pct20 >= 60.0 and ad_ratio >= 1.25:
            breadth_regime = "STRONG_CONSTRUCTIVE_BREADTH"
        elif pct20 >= 45.0 and ad_ratio >= 0.90:
            breadth_regime = "NEUTRAL_TO_CONSTRUCTIVE_BREADTH"
        elif pct20 < 35.0 or ad_ratio < 0.70:
            breadth_regime = "WEAK_RISK_OFF_BREADTH"
        else:
            breadth_regime = "MIXED_BREADTH"
    elif isinstance(ad_ratio, (int, float)):
        breadth_regime = "CONSTRUCTIVE_ADVANCES_SHORT_HISTORY" if ad_ratio >= 1.2 else (
            "WEAK_DECLINES_SHORT_HISTORY" if ad_ratio < 0.8 else "MIXED_SHORT_HISTORY"
        )
    else:
        breadth_regime = "LIMITED_BREADTH"

    return {
        **base,
        "new_50d_closing_highs": new_50d_highs if eligible_50d_high_low > 0 else None,
        "new_50d_closing_lows": new_50d_lows if eligible_50d_high_low > 0 else None,
        "eligible_50d_high_low_count": eligible_50d_high_low,
        "breadth_regime": breadth_regime,
        "provenance": OBS_CALCULATED if base.get("status") == "OK" else OBS_UNAVAILABLE,
    }


def _compute_sector_index_strength(
    session_date: str,
    ordered_dates: Sequence[str],
    indices_by_name_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    benchmark_returns: Mapping[str, Optional[float]],
    observation_category: str = OBS_EXCHANGE_OBSERVED,
) -> Dict[str, Any]:
    """Compute sector strength ONLY from verified NSE sector index series (never fabricated)."""
    causal = [d for d in sorted(ordered_dates) if d <= session_date]
    idx_lookup = {name.strip().lower(): name for name in indices_by_name_date.keys()}
    sectors: List[Dict[str, Any]] = []

    for sector_name in KNOWN_NSE_SECTOR_INDICES:
        actual_key = idx_lookup.get(sector_name.lower())
        if not actual_key:
            continue
        series = indices_by_name_date.get(actual_key) or {}
        curr_bar = series.get(session_date)
        if not curr_bar:
            continue
        curr_close = _safe_float(curr_bar.get("close"))
        if curr_close is None or curr_close <= 0:
            continue

        prior_dates = [d for d in causal if d < session_date and d in series]
        c_1d = _safe_float(series[prior_dates[-1]].get("close")) if len(prior_dates) >= 1 else None
        c_5d = _safe_float(series[prior_dates[-5]].get("close")) if len(prior_dates) >= 5 else None
        c_20d = _safe_float(series[prior_dates[-20]].get("close")) if len(prior_dates) >= 20 else None

        r_1d = _pct_return(curr_close, c_1d)
        if r_1d is None:
            r_1d = _safe_float(curr_bar.get("pct_change"))
        r_5d = _pct_return(curr_close, c_5d)
        r_20d = _pct_return(curr_close, c_20d)

        bench_5d = benchmark_returns.get("return_5d_pct")
        bench_1d = benchmark_returns.get("return_1d_pct")
        rs_1d = round(r_1d - bench_1d, 4) if (r_1d is not None and bench_1d is not None) else None
        rs_5d = round(r_5d - bench_5d, 4) if (r_5d is not None and bench_5d is not None) else None

        sectors.append({
            "index_name": actual_key,
            "session_date": session_date,
            "close": round(curr_close, 2),
            "return_1d_pct": r_1d,
            "return_5d_pct": r_5d,
            "return_20d_pct": r_20d,
            "rs_vs_nifty_1d_pct": rs_1d,
            "rs_vs_nifty_5d_pct": rs_5d,
            "provenance": {
                "close": OBS_EXCHANGE_OBSERVED if observation_category == OBS_EXCHANGE_OBSERVED else observation_category,
                "returns_and_rs": OBS_CALCULATED,
            },
        })

    sectors.sort(
        key=lambda row: (
            -(row["rs_vs_nifty_5d_pct"] if row["rs_vs_nifty_5d_pct"] is not None else (row["rs_vs_nifty_1d_pct"] if row["rs_vs_nifty_1d_pct"] is not None else -9999.0)),
            row["index_name"],
        )
    )
    return {
        "status": "AVAILABLE" if sectors else OBS_UNAVAILABLE,
        "scope": "OFFICIAL_NSE_SECTOR_INDICES_ONLY",
        "equity_sector_mapping_status": OBS_UNAVAILABLE,
        "note": "Strength reflects verified NSE Sector Indices; individual CM equity rows do not carry verified exchange sector classifications unless supplied separately.",
        "sectors": sectors,
    }


def _evaluate_instrument_candidate(
    isin: str,
    bars_for_isin: Mapping[str, Mapping[str, Any]],
    causal_dates: Sequence[str],
    session_date: str,
    benchmark_by_date: Mapping[str, Mapping[str, Any]],
    benchmark_returns: Mapping[str, Optional[float]],
    breadth_summary: Mapping[str, Any],
    *,
    delivery_records: Sequence[Mapping[str, Any]] = (),
    futures_oi_by_symbol: Optional[Mapping[str, Mapping[str, Any]]] = None,
    sector_by_symbol: Optional[Mapping[str, str]] = None,
    data_source: str = "PUBLIC_NSE_EOD",
    observation_category: str = OBS_EXCHANGE_OBSERVED,
    timeframe: str = "1D_EOD",
    freshness_status: str = "HISTORICAL_EOD",
    min_turnover_cr: float = DEFAULT_MIN_TURNOVER_CR,
    discontinuity_threshold_pct: float = DEFAULT_DISCONTINUITY_PCT,
) -> Dict[str, Any]:
    """Deterministically evaluate a single security strictly <= session_date."""
    # Check for mixed future dates or wrong observation date on supplied bars
    all_raw_dates = sorted({str(d) for d in bars_for_isin.keys() if d})
    curr_raw = bars_for_isin.get(session_date)

    # Identify symbol conservatively
    sample_meta = curr_raw or (bars_for_isin[all_raw_dates[-1]] if all_raw_dates else {})
    symbol = str((sample_meta or {}).get("symbol") or isin).strip().upper()
    series_code = str((sample_meta or {}).get("series") or "EQ").strip().upper()
    exchange = str((sample_meta or {}).get("exchange") or "NSE").strip().upper()
    source_file = str((sample_meta or {}).get("source_file") or OBS_UNAVAILABLE)

    sector_verified = (sector_by_symbol or {}).get(symbol)
    sector_label = str(sector_verified).strip() if sector_verified else OBS_UNAVAILABLE

    risk_flags: List[str] = []
    missing_flags: List[str] = []
    qual_reasons: List[str] = []
    reject_reasons: List[str] = []

    if curr_raw is None:
        latest_obs = all_raw_dates[-1] if all_raw_dates else None
        if latest_obs and latest_obs != session_date:
            risk_flags.append("MIXED_OBSERVATION_DATES")
            reject_reasons.append(f"Latest bar date ({latest_obs}) does not match target session ({session_date}).")
        else:
            missing_flags.append("MISSING_SESSION_BAR")
            reject_reasons.append(f"No verified bar found on {session_date}.")
        return {
            "symbol": symbol,
            "isin": isin,
            "series": series_code,
            "exchange": exchange,
            "sector": sector_label,
            "observation_date": session_date,
            "observation_timestamp": f"{session_date}T15:30:00+05:30" if timeframe == "1D_EOD" else None,
            "timeframe": timeframe,
            "data_source": data_source,
            "observation_category": OBS_UNAVAILABLE,
            "freshness_status": freshness_status,
            "adjustment_status": "UNADJUSTED_RAW_EXCHANGE_PRICE",
            "source_file": source_file,
            "last_price": None,
            "last_price_label": "UNAVAILABLE",
            "prev_close": None,
            "daily_change_pct": None,
            "volume": None,
            "turnover_cr": None,
            "breakout_status": OBS_UNAVAILABLE,
            "prior_20d_closing_high": None,
            "prior_50d_closing_high": None,
            "distance_from_20d_high_pct": None,
            "relative_strength": {"vs_nifty_1d_pct": None, "vs_nifty_5d_pct": None, "vs_nifty_20d_pct": None, "status": OBS_UNAVAILABLE},
            "volume_confirmation": {"volume_ratio_20d": None, "avg_volume_20d": None, "status": OBS_UNAVAILABLE},
            "candle_quality": {"close_location_value": None, "body_pct": None, "atr_14": None, "atr_extension": None, "status": OBS_UNAVAILABLE},
            "delivery_participation": {"status": OBS_UNAVAILABLE, "delivery_pct": None},
            "futures_oi": {"status": OBS_UNAVAILABLE},
            "risk_flags": sorted(set(risk_flags)),
            "missing_data_flags": sorted(set(missing_flags)),
            "component_scores": {},
            "evidence_completeness_pct": 0.0,
            "overall_research_score": None,
            "score_semantics": "DETERMINISTIC_RESEARCH_RANKING_NOT_WIN_PROBABILITY",
            "validation_tier": "REJECTED",
            "category": "REJECTED",
            "qualification_reasons": qual_reasons,
            "rejection_reasons": reject_reasons,
        }

    # Check bar timeframe consistency if explicitly tagged
    bar_tf = curr_raw.get("timeframe")
    if bar_tf and str(bar_tf).strip() != timeframe:
        risk_flags.append("INCOMPATIBLE_TIMEFRAME")
        reject_reasons.append(f"Instrument bar timeframe ({bar_tf}) does not match scanner timeframe ({timeframe}).")

    val21, bars21 = validate_bar_series(
        isin,
        bars_for_isin,
        causal_dates,
        session_date,
        required_window=DEFAULT_BREAKOUT_LOOKBACK + 1,
        discontinuity_threshold_pct=discontinuity_threshold_pct,
    )
    if val21.invalid_bar_dates:
        risk_flags.append("INVALID_OHLCV_RELATIONSHIP")
        reject_reasons.append(f"Invalid OHLCV values observed on {', '.join(val21.invalid_bar_dates[:3])}.")
    if val21.has_discontinuity:
        risk_flags.append("SUSPICIOUS_CA_DISCONTINUITY")
        reject_reasons.append(
            f"Unverified >={discontinuity_threshold_pct:.0f}% close-to-close discontinuity on {', '.join(val21.discontinuity_dates)}; excluded for corporate-action safety."
        )
    if val21.has_missing_bars:
        missing_flags.append("MISSING_HISTORICAL_BARS")

    if not val21.has_session_bar or not bars21:
        return {
            "symbol": symbol,
            "isin": isin,
            "series": series_code,
            "exchange": exchange,
            "sector": sector_label,
            "observation_date": session_date,
            "observation_timestamp": str(curr_raw.get("timestamp") or f"{session_date}T15:30:00+05:30"),
            "timeframe": timeframe,
            "data_source": data_source,
            "observation_category": OBS_UNAVAILABLE,
            "freshness_status": freshness_status,
            "adjustment_status": "UNADJUSTED_RAW_EXCHANGE_PRICE",
            "source_file": source_file,
            "last_price": None,
            "last_price_label": "INVALID_OHLCV",
            "prev_close": None,
            "daily_change_pct": None,
            "volume": None,
            "turnover_cr": None,
            "breakout_status": OBS_UNAVAILABLE,
            "prior_20d_closing_high": None,
            "prior_50d_closing_high": None,
            "distance_from_20d_high_pct": None,
            "relative_strength": {"vs_nifty_1d_pct": None, "vs_nifty_5d_pct": None, "vs_nifty_20d_pct": None, "status": OBS_UNAVAILABLE},
            "volume_confirmation": {"volume_ratio_20d": None, "avg_volume_20d": None, "status": OBS_UNAVAILABLE},
            "candle_quality": {"close_location_value": None, "body_pct": None, "atr_14": None, "atr_extension": None, "status": OBS_UNAVAILABLE},
            "delivery_participation": {"status": OBS_UNAVAILABLE, "delivery_pct": None},
            "futures_oi": {"status": OBS_UNAVAILABLE},
            "risk_flags": sorted(set(risk_flags)),
            "missing_data_flags": sorted(set(missing_flags + ["INVALID_SESSION_BAR"])),
            "component_scores": {},
            "evidence_completeness_pct": 0.0,
            "overall_research_score": None,
            "score_semantics": "DETERMINISTIC_RESEARCH_RANKING_NOT_WIN_PROBABILITY",
            "validation_tier": "REJECTED",
            "category": "REJECTED",
            "qualification_reasons": qual_reasons,
            "rejection_reasons": reject_reasons or ["Session bar failed OHLCV validation."],
        }

    curr = bars21[-1]
    curr_close = float(curr["close"])
    curr_open = float(curr["open"])
    curr_high = float(curr["high"])
    curr_low = float(curr["low"])
    curr_vol = float(curr["volume"])

    raw_turnover = _safe_float(curr_raw.get("turnover"))
    if raw_turnover is None or raw_turnover <= 0:
        # Derive INR turnover only when volume > 0
        raw_turnover = (curr_close * curr_vol) if curr_vol > 0 else None
    turnover_cr = round(raw_turnover / 1e7, 4) if raw_turnover is not None else None

    # Previous close (prefer prior causal bar close, else exchange prev_close when present)
    prior_bars = [b for b in bars21 if b["date"] < session_date]
    prev_close = prior_bars[-1]["close"] if prior_bars else _safe_float(curr_raw.get("prev_close"))
    daily_change_pct = _pct_return(curr_close, prev_close)

    # Check liquidity
    if curr_vol <= 0 or turnover_cr is None or turnover_cr < min_turnover_cr:
        risk_flags.append("LOW_LIQUIDITY")
        reject_reasons.append(
            f"Turnover ({turnover_cr if turnover_cr is not None else 'UNAVAILABLE'} Cr) or volume ({int(curr_vol)}) below liquidity threshold ({min_turnover_cr} Cr)."
        )

    # Relative strength vs NIFTY 50 strictly aligned by date
    bars_by_dt = {b["date"]: b for b in bars21}
    dates_present = [b["date"] for b in bars21]

    def _aligned_rs(lookback: int) -> Optional[float]:
        if len(dates_present) < lookback + 1:
            return None
        base_dt = dates_present[-(lookback + 1)]
        b_curr = benchmark_by_date.get(session_date)
        b_base = benchmark_by_date.get(base_dt)
        s_ret = _pct_return(curr_close, bars_by_dt[base_dt]["close"])
        bench_ret = _pct_return(
            _safe_float(b_curr.get("close")) if b_curr else None,
            _safe_float(b_base.get("close")) if b_base else None,
        )
        if s_ret is None or bench_ret is None:
            return None
        return round(s_ret - bench_ret, 4)

    rs_1d = round(daily_change_pct - benchmark_returns["return_1d_pct"], 4) if (
        daily_change_pct is not None and benchmark_returns.get("return_1d_pct") is not None
    ) else _aligned_rs(1)
    rs_5d = _aligned_rs(DEFAULT_RS_SHORT_WINDOW)
    rs_20d = _aligned_rs(DEFAULT_RS_LONG_WINDOW)

    if rs_1d is None and rs_5d is None and rs_20d is None:
        missing_flags.append("RELATIVE_STRENGTH_UNAVAILABLE")
    elif (rs_20d is not None and rs_20d < 0) or (rs_5d is not None and rs_5d < -2.0):
        risk_flags.append("WEAK_RELATIVE_STRENGTH")

    # Moving averages & 20D/50D highs
    closes = [b["close"] for b in bars21]
    has_20_history = (not val21.has_missing_bars) and (len(bars21) >= DEFAULT_BREAKOUT_LOOKBACK + 1)
    sma_20 = round(_trailing_sma(closes, DEFAULT_SMA_SHORT), 4) if (not val21.has_missing_bars and len(closes) >= DEFAULT_SMA_SHORT) else None

    val50, bars50 = validate_bar_series(
        isin,
        bars_for_isin,
        causal_dates,
        session_date,
        required_window=DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1,
        discontinuity_threshold_pct=discontinuity_threshold_pct,
    )
    has_50_history = val50.is_valid and len(bars50) >= DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1
    sma_50 = round(_trailing_sma([b["close"] for b in bars50], DEFAULT_SMA_LONG), 4) if (val50.is_valid and len(bars50) >= DEFAULT_SMA_LONG) else None

    prior_20_closing_high: Optional[float] = None
    prior_20_intraday_high: Optional[float] = None
    distance_from_20d_high_pct: Optional[float] = None
    prior_50_closing_high: Optional[float] = None
    avg_vol_20: Optional[float] = None
    volume_ratio: Optional[float] = None
    atr_14: Optional[float] = None
    atr_extension: Optional[float] = None

    if has_20_history:
        prior_20 = bars21[-(DEFAULT_BREAKOUT_LOOKBACK + 1):-1]
        prior_20_closing_high = round(max(b["close"] for b in prior_20), 4)
        prior_20_intraday_high = round(max(b["high"] for b in prior_20), 4)
        if prior_20_closing_high > 0:
            distance_from_20d_high_pct = round(((curr_close - prior_20_closing_high) / prior_20_closing_high) * 100.0, 4)
        avg_v = sum(b["volume"] for b in prior_20) / len(prior_20)
        avg_vol_20 = round(avg_v, 2) if avg_v > 0 else None
        if avg_vol_20 and avg_vol_20 > 0:
            volume_ratio = round(curr_vol / avg_vol_20, 4)
        else:
            missing_flags.append("VOLUME_BASELINE_UNAVAILABLE")
        atr_14_raw = _causal_atr(bars21, DEFAULT_ATR_PERIOD)
        atr_14 = round(atr_14_raw, 4) if atr_14_raw is not None else None
        if atr_14 is not None and atr_14 > 0 and prior_20_closing_high is not None:
            atr_extension = round((curr_close - prior_20_closing_high) / atr_14, 4)
    else:
        missing_flags.append("INSUFFICIENT_20D_HISTORY")
        risk_flags.append("INSUFFICIENT_HISTORY")
        reject_reasons.append(
            f"Requires {DEFAULT_BREAKOUT_LOOKBACK + 1} contiguous valid sessions for 20D breakout evaluation (observed {len(bars21)})."
        )

    if has_50_history:
        prior_50 = bars50[-(DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1):-1]
        prior_50_closing_high = round(max(b["close"] for b in prior_50), 4)
    else:
        missing_flags.append("INSUFFICIENT_50D_HISTORY")

    # Candle quality
    bar_range = curr_high - curr_low
    if bar_range > 0:
        clv: Optional[float] = round((curr_close - curr_low) / bar_range, 4)
        body_pct: Optional[float] = round(abs(curr_close - curr_open) / bar_range, 4)
    else:
        clv = None
        body_pct = None
        missing_flags.append("ZERO_RANGE_CANDLE")

    # Delivery participation (verified records only)
    deliv_info: Dict[str, Any] = {
        "status": OBS_UNAVAILABLE,
        "deliverable_qty": None,
        "delivery_pct": None,
        "abs_pct_point_change": None,
        "vs_trailing_avg_pct_points": None,
        "trailing_avg_delivery_pct": None,
        "labels": ["DELIVERY_DATA_UNAVAILABLE"],
        "provenance": OBS_UNAVAILABLE,
    }
    if delivery_records:
        deliv_id = f"ISIN:{isin}" if isin else f"SYM:{symbol}"
        d_rep = evaluate_delivery_history(
            deliv_id,
            delivery_records,
            session_date,
            series=series_code,
            trailing_window=20,
            expected_session_dates=causal_dates,
        )
        raw_d = d_rep.get("raw_measurements") or {}
        comp_d = d_rep.get("derived_comparisons") or {}
        curr_dpct = raw_d.get("current_delivery_pct")
        if curr_dpct is not None:
            deliv_info = {
                "status": "AVAILABLE",
                "deliverable_qty": raw_d.get("current_deliverable_qty"),
                "delivery_pct": curr_dpct,
                "previous_delivery_pct": raw_d.get("previous_delivery_pct"),
                "abs_pct_point_change": comp_d.get("abs_pct_point_change"),
                "vs_trailing_avg_pct_points": comp_d.get("vs_trailing_avg_pct_points"),
                "trailing_avg_delivery_pct": comp_d.get("trailing_avg_delivery_pct"),
                "labels": list(d_rep.get("interpretation_labels") or []),
                "quality_flags": list(d_rep.get("data_quality_flags") or []),
                "provenance": OBS_EXCHANGE_OBSERVED,
            }
        else:
            deliv_info["quality_flags"] = list(d_rep.get("data_quality_flags") or [])
            missing_flags.append("DELIVERY_DATA_UNAVAILABLE")
    else:
        missing_flags.append("DELIVERY_DATA_UNAVAILABLE")

    # Verified Futures OI (if supplied)
    fo_info: Dict[str, Any] = {"status": OBS_UNAVAILABLE, "provenance": OBS_UNAVAILABLE}
    if futures_oi_by_symbol and symbol in futures_oi_by_symbol:
        fo_entry = dict(futures_oi_by_symbol[symbol])
        if fo_entry.get("oi_unit_status") == "KNOWN" and fo_entry.get("current_oi") is not None:
            fo_info = {
                "status": "AVAILABLE",
                "current_oi": fo_entry.get("current_oi"),
                "oi_change": fo_entry.get("oi_change"),
                "price_oi_quadrant": fo_entry.get("price_oi_quadrant"),
                "oi_unit": fo_entry.get("oi_unit"),
                "is_rollover_window": fo_entry.get("is_rollover_window"),
                "provenance": OBS_EXCHANGE_OBSERVED,
            }
        else:
            missing_flags.append("FO_OI_UNAVAILABLE_UNVERIFIED_UNITS")
    else:
        missing_flags.append("FO_OI_UNAVAILABLE")

    # Breakout & Failed-Breakout classification
    breakout_status = "INSUFFICIENT_HISTORY"
    new_50d_high = False
    if has_20_history and prior_20_closing_high is not None and prior_20_intraday_high is not None:
        new_50d_high = bool(has_50_history and prior_50_closing_high is not None and curr_close > prior_50_closing_high)
        prior_recent_breakout_failed = False
        if len(bars21) >= DEFAULT_BREAKOUT_LOOKBACK + 3:
            for offset in (2, 3):
                idx = len(bars21) - offset
                if idx >= DEFAULT_BREAKOUT_LOOKBACK:
                    ref_slice = bars21[idx - DEFAULT_BREAKOUT_LOOKBACK:idx]
                    ref_high = max(b["close"] for b in ref_slice)
                    if bars21[idx]["close"] > ref_high and curr_close <= ref_high:
                        prior_recent_breakout_failed = True
                        break

        intraday_failed = (curr_high > prior_20_intraday_high and curr_close <= prior_20_closing_high)
        if curr_close > prior_20_closing_high:
            if clv is not None and clv < 0.45:
                risk_flags.append("POOR_CANDLE_QUALITY")
            if volume_ratio is not None and volume_ratio < 1.0:
                risk_flags.append("WEAK_VOLUME_BREAKOUT")
            if atr_extension is not None and atr_extension > 2.0:
                risk_flags.append("EXCESSIVE_EXTENSION")
            elif distance_from_20d_high_pct is not None and distance_from_20d_high_pct > 5.0:
                risk_flags.append("EXCESSIVE_EXTENSION")

            if curr_close > prior_20_intraday_high:
                breakout_status = "CONFIRMED_20D_HIGH_BREAKOUT"
            else:
                breakout_status = "CONFIRMED_20D_CLOSING_BREAKOUT"
        elif intraday_failed or prior_recent_breakout_failed:
            breakout_status = "FAILED_BREAKOUT_REVERSAL"
            risk_flags.append("FAILED_BREAKOUT_REVERSAL")
        elif (
            distance_from_20d_high_pct is not None
            and DEFAULT_APPROACHING_HIGH_PCT <= distance_from_20d_high_pct <= 0.0
            and (daily_change_pct is not None and daily_change_pct > 0)
            and (rs_5d is None or rs_5d >= -0.5)
        ):
            breakout_status = "APPROACHING_BREAKOUT"
        elif (
            (rs_20d is not None and rs_20d < -3.0)
            or (rs_5d is not None and rs_5d < -2.0)
            or (sma_20 is not None and curr_close < sma_20 and (daily_change_pct or 0) < 0)
        ):
            breakout_status = "DETERIORATING_MOMENTUM"
        else:
            breakout_status = "CONSOLIDATION_NO_BREAKOUT"

    if sma_20 is not None and curr_close > sma_20:
        qual_reasons.append(f"Close ₹{curr_close:,.2f} above 20-day SMA ₹{sma_20:,.2f}")
    if has_20_history and breakout_status in {"CONFIRMED_20D_HIGH_BREAKOUT", "CONFIRMED_20D_CLOSING_BREAKOUT"}:
        qual_reasons.append(
            f"Closed above 20D closing high (₹{prior_20_closing_high:,.2f}; +{distance_from_20d_high_pct:.2f}%)"
        )
        if new_50d_high:
            qual_reasons.append(f"Also cleared 50D closing high (₹{prior_50_closing_high:,.2f})")
    elif breakout_status == "APPROACHING_BREAKOUT":
        qual_reasons.append(
            f"Approaching 20D closing high ₹{prior_20_closing_high:,.2f} ({distance_from_20d_high_pct:.2f}% away)"
        )
    elif breakout_status == "FAILED_BREAKOUT_REVERSAL":
        reject_reasons.append("Failed to hold above prior 20D breakout resistance (reversal signal).")

    if rs_20d is not None and rs_20d > 0:
        qual_reasons.append(f"Outperforming NIFTY 50 over 20D ({rs_20d:+.2f}%)")
    if rs_5d is not None and rs_5d > 0:
        qual_reasons.append(f"Outperforming NIFTY 50 over 5D ({rs_5d:+.2f}%)")
    if volume_ratio is not None:
        if volume_ratio >= 1.5:
            qual_reasons.append(f"Strong volume expansion ({volume_ratio:.2f}x 20D avg)")
        elif volume_ratio >= 1.2:
            qual_reasons.append(f"Volume confirmation ({volume_ratio:.2f}x 20D avg)")
    if clv is not None and clv >= 0.70:
        qual_reasons.append(f"Strong closing candle quality (CLV {clv:.2f})")
    if deliv_info.get("status") == "AVAILABLE" and deliv_info.get("delivery_pct") is not None:
        dp = deliv_info["delivery_pct"]
        if deliv_info.get("vs_trailing_avg_pct_points") is not None and deliv_info["vs_trailing_avg_pct_points"] > 0:
            qual_reasons.append(
                f"Delivery {dp:.1f}% ({deliv_info['vs_trailing_avg_pct_points']:+.1f} pts vs 20D avg)"
            )
        else:
            qual_reasons.append(f"Verified delivery {dp:.1f}%")

    # Component scores (strictly calculated only over available metrics; never coerce None -> 0)
    component_scores: Dict[str, Optional[float]] = {
        "trend_breakout_score": None,
        "relative_strength_score": None,
        "volume_confirmation_score": None,
        "candle_quality_score": None,
        "delivery_participation_score": None,
    }
    weighted_terms: List[Tuple[float, float]] = []

    if has_20_history and distance_from_20d_high_pct is not None:
        if breakout_status == "CONFIRMED_20D_HIGH_BREAKOUT":
            tb = 90.0 + (10.0 if new_50d_high else 0.0)
        elif breakout_status == "CONFIRMED_20D_CLOSING_BREAKOUT":
            tb = 80.0 + (10.0 if new_50d_high else 0.0)
        elif breakout_status == "APPROACHING_BREAKOUT":
            tb = 68.0 + max(0.0, (3.0 + distance_from_20d_high_pct) * 3.0)
        elif breakout_status == "FAILED_BREAKOUT_REVERSAL":
            tb = 20.0
        elif breakout_status == "DETERIORATING_MOMENTUM":
            tb = 15.0
        else:
            above_smas = (15.0 if (sma_20 and curr_close > sma_20) else 0.0) + (15.0 if (sma_50 and curr_close > sma_50) else 0.0)
            tb = _clamp(40.0 + above_smas + max(-25.0, distance_from_20d_high_pct * 2.0))
        component_scores["trend_breakout_score"] = round(tb, 2)
        weighted_terms.append((tb, 0.30))

    if rs_20d is not None or rs_5d is not None:
        rs_val = rs_20d if rs_20d is not None else rs_5d
        rs_score = _clamp(50.0 + (float(rs_val) * 3.5))
        if rs_20d is not None and rs_5d is not None and rs_5d > 0 and rs_20d > 0:
            rs_score = _clamp(rs_score + 8.0)
        component_scores["relative_strength_score"] = round(rs_score, 2)
        weighted_terms.append((rs_score, 0.25))

    if volume_ratio is not None:
        if volume_ratio >= 2.0:
            vs = 95.0
        elif volume_ratio >= 1.5:
            vs = 80.0 + (volume_ratio - 1.5) * 30.0
        elif volume_ratio >= 1.2:
            vs = 65.0 + (volume_ratio - 1.2) * 50.0
        elif volume_ratio >= 1.0:
            vs = 50.0 + (volume_ratio - 1.0) * 75.0
        else:
            vs = _clamp(volume_ratio * 45.0)
        component_scores["volume_confirmation_score"] = round(vs, 2)
        weighted_terms.append((vs, 0.20))

    if clv is not None and body_pct is not None:
        cq = _clamp(clv * 70.0 + body_pct * 30.0)
        component_scores["candle_quality_score"] = round(cq, 2)
        weighted_terms.append((cq, 0.15))

    if deliv_info.get("status") == "AVAILABLE" and deliv_info.get("delivery_pct") is not None:
        dp = float(deliv_info["delivery_pct"])
        d_delta = deliv_info.get("vs_trailing_avg_pct_points")
        ds = _clamp(dp * 0.8 + (max(-15.0, min(25.0, float(d_delta))) * 1.2 if d_delta is not None else 20.0))
        component_scores["delivery_participation_score"] = round(ds, 2)
        weighted_terms.append((ds, 0.10))

    total_possible_components = 5
    present_components = sum(1 for v in component_scores.values() if v is not None)
    evidence_completeness = round((present_components / total_possible_components) * 100.0, 1)

    is_hard_rejected = bool(
        {"SUSPICIOUS_CA_DISCONTINUITY", "INVALID_OHLCV_RELATIONSHIP", "INCOMPATIBLE_TIMEFRAME", "INSUFFICIENT_HISTORY", "LOW_LIQUIDITY"} & set(risk_flags)
    )

    risk_penalty = 0.0
    if "WEAK_VOLUME_BREAKOUT" in risk_flags:
        risk_penalty += 15.0
    if "POOR_CANDLE_QUALITY" in risk_flags:
        risk_penalty += 12.0
    if "EXCESSIVE_EXTENSION" in risk_flags:
        risk_penalty += 15.0
    if "WEAK_RELATIVE_STRENGTH" in risk_flags:
        risk_penalty += 10.0
    if "FAILED_BREAKOUT_REVERSAL" in risk_flags:
        risk_penalty += 25.0

    if is_hard_rejected or not weighted_terms:
        overall_score: Optional[float] = None
        validation_tier = "REJECTED"
        category = "REJECTED"
    else:
        w_sum = sum(w for _, w in weighted_terms)
        raw_weighted = sum(val * w for val, w in weighted_terms) / w_sum
        overall_score = round(_clamp(raw_weighted - risk_penalty), 2)
        validation_tier = "VALIDATED" if evidence_completeness >= 80.0 else "PARTIAL_EVIDENCE"

        if breakout_status == "FAILED_BREAKOUT_REVERSAL":
            category = "FAILURE_RISK"
        elif breakout_status in {"CONFIRMED_20D_HIGH_BREAKOUT", "CONFIRMED_20D_CLOSING_BREAKOUT"}:
            category = "CONFIRMED_WITH_RISK_FLAGS" if (risk_penalty >= 15.0) else "CONFIRMED_BREAKOUT"
        elif breakout_status == "APPROACHING_BREAKOUT":
            category = "EARLY_STRENGTH"
        elif breakout_status == "DETERIORATING_MOMENTUM":
            category = "WEAK_DETERIORATING"
        else:
            category = "WATCH_NEUTRAL"

    return {
        "symbol": symbol,
        "isin": isin,
        "series": series_code,
        "exchange": exchange,
        "sector": sector_label,
        "observation_date": session_date,
        "observation_timestamp": str(curr_raw.get("timestamp") or f"{session_date}T15:30:00+05:30"),
        "timeframe": timeframe,
        "data_source": data_source,
        "observation_category": observation_category,
        "freshness_status": freshness_status,
        "adjustment_status": "UNADJUSTED_RAW_EXCHANGE_PRICE",
        "source_file": source_file,
        "last_price": round(curr_close, 2),
        "last_price_label": "EXCHANGE_EOD_CLOSE" if observation_category == OBS_EXCHANGE_OBSERVED else "BROKER_QUOTE",
        "prev_close": round(prev_close, 2) if prev_close is not None else None,
        "daily_change_pct": daily_change_pct,
        "volume": int(curr_vol),
        "turnover_cr": turnover_cr,
        "sma_20": sma_20,
        "sma_50": sma_50,
        "above_20_sma": (curr_close > sma_20) if sma_20 is not None else None,
        "above_50_sma": (curr_close > sma_50) if sma_50 is not None else None,
        "breakout_status": breakout_status,
        "prior_20d_closing_high": prior_20_closing_high,
        "prior_50d_closing_high": prior_50_closing_high,
        "new_50d_closing_high": new_50d_high if has_50_history else None,
        "distance_from_20d_high_pct": distance_from_20d_high_pct,
        "relative_strength": {
            "vs_nifty_1d_pct": rs_1d,
            "vs_nifty_5d_pct": rs_5d,
            "vs_nifty_20d_pct": rs_20d,
            "status": "AVAILABLE" if (rs_1d is not None or rs_5d is not None or rs_20d is not None) else OBS_UNAVAILABLE,
            "provenance": OBS_CALCULATED,
        },
        "volume_confirmation": {
            "volume_ratio_20d": volume_ratio,
            "avg_volume_20d": avg_vol_20,
            "status": "AVAILABLE" if volume_ratio is not None else OBS_UNAVAILABLE,
            "provenance": OBS_CALCULATED,
        },
        "candle_quality": {
            "close_location_value": clv,
            "body_pct": body_pct,
            "atr_14": atr_14,
            "atr_extension": atr_extension,
            "status": "AVAILABLE" if clv is not None else OBS_UNAVAILABLE,
            "provenance": OBS_CALCULATED,
        },
        "delivery_participation": deliv_info,
        "futures_oi": fo_info,
        "risk_flags": sorted(set(risk_flags)),
        "missing_data_flags": sorted(set(missing_flags)),
        "component_scores": component_scores,
        "risk_penalty": round(risk_penalty, 2),
        "evidence_completeness_pct": evidence_completeness,
        "overall_research_score": overall_score,
        "score_semantics": "DETERMINISTIC_RESEARCH_RANKING_NOT_WIN_PROBABILITY",
        "validation_tier": validation_tier,
        "category": category,
        "qualification_reasons": qual_reasons,
        "rejection_reasons": reject_reasons,
    }


def evaluate_market_scan(
    *,
    session_date: str,
    session_dates: Sequence[str],
    bars_by_isin_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    indices_by_name_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    delivery_records: Sequence[Mapping[str, Any]] = (),
    futures_oi_by_symbol: Optional[Mapping[str, Mapping[str, Any]]] = None,
    futures_oi_records: Sequence[Mapping[str, Any]] = (),
    sector_by_symbol: Optional[Mapping[str, str]] = None,
    data_source: str = "PUBLIC_NSE_EOD",
    observation_category: str = OBS_EXCHANGE_OBSERVED,
    timeframe: str = "1D_EOD",
    freshness_status: str = "HISTORICAL_EOD",
    missing_calendar_sessions: Sequence[str] = (),
    min_turnover_cr: float = DEFAULT_MIN_TURNOVER_CR,
    limit: int = 50,
    offset: int = 0,
    search: Optional[str] = None,
    include_rejected: bool = False,
) -> Dict[str, Any]:
    """Run provider-independent deterministic NSE Market-Wide Opportunity Scan."""
    if observation_category == OBS_SIMULATED:
        return {
            "status": OBS_UNAVAILABLE,
            "reason": "SIMULATED_DATA_ISOLATED_FROM_REAL_OPPORTUNITY_SCAN",
            "data_source": data_source,
            "observation_category": OBS_SIMULATED,
            "is_simulated": True,
            "candidates": [],
            "early_strength_candidates": [],
            "weak_or_deteriorating_candidates": [],
            "failure_risk_candidates": [],
            "rejected_candidates": [],
            "disclosures": list(SCANNER_DISCLOSURES),
        }

    ordered_dates = sorted({d for d in session_dates if isinstance(d, str) and d <= session_date})
    if not session_date or session_date not in ordered_dates or not bars_by_isin_date:
        return {
            "status": OBS_UNAVAILABLE,
            "reason": f"INSUFFICIENT_OR_MISSING_SESSION_DATA:{session_date}",
            "data_source": data_source,
            "observation_category": OBS_UNAVAILABLE,
            "timeframe": timeframe,
            "freshness_status": OBS_UNAVAILABLE,
            "session_date": session_date or None,
            "latest_available_session": ordered_dates[-1] if ordered_dates else None,
            "market_overview": {"status": OBS_UNAVAILABLE, "regime": OBS_UNAVAILABLE},
            "breadth": {"status": OBS_UNAVAILABLE},
            "sector_strength": {"status": OBS_UNAVAILABLE, "sectors": []},
            "candidates": [],
            "early_strength_candidates": [],
            "weak_or_deteriorating_candidates": [],
            "failure_risk_candidates": [],
            "rejected_candidates": [],
            "summary_counts": {
                "total_instruments": len(bars_by_isin_date),
                "eligible_evaluated": 0,
                "confirmed_breakouts": 0,
                "approaching_breakouts": 0,
                "failure_risk_reversals": 0,
                "weak_or_deteriorating": 0,
                "rejected_or_insufficient": len(bars_by_isin_date),
            },
            "disclosures": list(SCANNER_DISCLOSURES),
        }

    bench_name, bench_by_date = _find_benchmark_bars(indices_by_name_date)
    bench_curr = bench_by_date.get(session_date) if bench_by_date else None
    bench_close = _safe_float(bench_curr.get("close")) if bench_curr else None
    bench_prior_dates = [d for d in ordered_dates if d < session_date and d in bench_by_date]

    b_1d = _pct_return(
        bench_close,
        _safe_float(bench_by_date[bench_prior_dates[-1]].get("close")) if len(bench_prior_dates) >= 1 else None,
    )
    if b_1d is None and bench_curr:
        b_1d = _safe_float(bench_curr.get("pct_change"))
    b_5d = _pct_return(
        bench_close,
        _safe_float(bench_by_date[bench_prior_dates[-5]].get("close")) if len(bench_prior_dates) >= 5 else None,
    )
    b_20d = _pct_return(
        bench_close,
        _safe_float(bench_by_date[bench_prior_dates[-20]].get("close")) if len(bench_prior_dates) >= 20 else None,
    )
    benchmark_returns = {"return_1d_pct": b_1d, "return_5d_pct": b_5d, "return_20d_pct": b_20d}

    regime_info = (
        classify_nifty_pivot_regime(ordered_dates, bench_by_date, session_date)
        if bench_by_date
        else {"regime": OBS_UNAVAILABLE, "reason": "BENCHMARK_INDEX_UNAVAILABLE", "provenance": OBS_UNAVAILABLE}
    )

    breadth = _compute_extended_breadth(session_date, ordered_dates, bars_by_isin_date)
    sector_strength = _compute_sector_index_strength(
        session_date, ordered_dates, indices_by_name_date, benchmark_returns, observation_category=observation_category
    )

    direction = (
        "UP" if (b_1d is not None and b_1d > 0)
        else ("DOWN" if (b_1d is not None and b_1d < 0) else ("FLAT" if b_1d == 0 else OBS_UNAVAILABLE))
    )

    market_overview = {
        "status": "AVAILABLE" if (bench_close is not None or breadth.get("status") == "OK") else OBS_UNAVAILABLE,
        "session_date": session_date,
        "timeframe": timeframe,
        "data_source": data_source,
        "freshness_status": freshness_status,
        "benchmark": {
            "index_name": bench_name or "Nifty 50",
            "status": "AVAILABLE" if bench_close is not None else OBS_UNAVAILABLE,
            "close": round(bench_close, 2) if bench_close is not None else None,
            "direction": direction,
            **benchmark_returns,
            "provenance": OBS_EXCHANGE_OBSERVED if (bench_close is not None and observation_category == OBS_EXCHANGE_OBSERVED) else (
                OBS_BROKER_QUOTE if bench_close is not None else OBS_UNAVAILABLE
            ),
        },
        "regime": regime_info,
        "coverage": {
            "earliest_session": ordered_dates[0],
            "latest_session": ordered_dates[-1],
            "session_count": len(ordered_dates),
            "missing_calendar_sessions": list(missing_calendar_sessions),
            "has_gaps": len(missing_calendar_sessions) > 0,
            "has_20d_history": len(ordered_dates) >= DEFAULT_BREAKOUT_LOOKBACK + 1,
            "has_50d_history": len(ordered_dates) >= DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1,
        },
    }

    # Pre-index delivery records in O(M) by ISIN and symbol for fast per-instrument lookup
    deliv_by_isin: Dict[str, List[Mapping[str, Any]]] = {}
    deliv_by_symbol: Dict[str, List[Mapping[str, Any]]] = {}
    for drec in delivery_records:
        d_isin = str(drec.get("isin") or "").strip().upper()
        d_sym = str(drec.get("symbol") or "").strip().upper()
        if d_isin:
            deliv_by_isin.setdefault(d_isin, []).append(drec)
        elif d_sym:
            deliv_by_symbol.setdefault(d_sym, []).append(drec)

    sym_to_isins: Dict[str, set[str]] = {}
    if deliv_by_symbol:
        for s_isin, s_bmap in bars_by_isin_date.items():
            for sb in s_bmap.values():
                s_sym = str(sb.get("symbol") or "").strip().upper()
                if s_sym:
                    sym_to_isins.setdefault(s_sym, set()).add(s_isin)

    resolved_futures_by_sym: Dict[str, Mapping[str, Any]] = dict(futures_oi_by_symbol or {})
    if not resolved_futures_by_sym and futures_oi_records and session_date:
        fo_eval = evaluate_futures_oi(futures_oi_records, session_date, exchange="NSE")
        for c_rec in fo_eval.get("contracts") or []:
            und = str(c_rec.get("underlying_symbol") or "").strip().upper()
            if not und or c_rec.get("oi_unit_status") != "KNOWN":
                continue
            prev_best = resolved_futures_by_sym.get(und)
            dte = c_rec.get("days_to_expiry")
            prev_dte = prev_best.get("days_to_expiry") if prev_best else None
            if prev_best is None or (dte is not None and (prev_dte is None or dte < prev_dte)):
                resolved_futures_by_sym[und] = c_rec

    evaluated: List[Dict[str, Any]] = []
    for isin in sorted(bars_by_isin_date.keys()):
        bmap = bars_by_isin_date[isin]
        inst_deliv: List[Mapping[str, Any]] = list(deliv_by_isin.get(isin, ()))
        if not inst_deliv and bmap and deliv_by_symbol:
            latest_bar = bmap.get(session_date) or bmap[max(bmap.keys())]
            inst_sym = str((latest_bar or {}).get("symbol") or "").strip().upper()
            if inst_sym and len(sym_to_isins.get(inst_sym, ())) == 1:
                inst_deliv = [{**dr, "isin": isin} for dr in deliv_by_symbol.get(inst_sym, ())]
        evaluated.append(
            _evaluate_instrument_candidate(
                isin,
                bmap,
                ordered_dates,
                session_date,
                bench_by_date,
                benchmark_returns,
                breadth,
                delivery_records=inst_deliv,
                futures_oi_by_symbol=resolved_futures_by_sym,
                sector_by_symbol=sector_by_symbol,
                data_source=data_source,
                observation_category=observation_category,
                timeframe=timeframe,
                freshness_status=freshness_status,
                min_turnover_cr=min_turnover_cr,
            )
        )

    q = (search or "").strip().upper()
    if q:
        filtered = [c for c in evaluated if q in c["symbol"] or q in c["isin"].upper()]
    else:
        filtered = evaluated

    opportunities = [
        c for c in filtered
        if c["category"] in {"CONFIRMED_BREAKOUT", "CONFIRMED_WITH_RISK_FLAGS", "EARLY_STRENGTH"}
        and c["overall_research_score"] is not None
    ]
    opportunities.sort(
        key=lambda c: (
            -(c["overall_research_score"] or 0.0),
            -(c["evidence_completeness_pct"] or 0.0),
            -(c["turnover_cr"] or 0.0),
            c["symbol"],
            c["isin"],
        )
    )

    early_strength = [c for c in opportunities if c["category"] == "EARLY_STRENGTH"]
    failure_risk = sorted(
        [c for c in filtered if c["category"] == "FAILURE_RISK"],
        key=lambda c: (-(c["turnover_cr"] or 0.0), c["symbol"], c["isin"]),
    )
    weak_deteriorating = sorted(
        [c for c in filtered if c["category"] == "WEAK_DETERIORATING"],
        key=lambda c: (c["relative_strength"].get("vs_nifty_20d_pct") or c["relative_strength"].get("vs_nifty_5d_pct") or 0.0, c["symbol"]),
    )
    rejected = sorted(
        [c for c in filtered if c["category"] == "REJECTED"],
        key=lambda c: (c["symbol"], c["isin"]),
    )

    eff_limit = max(1, min(int(limit), 250))
    eff_offset = max(0, int(offset))
    paged_candidates = opportunities[eff_offset:eff_offset + eff_limit]

    all_confirmed_count = sum(1 for c in evaluated if c["category"] in {"CONFIRMED_BREAKOUT", "CONFIRMED_WITH_RISK_FLAGS"})
    all_approaching_count = sum(1 for c in evaluated if c["category"] == "EARLY_STRENGTH")
    all_failure_count = sum(1 for c in evaluated if c["category"] == "FAILURE_RISK")
    all_weak_count = sum(1 for c in evaluated if c["category"] == "WEAK_DETERIORATING")
    all_rejected_count = sum(1 for c in evaluated if c["category"] == "REJECTED")
    eligible_count = len(evaluated) - all_rejected_count

    overall_status = "AVAILABLE" if opportunities or eligible_count > 0 else "INSUFFICIENT_HISTORY_OR_LIQUIDITY"

    return {
        "status": overall_status,
        "data_source": data_source,
        "observation_category": observation_category,
        "timeframe": timeframe,
        "freshness_status": freshness_status,
        "session_date": session_date,
        "requires_broker_auth": False,
        "order_execution_enabled": False,
        "score_semantics": "DETERMINISTIC_RESEARCH_RANKING_NOT_WIN_PROBABILITY",
        "market_overview": market_overview,
        "breadth": breadth,
        "sector_strength": sector_strength,
        "summary_counts": {
            "total_instruments": len(evaluated),
            "eligible_evaluated": eligible_count,
            "confirmed_breakouts": all_confirmed_count,
            "approaching_breakouts": all_approaching_count,
            "failure_risk_reversals": all_failure_count,
            "weak_or_deteriorating": all_weak_count,
            "rejected_or_insufficient": all_rejected_count,
            "matched_opportunities": len(opportunities),
            "returned_opportunities": len(paged_candidates),
        },
        "pagination": {
            "limit": eff_limit,
            "offset": eff_offset,
            "has_more": (eff_offset + len(paged_candidates)) < len(opportunities),
            "next_offset": (eff_offset + len(paged_candidates)) if (eff_offset + len(paged_candidates)) < len(opportunities) else None,
        },
        "candidates": paged_candidates,
        "early_strength_candidates": early_strength[:25],
        "weak_or_deteriorating_candidates": weak_deteriorating[:25],
        "failure_risk_candidates": failure_risk[:25],
        "rejected_candidates": rejected[:100] if include_rejected else [],
        "disclosures": list(SCANNER_DISCLOSURES),
    }


def _discover_nse_eod_files(
    data_root: Path,
    archive_subdir: Optional[str] = None,
) -> Dict[str, List[Path]]:
    """Locate verified normalized NSE EOD CSV files in TRADELENS_RESEARCH_DATA_ROOT without silent /tmp fallback."""
    if archive_subdir:
        sub_dir = data_root / "prospective" / "archive" / archive_subdir
        idx = sub_dir / "indices_daily.csv"
        cm = sub_dir / "cm_eq_isin_prospective.csv"
        deliv = sub_dir / "delivery_prospective.csv"
        return {
            "indices": [idx] if idx.exists() and idx.is_file() else [],
            "cm_eq": [cm] if cm.exists() and cm.is_file() else [],
            "delivery": [deliv] if deliv.exists() and deliv.is_file() else [],
        }

    # Prefer the freshest complete verified archive directory without mixing archive versions.
    for sub_name in ("normalized_candidate_34", "normalized_candidate_32", "normalized_candidate_30", "normalized"):
        sub_dir = data_root / "prospective" / "archive" / sub_name
        idx = sub_dir / "indices_daily.csv"
        cm = sub_dir / "cm_eq_isin_prospective.csv"
        deliv = sub_dir / "delivery_prospective.csv"
        if idx.exists() and idx.is_file() and cm.exists() and cm.is_file():
            return {
                "indices": [idx],
                "cm_eq": [cm],
                "delivery": [deliv] if deliv.exists() and deliv.is_file() else [],
            }

    index_candidates = [
        data_root / "archive_502" / "normalized" / "indices_daily.csv",
        data_root / "prospective" / "archive" / "normalized" / "indices_daily.csv",
        data_root / "normalized" / "indices_daily.csv",
    ]
    cm_candidates = [
        data_root / "archive_502" / "benchmark" / "cm_eq_isin_502.csv",
        data_root / "prospective" / "archive" / "benchmark" / "cm_eq_isin_502.csv",
        data_root / "prospective" / "archive" / "normalized" / "cm_eq_isin_prospective.csv",
        data_root / "normalized" / "cm_eq_isin_prospective.csv",
    ]
    deliv_candidates = [
        data_root / "prospective" / "archive" / "normalized" / "delivery_prospective.csv",
        data_root / "archive_502" / "normalized" / "delivery_daily.csv",
        data_root / "normalized" / "delivery_prospective.csv",
    ]
    return {
        "indices": [p for p in index_candidates if p.exists() and p.is_file()],
        "cm_eq": [p for p in cm_candidates if p.exists() and p.is_file()],
        "delivery": [p for p in deliv_candidates if p.exists() and p.is_file()],
    }


def _load_nse_eod_dataset(
    data_root: Path,
    archive_subdir: Optional[str] = None,
) -> Dict[str, Any]:
    """Load and deduplicate local NSE EOD index, equity, and delivery CSVs conservatively."""
    discovered = _discover_nse_eod_files(data_root, archive_subdir=archive_subdir)
    indices_by_name_date: Dict[str, Dict[str, Dict[str, Any]]] = {}
    bars_by_isin_date: Dict[str, Dict[str, Dict[str, Any]]] = {}
    delivery_records: List[Dict[str, Any]] = []
    conflicts: List[str] = []

    for idx_path in discovered["indices"]:
        with idx_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            for row in csv.DictReader(f):
                dt = normalize_session_date(row.get("date"))
                name = str(row.get("index_name") or "").strip()
                if not dt or not name:
                    continue
                bucket = indices_by_name_date.setdefault(name, {})
                existing = bucket.get(dt)
                parsed = {
                    "date": dt,
                    "index_name": name,
                    "open": _safe_float(row.get("open")),
                    "high": _safe_float(row.get("high")),
                    "low": _safe_float(row.get("low")),
                    "close": _safe_float(row.get("close")),
                    "pct_change": _safe_float(row.get("pct_change")),
                    "volume": _safe_int(row.get("volume")),
                    "source_file": str(idx_path.name),
                }
                if existing and existing.get("close") != parsed.get("close"):
                    conflicts.append(f"CONFLICTING_INDEX_ROW:{name}:{dt}")
                    continue
                bucket[dt] = parsed

    for cm_path in discovered["cm_eq"]:
        with cm_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            for row in csv.DictReader(f):
                dt = normalize_session_date(row.get("date"))
                isin = str(row.get("isin") or "").strip().upper()
                sym = str(row.get("symbol") or "").strip().upper()
                ser = str(row.get("series") or "EQ").strip().upper()
                if not dt or not sym or not isin:
                    continue
                if ser != "EQ":
                    continue
                o = _safe_float(row.get("open"))
                h = _safe_float(row.get("high"))
                l = _safe_float(row.get("low"))
                c = _safe_float(row.get("close"))
                pc = _safe_float(row.get("prev_close"))
                vol = _safe_float(row.get("volume"))
                turn = _safe_float(row.get("turnover"))
                if None in (o, h, l, c):
                    continue
                parsed_bar = {
                    "date": dt,
                    "isin": isin,
                    "symbol": sym,
                    "series": ser,
                    "exchange": "NSE",
                    "timeframe": "1D_EOD",
                    "open": float(o),
                    "high": float(h),
                    "low": float(l),
                    "close": float(c),
                    "prev_close": pc,
                    "volume": float(vol) if vol is not None else 0.0,
                    "turnover": float(turn) if turn is not None else 0.0,
                    "source_file": str(row.get("source_file") or cm_path.name),
                }
                bmap = bars_by_isin_date.setdefault(isin, {})
                existing = bmap.get(dt)
                if existing and (existing["close"] != parsed_bar["close"] or existing["symbol"] != parsed_bar["symbol"]):
                    conflicts.append(f"CONFLICTING_CM_ROW:{isin}:{dt}")
                    bmap.pop(dt, None)
                    continue
                bmap[dt] = parsed_bar

    # Build unambiguous (symbol -> single ISIN) map from CM equity bars for delivery rows lacking an ISIN column
    sym_to_isins: Dict[str, set[str]] = {}
    for isin_k, bmap in bars_by_isin_date.items():
        for b in bmap.values():
            s_name = str(b.get("symbol") or "").strip().upper()
            if s_name:
                sym_to_isins.setdefault(s_name, set()).add(isin_k)

    for deliv_path in discovered["delivery"]:
        with deliv_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            for row in csv.DictReader(f):
                val_st = str(row.get("validation_status") or "").strip().upper()
                if val_st and val_st != "VALID":
                    continue
                dt = normalize_session_date(row.get("session_date") or row.get("date"))
                isin = str(row.get("isin") or "").strip().upper()
                sym = str(row.get("symbol") or "").strip().upper()
                ser = str(row.get("series") or "EQ").strip().upper()
                if not dt or ser != "EQ" or not (isin or sym):
                    continue
                if not isin and sym:
                    cands = sym_to_isins.get(sym, set())
                    if len(cands) == 1:
                        isin = next(iter(cands))
                    elif len(cands) > 1:
                        conflicts.append(f"AMBIGUOUS_DELIVERY_SYMBOL_TO_ISIN:{sym}:{dt}")
                        continue
                    else:
                        continue
                delivery_records.append({
                    "date": dt,
                    "session_date": dt,
                    "isin": isin,
                    "symbol": sym,
                    "series": ser,
                    "traded_qty": row.get("traded_qty") or row.get("ttl_trd_qnty"),
                    "deliverable_qty": row.get("deliverable_qty"),
                    "source_delivery_pct": row.get("source_delivery_pct") or row.get("delivery_pct"),
                    "source_file": str(row.get("source_file") or deliv_path.name),
                    "source_format": "NORMALIZED_DELIVERY_PROSPECTIVE_CSV",
                })

    all_cm_dates = sorted({dt for bmap in bars_by_isin_date.values() for dt in bmap.keys()})
    all_idx_dates = sorted({dt for smap in indices_by_name_date.values() for dt in smap.keys()})
    common_dates = sorted(set(all_cm_dates) & set(all_idx_dates)) if all_idx_dates else all_cm_dates

    return {
        "discovered_files": {k: [str(p.name) for p in v] for k, v in discovered.items()},
        "indices_by_name_date": indices_by_name_date,
        "bars_by_isin_date": bars_by_isin_date,
        "delivery_records": delivery_records,
        "cm_dates": all_cm_dates,
        "index_dates": all_idx_dates,
        "session_dates": common_dates,
        "conflicts": conflicts,
    }


def _missing_nse_trading_days(observed_dates: Sequence[str], clock: Optional[IndianMarketSessionClock] = None) -> List[str]:
    if len(observed_dates) < 2:
        return []
    clk = clock or IndianMarketSessionClock()
    obs = set(observed_dates)
    cur = date.fromisoformat(observed_dates[0])
    end = date.fromisoformat(observed_dates[-1])
    missing: List[str] = []
    while cur <= end:
        if cur.weekday() < 5 and clk.is_trading_day(cur):
            iso = cur.isoformat()
            if iso not in obs:
                missing.append(iso)
        cur += timedelta(days=1)
    return missing


def inspect_local_scanner_data_status(
    *,
    data_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    repo_root: Optional[Path] = None,
    health_snapshot: Optional[Mapping[str, Any]] = None,
    now_ist: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Report actual verified local NSE EOD & live feed readiness without fabricating datasets."""
    root = Path(data_root) if data_root is not None else resolve_research_data_root(environ)
    loaded = _load_nse_eod_dataset(root)
    sessions = loaded["session_dates"]
    latest_date = sessions[-1] if sessions else None
    earliest_date = sessions[0] if sessions else None

    clk = IndianMarketSessionClock()
    missing_days = _missing_nse_trading_days(sessions, clk)

    now_ref = now_ist or datetime.now(IST_ZONE)
    latest_age_days: Optional[int] = None
    eod_freshness = OBS_UNAVAILABLE
    if latest_date:
        latest_d = date.fromisoformat(latest_date)
        cur_d = now_ref.date()
        age_trading = 0
        probe = latest_d + timedelta(days=1)
        while probe <= cur_d:
            if probe.weekday() < 5 and clk.is_trading_day(probe):
                age_trading += 1
            probe += timedelta(days=1)
        latest_age_days = age_trading
        eod_freshness = "HISTORICAL_EOD"

    # Also check NIFTY spot intraday partition inside repo (index-only diagnostic)
    r_root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[3]
    nifty_1m_csv = r_root / "data" / "historical" / "spot" / "NIFTY" / "year=2026" / "month=11" / "candles_NIFTY_2026_11.csv"
    nifty_1m_available = nifty_1m_csv.exists() and nifty_1m_csv.stat().st_size > 0

    missing_requirements: List[str] = []
    if not loaded["discovered_files"]["cm_eq"]:
        missing_requirements.append(
            "Missing normalized NSE CM equity BhavCopy CSV (`cm_eq_isin_502.csv` or `cm_eq_isin_prospective.csv`) under TRADELENS_RESEARCH_DATA_ROOT."
        )
    if not loaded["discovered_files"]["indices"]:
        missing_requirements.append(
            "Missing normalized NSE Index daily CSV (`indices_daily.csv`) under TRADELENS_RESEARCH_DATA_ROOT."
        )
    if not loaded["discovered_files"]["delivery"]:
        missing_requirements.append(
            "Missing normalized NSE delivery CSV (`delivery_prospective.csv`); delivery participation will show UNAVAILABLE."
        )
    if sessions and len(sessions) < DEFAULT_BREAKOUT_LOOKBACK + 1:
        missing_requirements.append(
            f"Only {len(sessions)} NSE EOD sessions present; 20D breakout/volume/ATR require at least {DEFAULT_BREAKOUT_LOOKBACK + 1} sessions."
        )

    live_status = OBS_UNAVAILABLE
    if isinstance(health_snapshot, Mapping):
        live_status = str(health_snapshot.get("data_status") or OBS_UNAVAILABLE)

    return {
        "eod_status": "AVAILABLE" if sessions else OBS_UNAVAILABLE,
        "live_status": live_status,
        "data_root_exists": root.exists(),
        "data_root_label": "TRADELENS_RESEARCH_DATA_ROOT",
        "discovered_datasets": loaded["discovered_files"],
        "earliest_session": earliest_date,
        "latest_session": latest_date,
        "session_count": len(sessions),
        "available_dates": sessions,
        "trading_days_behind_calendar": latest_age_days,
        "eod_freshness": eod_freshness,
        "missing_calendar_sessions": missing_days,
        "equities_count": len(loaded["bars_by_isin_date"]),
        "indices_count": len(loaded["indices_by_name_date"]),
        "delivery_records_count": len(loaded["delivery_records"]),
        "has_20d_history": len(sessions) >= DEFAULT_BREAKOUT_LOOKBACK + 1,
        "has_50d_history": len(sessions) >= DEFAULT_EXTENDED_BREAKOUT_LOOKBACK + 1,
        "conflicts_detected": loaded["conflicts"],
        "missing_requirements": missing_requirements,
        "nifty_intraday_1m_diagnostic": {
            "available": nifty_1m_available,
            "scope": "NIFTY_SPOT_INDEX_ONLY_NO_EQUITIES",
            "can_power_market_wide_equity_scan": False,
        },
        "fo_oi_unit_status": "UNAVAILABLE_UNVERIFIED_UNITS",
    }


def scan_public_nse_eod(
    *,
    data_root: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    archive_subdir: Optional[str] = None,
    session_date: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    search: Optional[str] = None,
    include_rejected: bool = False,
    min_turnover_cr: float = DEFAULT_MIN_TURNOVER_CR,
    sector_by_symbol: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Run market-wide opportunity scan directly against verified local NSE Public EOD storage."""
    root = Path(data_root) if data_root is not None else resolve_research_data_root(environ)
    loaded = _load_nse_eod_dataset(root, archive_subdir=archive_subdir)
    sessions = loaded["session_dates"]

    if not sessions or not loaded["bars_by_isin_date"]:
        status_info = inspect_local_scanner_data_status(data_root=root, environ=environ)
        return {
            "status": OBS_UNAVAILABLE,
            "reason": "NO_VERIFIED_NSE_EOD_DATASET_ON_DISK",
            "data_source": "PUBLIC_NSE_EOD",
            "observation_category": OBS_UNAVAILABLE,
            "timeframe": "1D_EOD",
            "freshness_status": OBS_UNAVAILABLE,
            "requires_broker_auth": False,
            "order_execution_enabled": False,
            "session_date": None,
            "missing_requirements": status_info["missing_requirements"],
            "dataset_status": status_info,
            "market_overview": {"status": OBS_UNAVAILABLE, "regime": OBS_UNAVAILABLE},
            "breadth": {"status": OBS_UNAVAILABLE},
            "sector_strength": {"status": OBS_UNAVAILABLE, "sectors": []},
            "summary_counts": {
                "total_instruments": 0,
                "eligible_evaluated": 0,
                "confirmed_breakouts": 0,
                "approaching_breakouts": 0,
                "failure_risk_reversals": 0,
                "weak_or_deteriorating": 0,
                "rejected_or_insufficient": 0,
                "matched_opportunities": 0,
                "returned_opportunities": 0,
            },
            "candidates": [],
            "early_strength_candidates": [],
            "weak_or_deteriorating_candidates": [],
            "failure_risk_candidates": [],
            "rejected_candidates": [],
            "disclosures": list(SCANNER_DISCLOSURES),
        }

    target_date = (session_date or "").strip() or sessions[-1]
    if target_date not in sessions:
        return {
            "status": OBS_UNAVAILABLE,
            "reason": f"SESSION_DATE_UNAVAILABLE:{target_date}",
            "data_source": "PUBLIC_NSE_EOD",
            "observation_category": OBS_UNAVAILABLE,
            "timeframe": "1D_EOD",
            "freshness_status": OBS_UNAVAILABLE,
            "session_date": target_date,
            "available_dates": sessions,
            "candidates": [],
            "disclosures": list(SCANNER_DISCLOSURES),
        }

    missing_days = _missing_nse_trading_days(sessions)
    scan = evaluate_market_scan(
        session_date=target_date,
        session_dates=sessions,
        bars_by_isin_date=loaded["bars_by_isin_date"],
        indices_by_name_date=loaded["indices_by_name_date"],
        delivery_records=loaded["delivery_records"],
        sector_by_symbol=sector_by_symbol,
        data_source="PUBLIC_NSE_EOD",
        observation_category=OBS_EXCHANGE_OBSERVED,
        timeframe="1D_EOD",
        freshness_status="HISTORICAL_EOD",
        missing_calendar_sessions=missing_days,
        min_turnover_cr=min_turnover_cr,
        limit=limit,
        offset=offset,
        search=search,
        include_rejected=include_rejected,
    )
    scan["available_dates"] = sessions
    scan["discovered_datasets"] = loaded["discovered_files"]
    if loaded["conflicts"]:
        scan["data_conflicts_excluded"] = loaded["conflicts"]
    return scan


def scan_angel_one_live_opportunities(
    *,
    stocks: Sequence[Mapping[str, Any]],
    indices: Sequence[Mapping[str, Any]],
    health_snapshot: Mapping[str, Any],
    source_provider: Any = None,
    limit: int = 50,
    offset: int = 0,
    search: Optional[str] = None,
    include_rejected: bool = False,
    min_turnover_cr: float = DEFAULT_MIN_TURNOVER_CR,
) -> Dict[str, Any]:
    """Run opportunity scan over genuinely LIVE Angel One quotes + sealed historical bars only."""
    data_status = str(health_snapshot.get("data_status") or OBS_UNAVAILABLE)
    failure_reasons = list(health_snapshot.get("failure_reasons") or [])
    if data_status != DataStatus.LIVE:
        return {
            "status": OBS_UNAVAILABLE,
            "reason": failure_reasons[0] if failure_reasons else f"LIVE_BROKER_FEED_UNAVAILABLE:{data_status}",
            "data_source": "ANGEL_ONE_SMARTAPI",
            "observation_category": OBS_UNAVAILABLE,
            "timeframe": "LIVE_INTRADAY_1D_PROVISIONAL",
            "freshness_status": data_status,
            "requires_broker_auth": True,
            "order_execution_enabled": False,
            "candidates": [],
            "early_strength_candidates": [],
            "weak_or_deteriorating_candidates": [],
            "failure_risk_candidates": [],
            "rejected_candidates": [],
            "disclosures": list(SCANNER_DISCLOSURES),
        }

    bars_by_isin_date: Dict[str, Dict[str, Dict[str, Any]]] = {}
    all_dates_set: set[str] = set()
    latest_dates_per_stock: set[str] = set()

    for rec in stocks:
        if not isinstance(rec, Mapping):
            continue
        if str(rec.get("data_status") or "").upper() == DataStatus.SIMULATED:
            return {
                "status": OBS_UNAVAILABLE,
                "reason": "SIMULATED_RECORDS_REJECTED_FROM_LIVE_SCAN",
                "data_source": "ANGEL_ONE_SMARTAPI",
                "observation_category": OBS_UNAVAILABLE,
                "candidates": [],
                "disclosures": list(SCANNER_DISCLOSURES),
            }
        sym = str(rec.get("symbol") or "").strip().upper()
        if not sym:
            continue
        seal = rec.get("_provenance_seal")
        if source_provider is not None and seal is not None:
            if verify_provenance_seal(seal, expected_provider=source_provider, expected_symbol=sym, expected_record=rec) != "BROKER_QUOTE":
                continue
        elif source_provider is not None and type(source_provider).__name__ != "AngelOneSmartAPIProvider":
            continue

        candles = rec.get("candles") or []
        if not isinstance(candles, Sequence) or not candles:
            continue
        isin_key = str(rec.get("isin") or sym).strip().upper()
        bmap: Dict[str, Dict[str, Any]] = {}
        for c in candles:
            ts_raw = str(c.get("timestamp") or c.get("date") or "").strip()
            dt = normalize_session_date(ts_raw[:10])
            if not dt:
                continue
            o, h, l, cl = _safe_float(c.get("open")), _safe_float(c.get("high")), _safe_float(c.get("low")), _safe_float(c.get("close"))
            vol = _safe_float(c.get("volume"))
            if None in (o, h, l, cl):
                continue
            bmap[dt] = {
                "date": dt,
                "timestamp": ts_raw,
                "isin": isin_key,
                "symbol": sym,
                "series": "EQ",
                "exchange": "NSE",
                "timeframe": "LIVE_INTRADAY_1D_PROVISIONAL",
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(cl),
                "volume": float(vol) if vol is not None else 0.0,
                "source_file": "ANGEL_ONE_SMARTAPI",
            }
            all_dates_set.add(dt)
        if bmap:
            bars_by_isin_date[isin_key] = bmap
            latest_dates_per_stock.add(max(bmap.keys()))

    if not bars_by_isin_date or not all_dates_set:
        return {
            "status": OBS_UNAVAILABLE,
            "reason": "NO_LIVE_EQUITY_CANDLES_AVAILABLE",
            "data_source": "ANGEL_ONE_SMARTAPI",
            "observation_category": OBS_UNAVAILABLE,
            "timeframe": "LIVE_INTRADAY_1D_PROVISIONAL",
            "freshness_status": data_status,
            "candidates": [],
            "disclosures": list(SCANNER_DISCLOSURES),
        }

    ordered_dates = sorted(all_dates_set)
    target_date = max(latest_dates_per_stock) if len(latest_dates_per_stock) == 1 else ordered_dates[-1]

    indices_by_name_date: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for idx in indices:
        if not isinstance(idx, Mapping):
            continue
        iname = str(idx.get("symbol") or idx.get("index_name") or "").strip()
        val = _safe_float(idx.get("value") if idx.get("value") is not None else idx.get("close"))
        if not iname or val is None or val <= 0:
            continue
        canonical_idx = "Nifty 50" if iname.upper() in {"NIFTY 50", "NIFTY50"} else iname
        indices_by_name_date.setdefault(canonical_idx, {})[target_date] = {
            "date": target_date,
            "index_name": canonical_idx,
            "open": val,
            "high": val,
            "low": val,
            "close": val,
            "pct_change": _safe_float(idx.get("change_pct")),
        }

    return evaluate_market_scan(
        session_date=target_date,
        session_dates=ordered_dates,
        bars_by_isin_date=bars_by_isin_date,
        indices_by_name_date=indices_by_name_date,
        delivery_records=(),  # Intraday broker feed has no EOD NSE settlement delivery
        data_source="ANGEL_ONE_SMARTAPI",
        observation_category=OBS_BROKER_QUOTE,
        timeframe="LIVE_INTRADAY_1D_PROVISIONAL",
        freshness_status=DataStatus.LIVE,
        min_turnover_cr=min_turnover_cr,
        limit=limit,
        offset=offset,
        search=search,
        include_rejected=include_rejected,
    )


def compute_trade_performance_metrics(chunk: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Compute profit factor, compounded equity drawdown, and trade statistics without fabrication."""
    if not chunk:
        return {
            "count": 0,
            "win_count": 0,
            "loss_count": 0,
            "flat_count": 0,
            "win_rate_pct": None,
            "avg_gross_return_pct": None,
            "avg_net_return_pct": None,
            "median_net_return_pct": None,
            "avg_winning_trade_pct": None,
            "avg_losing_trade_pct": None,
            "largest_winning_trade_pct": None,
            "largest_losing_trade_pct": None,
            "max_consecutive_wins": 0,
            "max_consecutive_losses": 0,
            "gross_profit_pct": 0.0,
            "gross_loss_pct": 0.0,
            "profit_factor": None,
            "profit_factor_status": "UNAVAILABLE_NO_TRADES",
            "max_drawdown_pct": None,
            "ending_equity_multiple": None,
            "equity_curve_convention": "COMPOUNDED_SEQUENTIAL_TRADE_RETURNS",
        }

    net_rets = [float(r["net_return_pct"]) for r in chunk]
    gross_rets = [float(r["gross_return_pct"]) for r in chunk]
    wins = [x for x in net_rets if x > 0]
    losses = [x for x in net_rets if x < 0]
    flats = [x for x in net_rets if x == 0]

    # Sequential compounded equity curve & max drawdown
    equity = 1.0
    peak = 1.0
    max_dd_pct = 0.0
    cur_w = 0
    cur_l = 0
    max_w = 0
    max_l = 0
    for r in net_rets:
        equity *= max(0.0, 1.0 + (r / 100.0))
        if equity > peak:
            peak = equity
        if peak > 0:
            dd = ((peak - equity) / peak) * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd
        if r > 0:
            cur_w += 1
            cur_l = 0
            if cur_w > max_w:
                max_w = cur_w
        elif r < 0:
            cur_l += 1
            cur_w = 0
            if cur_l > max_l:
                max_l = cur_l
        else:
            cur_w = 0
            cur_l = 0

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    if gross_loss > 0:
        pf: Optional[float] = round(gross_profit / gross_loss, 4)
        pf_status = "CALCULATED"
    elif gross_profit > 0:
        pf = None
        pf_status = "INFINITE_NO_LOSSES"
    else:
        pf = None
        pf_status = "UNAVAILABLE_NO_PROFIT_OR_LOSS"

    sorted_net = sorted(net_rets)
    n_c = len(sorted_net)
    mid_idx = n_c // 2
    median_net = sorted_net[mid_idx] if n_c % 2 == 1 else (sorted_net[mid_idx - 1] + sorted_net[mid_idx]) / 2.0

    return {
        "count": n_c,
        "win_count": len(wins),
        "loss_count": len(losses),
        "flat_count": len(flats),
        "win_rate_pct": round((len(wins) / n_c) * 100.0, 2),
        "avg_gross_return_pct": round(sum(gross_rets) / n_c, 4),
        "avg_net_return_pct": round(sum(net_rets) / n_c, 4),
        "median_net_return_pct": round(median_net, 4),
        "avg_winning_trade_pct": round(sum(wins) / len(wins), 4) if wins else None,
        "avg_losing_trade_pct": round(sum(losses) / len(losses), 4) if losses else None,
        "largest_winning_trade_pct": round(max(wins), 4) if wins else None,
        "largest_losing_trade_pct": round(min(losses), 4) if losses else None,
        "max_consecutive_wins": max_w,
        "max_consecutive_losses": max_l,
        "gross_profit_pct": round(gross_profit, 4),
        "gross_loss_pct": round(gross_loss, 4),
        "profit_factor": pf,
        "profit_factor_status": pf_status,
        "max_drawdown_pct": round(max_dd_pct, 4),
        "ending_equity_multiple": round(equity, 4),
        "equity_curve_convention": "COMPOUNDED_SEQUENTIAL_TRADE_RETURNS",
    }


def run_scanner_walkforward_evaluation(
    *,
    session_dates: Sequence[str],
    bars_by_isin_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    indices_by_name_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
    delivery_records: Sequence[Mapping[str, Any]] = (),
    holding_sessions: int = 5,
    round_trip_cost_bps: float = 20.0,
    min_turnover_cr: float = DEFAULT_MIN_TURNOVER_CR,
) -> Dict[str, Any]:
    """Chronological walk-forward descriptive study without lookahead or synthetic data.

    Signal evaluated strictly at close of session ``t`` (requires >=21 causal sessions);
    simulated execution enters at open of ``t+1`` and exits at close of ``t+holding_sessions``
    (aborted/marked UNRESOLVED if >35% CA jump or missing bars occur during holding window).
    """
    ordered = sorted(set(session_dates))
    min_needed = DEFAULT_BREAKOUT_LOOKBACK + holding_sessions + 5
    if len(ordered) < min_needed:
        return {
            "status": OBS_UNAVAILABLE,
            "validation_state": "INSUFFICIENT_HISTORY",
            "reason": f"INSUFFICIENT_SESSIONS_FOR_WALKFORWARD:need>={min_needed},have={len(ordered)}",
            "total_signals": 0,
            "resolved_trades": 0,
            "sessions_available": len(ordered),
            "disclosures": list(SCANNER_DISCLOSURES),
        }

    bench_name, bench_by_date = _find_benchmark_bars(indices_by_name_date)
    from backend.app.core.equity_recommendations import classify_equity_candidate
    from backend.app.core.shadow_validation import (
        compute_decision_cohort_diagnostics,
        compute_same_symbol_overlap_diagnostics,
        evaluate_sideways_counterfactual_shadow,
        simulate_daily_equal_weight_portfolio,
    )

    trades: List[Dict[str, Any]] = []
    unresolved_records: List[Dict[str, Any]] = []
    sideways_shadow_pool: List[Dict[str, Any]] = []
    unresolved = 0

    for t_idx in range(DEFAULT_BREAKOUT_LOOKBACK, len(ordered) - holding_sessions):
        sig_date = ordered[t_idx]
        entry_date = ordered[t_idx + 1]
        exit_date = ordered[t_idx + holding_sessions]

        scan = evaluate_market_scan(
            session_date=sig_date,
            session_dates=ordered[:t_idx + 1],
            bars_by_isin_date=bars_by_isin_date,
            indices_by_name_date=indices_by_name_date,
            delivery_records=delivery_records,
            min_turnover_cr=min_turnover_cr,
            limit=25,
        )
        scan_regime = str(
            ((scan.get("market_overview") or {}).get("regime") or {}).get("regime")
            or OBS_UNAVAILABLE
        )
        scan_breadth = scan.get("breadth") or {}
        scan_breadth_regime = str(scan_breadth.get("breadth_regime") or OBS_UNAVAILABLE)
        scan_pct_above_20 = _safe_float(scan_breadth.get("pct_above_20_sma"))
        scan_ad_ratio = _safe_float(scan_breadth.get("advance_decline_ratio"))

        for cand in scan.get("candidates", []):
            if cand["category"] != "CONFIRMED_BREAKOUT":
                continue
            eq_cls = classify_equity_candidate(
                cand,
                market_regime=scan_regime,
                freshness_status="HISTORICAL_EOD",
            )
            sig_decision = str(eq_cls.get("decision") or OBS_UNAVAILABLE)
            sig_reason_code = eq_cls.get("decision_reason_code")
            ind_ev = eq_cls.get("indicator_evidence") or {}
            isin = cand["isin"]
            bmap = bars_by_isin_date.get(isin, {})
            entry_bar = bmap.get(entry_date)
            exit_bar = bmap.get(exit_date)
            if not entry_bar or not exit_bar or not is_valid_ohlcv_bar(entry_bar) or not is_valid_ohlcv_bar(exit_bar):
                unresolved += 1
                unres_rec = {
                    "signal_date": sig_date,
                    "symbol": cand["symbol"],
                    "isin": isin,
                    "decision": sig_decision,
                    "decision_reason_code": sig_reason_code,
                    "market_regime": scan_regime,
                    "breadth_regime": scan_breadth_regime,
                    "reason": "MISSING_OR_INVALID_ENTRY_EXIT_BAR",
                }
                unresolved_records.append(unres_rec)
                if scan_regime == "SIDEWAYS":
                    sideways_shadow_pool.append({
                        **unres_rec,
                        "breakout_status": eq_cls.get("breakout_status"),
                        "risk_flags": eq_cls.get("risk_flags") or [],
                        "rs_20d": ind_ev.get("rs_vs_nifty_20d_pct"),
                        "delivery_pct": ind_ev.get("delivery_pct"),
                        "resolved": False,
                    })
                continue
            # Check for CA discontinuity inside [entry_date..exit_date]
            window_bars = [bmap.get(ordered[k]) for k in range(t_idx, t_idx + holding_sessions + 1)]
            ca_broken = False
            ca_reason = "CA_DISCONTINUITY_GE_35PCT"
            for k in range(1, len(window_bars)):
                b0, b1 = window_bars[k - 1], window_bars[k]
                if not b0 or not b1:
                    ca_broken = True
                    ca_reason = "MISSING_INTERMEDIATE_BAR"
                    break
                c0, c1 = float(b0["close"]), float(b1["close"])
                if c0 > 0 and abs(c1 / c0 - 1.0) * 100.0 >= DEFAULT_DISCONTINUITY_PCT:
                    ca_broken = True
                    ca_reason = "CA_DISCONTINUITY_GE_35PCT"
                    break
            if ca_broken:
                unresolved += 1
                unres_rec = {
                    "signal_date": sig_date,
                    "symbol": cand["symbol"],
                    "isin": isin,
                    "decision": sig_decision,
                    "decision_reason_code": sig_reason_code,
                    "market_regime": scan_regime,
                    "breadth_regime": scan_breadth_regime,
                    "reason": ca_reason,
                }
                unresolved_records.append(unres_rec)
                if scan_regime == "SIDEWAYS":
                    sideways_shadow_pool.append({
                        **unres_rec,
                        "breakout_status": eq_cls.get("breakout_status"),
                        "risk_flags": eq_cls.get("risk_flags") or [],
                        "rs_20d": ind_ev.get("rs_vs_nifty_20d_pct"),
                        "delivery_pct": ind_ev.get("delivery_pct"),
                        "resolved": False,
                    })
                continue

            entry_px = float(entry_bar["open"])
            exit_px = float(exit_bar["close"])
            if entry_px <= 0:
                unresolved += 1
                unres_rec = {
                    "signal_date": sig_date,
                    "symbol": cand["symbol"],
                    "isin": isin,
                    "decision": sig_decision,
                    "decision_reason_code": sig_reason_code,
                    "market_regime": scan_regime,
                    "breadth_regime": scan_breadth_regime,
                    "reason": "NON_POSITIVE_ENTRY_OPEN",
                }
                unresolved_records.append(unres_rec)
                if scan_regime == "SIDEWAYS":
                    sideways_shadow_pool.append({
                        **unres_rec,
                        "breakout_status": eq_cls.get("breakout_status"),
                        "risk_flags": eq_cls.get("risk_flags") or [],
                        "rs_20d": ind_ev.get("rs_vs_nifty_20d_pct"),
                        "delivery_pct": ind_ev.get("delivery_pct"),
                        "resolved": False,
                    })
                continue
            gross_ret_pct = ((exit_px - entry_px) / entry_px) * 100.0
            net_ret_pct = gross_ret_pct - (round_trip_cost_bps / 100.0)
            trade_rec = {
                "signal_date": sig_date,
                "entry_date": entry_date,
                "exit_date": exit_date,
                "isin": isin,
                "symbol": cand["symbol"],
                "decision": sig_decision,
                "decision_reason_code": sig_reason_code,
                "research_score": cand["overall_research_score"],
                "gross_return_pct": round(gross_ret_pct, 4),
                "net_return_pct": round(net_ret_pct, 4),
                "market_regime": scan_regime,
                "breadth_regime": scan_breadth_regime,
                "pct_above_20_sma": scan_pct_above_20,
                "advance_decline_ratio": scan_ad_ratio,
            }
            trades.append(trade_rec)
            if scan_regime == "SIDEWAYS":
                sideways_shadow_pool.append({
                    **trade_rec,
                    "breakout_status": eq_cls.get("breakout_status"),
                    "risk_flags": eq_cls.get("risk_flags") or [],
                    "rs_20d": ind_ev.get("rs_vs_nifty_20d_pct"),
                    "delivery_pct": ind_ev.get("delivery_pct"),
                    "resolved": True,
                })

    n = len(trades)
    if n == 0:
        return {
            "status": "NO_QUALIFYING_TRADES",
            "holding_sessions": holding_sessions,
            "round_trip_cost_bps": round_trip_cost_bps,
            "total_signals": unresolved,
            "resolved_trades": 0,
            "unresolved_or_excluded": unresolved,
            "benchmark": bench_name or "Nifty 50",
            "decision_cohorts": compute_decision_cohort_diagnostics([], unresolved_records),
            "disclosures": list(SCANNER_DISCLOSURES),
        }

    # Strict calendar-date chronological split: every trade from a given signal_date
    # belongs to exactly one window, and first-half dates strictly precede second-half dates.
    unique_signal_dates = sorted({str(tr["signal_date"]) for tr in trades})
    if len(unique_signal_dates) >= 2:
        date_mid = len(unique_signal_dates) // 2
        first_half_dates = set(unique_signal_dates[:date_mid])
        second_half_dates = set(unique_signal_dates[date_mid:])
        in_sample = [tr for tr in trades if str(tr["signal_date"]) in first_half_dates]
        out_of_sample = [tr for tr in trades if str(tr["signal_date"]) in second_half_dates]
        in_sample_unres = [u for u in unresolved_records if str(u.get("signal_date") or "") in first_half_dates]
        out_of_sample_unres = [u for u in unresolved_records if str(u.get("signal_date") or "") in second_half_dates]
    else:
        first_half_dates = set(unique_signal_dates)
        second_half_dates = set()
        in_sample = list(trades)
        out_of_sample = []
        in_sample_unres = list(unresolved_records)
        out_of_sample_unres = []
    small_sample = len(ordered) < 60 or n < 30
    sample_warning = (
        f"Small sample ({len(ordered)} sessions, {n} resolved trades): descriptive only; "
        "insufficient for out-of-sample statistical confidence."
        if small_sample
        else None
    )

    by_market_regime: Dict[str, List[Dict[str, Any]]] = {}
    by_breadth_regime: Dict[str, List[Dict[str, Any]]] = {}
    for tr in trades:
        mr = str(tr.get("market_regime") or OBS_UNAVAILABLE)
        br = str(tr.get("breadth_regime") or OBS_UNAVAILABLE)
        by_market_regime.setdefault(mr, []).append(tr)
        by_breadth_regime.setdefault(br, []).append(tr)

    overall_desc = compute_trade_performance_metrics(trades)
    decision_cohorts = compute_decision_cohort_diagnostics(trades, unresolved_records)
    same_symbol_overlap = compute_same_symbol_overlap_diagnostics(trades)
    portfolio_simulation = simulate_daily_equal_weight_portfolio(
        trades,
        ordered,
        bars_by_isin_date,
        round_trip_cost_bps=round_trip_cost_bps,
        unresolved_records=unresolved_records,
        sequential_trade_max_drawdown_pct=overall_desc.get("max_drawdown_pct"),
    )
    sideways_counterfactual_shadow = evaluate_sideways_counterfactual_shadow(
        sideways_shadow_pool,
        ordered,
        bars_by_isin_date,
        round_trip_cost_bps=round_trip_cost_bps,
    )

    return {
        "status": "AVAILABLE",
        "validation_state": "SMALL_SAMPLE_DESCRIPTIVE" if small_sample else "DESCRIPTIVE_AVAILABLE",
        "study_design": "CHRONOLOGICAL_WALK_FORWARD_DESCRIPTIVE_ONLY",
        "methodology": "CAUSAL_WALK_FORWARD_DESCRIPTIVE_ONLY",
        "execution_assumption": f"Signal close[t] -> Entry open[t+1] -> Exit close[t+{holding_sessions}]",
        "round_trip_cost_bps": round_trip_cost_bps,
        "holding_sessions": holding_sessions,
        "archive_provenance": {
            "session_count": len(ordered),
            "earliest_session": ordered[0],
            "latest_session": ordered[-1],
            "benchmark": bench_name or "Nifty 50",
        },
        "metric_conventions": {
            "equity_curve": "COMPOUNDED_SEQUENTIAL_TRADE_RETURNS",
            "profit_factor_zero_loss": "None with profit_factor_status='INFINITE_NO_LOSSES'",
            "returns": f"GROSS_AND_NET_AFTER_{round_trip_cost_bps}_BPS_ROUND_TRIP_COST",
        },
        "sample_size_warning": sample_warning,
        "total_signals": n + unresolved,
        "resolved_trades": n,
        "unresolved_or_excluded": unresolved,
        "overall_descriptive": overall_desc,
        "chronological_first_half": compute_trade_performance_metrics(in_sample),
        "chronological_second_half_oos": compute_trade_performance_metrics(out_of_sample),
        "walkforward_split_metadata": {
            "split_method": "STRICT_UNIQUE_SIGNAL_DATE_BOUNDARY",
            "signal_date_overlap_count": len(first_half_dates & second_half_dates),
            "first_half": {
                "start_signal_date": min(first_half_dates) if first_half_dates else None,
                "end_signal_date": max(first_half_dates) if first_half_dates else None,
                "unique_signal_dates": len(first_half_dates),
                "resolved_trades": len(in_sample),
                "unresolved_trades": len(in_sample_unres),
            },
            "second_half_oos": {
                "start_signal_date": min(second_half_dates) if second_half_dates else None,
                "end_signal_date": max(second_half_dates) if second_half_dates else None,
                "unique_signal_dates": len(second_half_dates),
                "resolved_trades": len(out_of_sample),
                "unresolved_trades": len(out_of_sample_unres),
            },
        },
        "decision_cohorts": decision_cohorts,
        "same_symbol_overlap": same_symbol_overlap,
        "portfolio_simulation": portfolio_simulation,
        "sideways_counterfactual_shadow": sideways_counterfactual_shadow,
        "context_diagnostics": {
            "methodology": "ENTRY_TIME_CAUSAL_MARKET_SCAN_ONLY",
            "by_market_regime": {
                k: compute_trade_performance_metrics(v) for k, v in sorted(by_market_regime.items())
            },
            "by_breadth_regime": {
                k: compute_trade_performance_metrics(v) for k, v in sorted(by_breadth_regime.items())
            },
            "trade_context_records": [
                {
                    "signal_date": t["signal_date"],
                    "entry_date": t["entry_date"],
                    "symbol": t["symbol"],
                    "market_regime": t["market_regime"],
                    "breadth_regime": t["breadth_regime"],
                    "pct_above_20_sma": t["pct_above_20_sma"],
                    "advance_decline_ratio": t["advance_decline_ratio"],
                    "net_return_pct": t["net_return_pct"],
                }
                for t in trades
            ],
        },
        "limitations": [
            "Fixed-input universe without historical index-constituent survivorship verification.",
            "Descriptive historical simulation only; past chronological performance does not establish future returns.",
            f"Deducts {round_trip_cost_bps} bps round-trip cost assumption (slippage + brokerage + STT/taxes).",
            "Sequential compounded drawdown assumes unit-weight trades in chronological order without portfolio-level concurrency scaling.",
        ],
        "disclosures": list(SCANNER_DISCLOSURES),
    }
