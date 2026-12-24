"""Deterministic NSE Market Intelligence Engine v1 (Read-Only, Stdlib-Only).

Builds causal market breadth, breakout/volume/delivery opportunity intelligence,
transparent component-based ranking, and a structured research report from
verified Public NSE EOD datasets under ``TRADELENS_RESEARCH_DATA_ROOT``.
"""

from __future__ import annotations

import csv
import math
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.app.core.breakout_intelligence import (
    DEFAULT_ATR_PERIOD,
    DEFAULT_BREAKOUT_LOOKBACK,
    DEFAULT_DISCONTINUITY_PCT,
    DEFAULT_SMA_LONG,
    DEFAULT_SMA_SHORT,
    _causal_atr,
    compute_universe_breadth,
    evaluate_breakout_candidate,
)
from backend.app.core.delivery_intelligence import (
    evaluate_delivery_history,
    validate_and_compute_delivery_record,
)
from backend.app.core.public_nse_eod import (
    PROVENANCE_CALCULATED,
    PROVENANCE_EXCHANGE_OBSERVED,
    PublicNseEodService,
    _safe_float,
    _safe_int,
)
from backend.app.config.paths import resolve_research_data_root

SCORING_VERSION = "v2_continuous_causal"
ARCHIVE_SOURCES: Dict[str, str] = {
    "original_10": "normalized",
    "candidate_30": "normalized_candidate_30",
    "candidate_32": "normalized_candidate_32",
    "candidate_34": "normalized_candidate_34",
}
DEFAULT_ARCHIVE_SOURCE = "original_10"
RELATIVE_DELIVERY_TRAILING_WINDOW = 20
SHORT_TREND_LOOKBACK = 5
MIN_WINDOW_BREAKOUT_LOOKBACK = 5
MAX_SHORTLIST_LIMIT = 100
DEFAULT_MIN_TURNOVER_INR = 2_500_000.0
DEFAULT_MIN_VOLUME_SHARES = 10_000
EXTREME_DAILY_MOVE_PCT = 10.0
LARGE_OVERNIGHT_GAP_PCT = 5.0
ATR_EXTENSION_LIMIT = 2.5


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def classify_instrument(isin: Optional[str], series: str) -> Tuple[str, str]:
    """Classify instrument using verified ISIN prefix and exchange series."""
    clean_isin = (isin or "").strip().upper()
    clean_series = (series or "").strip().upper()
    if clean_isin.startswith("INF"):
        return "ETF_OR_MF_UNIT", "ISIN_PREFIX_INF"
    if clean_isin.startswith("INE") and clean_series == "EQ":
        return "OPERATING_EQUITY", "ISIN_PREFIX_INE_SERIES_EQ"
    if clean_isin.startswith("INE"):
        return "OTHER_EQUITY_SERIES", f"ISIN_PREFIX_INE_SERIES_{clean_series or 'UNKNOWN'}"
    return "UNKNOWN", "UNVERIFIED_ISIN"


def _trailing_sma(values: Sequence[float], period: int) -> Optional[float]:
    if period <= 0 or len(values) < period:
        return None
    return sum(values[-period:]) / float(period)


def build_opportunity_quality_and_invalidation(
    ev: Mapping[str, Any],
    breadth_summary: Mapping[str, Any],
    target_date: str,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build deterministic Opportunity Quality classifications and Invalidation Intelligence."""
    c = _safe_float(ev.get("close"))
    sma5 = _safe_float(ev.get("sma_5"))
    sma20 = _safe_float(ev.get("sma_20"))
    ret5 = _safe_float(ev.get("ret_5d_pct"))
    brk20 = str(ev.get("breakout_20d_status") or "UNAVAILABLE")
    prior_high = _safe_float(ev.get("prior_window_high"))
    win_brk = ev.get("window_high_breakout")
    vol_ratio = _safe_float(ev.get("volume_ratio"))
    atr14 = _safe_float(ev.get("atr_14"))
    atr_ext = _safe_float(ev.get("atr_extension"))
    deliv_state = str(ev.get("delivery_evidence_state") or "UNAVAILABLE")
    deliv_pct = _safe_float(ev.get("delivery_pct"))
    rel_deliv_pp = _safe_float(ev.get("relative_delivery_vs_avg_pct_points"))
    liq_status = str(ev.get("liquidity_status") or "UNAVAILABLE")
    turn_inr = _safe_float(ev.get("turnover_inr"))
    vol_shares = _safe_int(ev.get("volume"))
    risk_flags = list(ev.get("risk_flags") or [])
    unavail = list(ev.get("unavailable_evidence") or [])
    cov = ev.get("evidence_coverage") or {}
    avail_cnt = int(cov.get("available_count") or 0)
    total_cnt = int(cov.get("total_tracked_components") or 0)

    def _dim(status: str, values: Dict[str, Any], explanation: str, missing: Sequence[str] = ()) -> Dict[str, Any]:
        return {
            "classification": status,
            "values": values,
            "observation_date": target_date,
            "source": "PUBLIC_NSE_EOD",
            "timeframe": "1D_EOD",
            "explanation": explanation,
            "missing_evidence": list(missing),
        }

    # 1. Trend quality
    if c is not None and sma5 is not None and sma20 is not None:
        if c > sma5 and c > sma20 and (ret5 is None or ret5 > 0):
            trend_q = _dim("SUPPORTED", {"close": c, "sma_5": sma5, "sma_20": sma20, "ret_5d_pct": ret5},
                           f"Close (₹{c}) is above both SMA5 ({sma5}) and SMA20 ({sma20}) with positive 5d trend.")
        elif c > sma5 or c > sma20:
            trend_q = _dim("MIXED", {"close": c, "sma_5": sma5, "sma_20": sma20, "ret_5d_pct": ret5},
                           f"Close (₹{c}) is above only one moving average (SMA5 {sma5}, SMA20 {sma20}).")
        else:
            trend_q = _dim("WEAK", {"close": c, "sma_5": sma5, "sma_20": sma20, "ret_5d_pct": ret5},
                           f"Close (₹{c}) is below both SMA5 ({sma5}) and SMA20 ({sma20}).")
    elif c is not None and sma5 is not None:
        trend_q = _dim("INSUFFICIENT", {"close": c, "sma_5": sma5, "sma_20": None, "ret_5d_pct": ret5},
                       f"Short-term SMA5 ({sma5}) is available, but SMA20 requires >= 20 sessions.", ["SMA_20"])
    else:
        trend_q = _dim("UNAVAILABLE", {"close": c}, "Moving average trend data is unavailable.", ["SMA_5", "SMA_20"])

    # 2. Breakout quality
    if brk20 == "CONFIRMED_BREAKOUT":
        brk_q = _dim("SUPPORTED", {"breakout_20d_status": brk20, "prior_window_high": prior_high},
                     f"Confirmed 20-session closing breakout above prior window high ({prior_high}).")
    elif brk20 in ("UNAVAILABLE_INSUFFICIENT_HISTORY", "INSUFFICIENT_EVIDENCE"):
        brk_q = _dim("INSUFFICIENT", {"breakout_20d_status": brk20, "window_high_breakout": win_brk, "prior_window_high": prior_high},
                     "20-session breakout requires >= 21 sessions; only shorter-window proxy is available.", ["BREAKOUT_20D"])
    elif brk20 == "NO_BREAKOUT":
        brk_q = _dim("WEAK", {"breakout_20d_status": brk20, "prior_window_high": prior_high},
                     "Price has not broken above its prior 20-session closing high.")
    else:
        brk_q = _dim("MIXED", {"breakout_20d_status": brk20, "prior_window_high": prior_high},
                     f"Breakout state is {brk20}.")

    # 3. Volume confirmation
    if vol_ratio is None:
        vol_q = _dim("INSUFFICIENT", {"volume_ratio": None},
                     "Insufficient prior positive-volume sessions for a volume baseline.", ["VOLUME_RATIO"])
    elif vol_ratio >= 1.5:
        vol_q = _dim("SUPPORTED", {"volume_ratio": vol_ratio},
                     f"Volume expanded to {vol_ratio:.2f}x its historical baseline (score capped at 5.0x).")
    elif vol_ratio >= 1.0:
        vol_q = _dim("MIXED", {"volume_ratio": vol_ratio},
                     f"Volume ({vol_ratio:.2f}x) is modestly above baseline (< 1.5x).")
    else:
        vol_q = _dim("WEAK", {"volume_ratio": vol_ratio},
                     f"Volume ({vol_ratio:.2f}x) is below its trailing average baseline.")

    # 4. Delivery participation
    if deliv_state == "MEASURED":
        if rel_deliv_pp is not None and rel_deliv_pp >= 0:
            del_q = _dim("SUPPORTED", {"delivery_pct": deliv_pct, "relative_delivery_vs_avg_pct_points": rel_deliv_pp},
                         f"Measured delivery ({deliv_pct:.2f}%) is {rel_deliv_pp:+.2f} pp vs 20d average.")
        else:
            del_q = _dim("MIXED", {"delivery_pct": deliv_pct, "relative_delivery_vs_avg_pct_points": rel_deliv_pp},
                         f"Measured delivery ({deliv_pct:.2f}%) is below its 20d average ({rel_deliv_pp:+.2f} pp).")
    elif deliv_state in ("INSUFFICIENT_HISTORY", "IDENTITY_AMBIGUOUS"):
        del_q = _dim("INSUFFICIENT", {"delivery_evidence_state": deliv_state, "delivery_pct": deliv_pct},
                     f"Delivery state is {deliv_state}; 21 valid same-ISIN sessions required for relative confirmation.", ["RELATIVE_DELIVERY_20D"])
    elif deliv_state == "EXCLUDED_ETF_NON_EQUITY":
        del_q = _dim("UNAVAILABLE", {"delivery_evidence_state": deliv_state},
                     "ETF/MF units are excluded from equity delivery participation scoring.")
    else:
        del_q = _dim("UNAVAILABLE", {"delivery_evidence_state": deliv_state},
                     "Delivery observation is unavailable for this session.", ["DELIVERY_PCT_OBSERVED", "RELATIVE_DELIVERY_20D"])

    # 5. Liquidity adequacy
    if liq_status == "PASS":
        liq_q = _dim("SUPPORTED", {"turnover_inr": turn_inr, "volume": vol_shares},
                     "Turnover and share volume meet heuristic tradability thresholds (₹25L / 10,000 shares).")
    elif liq_status == "FAIL_LOW_LIQUIDITY":
        liq_q = _dim("WEAK", {"turnover_inr": turn_inr, "volume": vol_shares},
                     "Turnover or share volume is below heuristic tradability thresholds.")
    else:
        liq_q = _dim("UNAVAILABLE", {"turnover_inr": turn_inr, "volume": vol_shares},
                     "Turnover or volume evidence is missing.", ["LIQUIDITY"])

    # 6. Volatility & extension risk
    if atr14 is None:
        volat_q = _dim("INSUFFICIENT", {"atr_14": None, "atr_extension": None},
                       "ATR(14) requires >= 15 closed sessions; extension risk cannot be fully assessed.", ["ATR_14"])
    elif "EXTREME_DAILY_MOVE" in risk_flags or "LARGE_OVERNIGHT_GAP" in risk_flags or "ATR_EXTENSION" in risk_flags:
        volat_q = _dim("WEAK", {"atr_14": atr14, "atr_extension": atr_ext},
                       f"Elevated volatility/extension flagged (ATR14 {atr14}, extension {atr_ext}x).")
    else:
        volat_q = _dim("SUPPORTED", {"atr_14": atr14, "atr_extension": atr_ext},
                       f"ATR(14) is {atr14} with controlled extension ({atr_ext}x <= {ATR_EXTENSION_LIMIT}x limit).")

    # 7. Broader market support
    pct20 = _safe_float(breadth_summary.get("pct_above_20_sma"))
    ad_ratio = _safe_float(breadth_summary.get("advance_decline_ratio"))
    if "WEAK_MARKET_BREADTH" in risk_flags or (pct20 is not None and pct20 < 40.0):
        mkt_q = _dim("WEAK", {"pct_above_20_sma": pct20, "advance_decline_ratio": ad_ratio},
                     f"Broader market breadth is weak (20-DMA: {pct20}%, A/D: {ad_ratio}), increasing failure risk.")
    elif pct20 is None:
        mkt_q = _dim("INSUFFICIENT", {"pct_above_20_sma": None, "advance_decline_ratio": ad_ratio},
                     "20-DMA market breadth requires >= 20 sessions.", ["SMA_20_BREADTH"])
    elif pct20 >= 55.0 and (ad_ratio is None or ad_ratio >= 1.1):
        mkt_q = _dim("SUPPORTED", {"pct_above_20_sma": pct20, "advance_decline_ratio": ad_ratio},
                     f"Broad market participation supports momentum (20-DMA: {pct20}%, A/D: {ad_ratio}).")
    else:
        mkt_q = _dim("MIXED", {"pct_above_20_sma": pct20, "advance_decline_ratio": ad_ratio},
                     f"Market breadth is neutral/mixed (20-DMA: {pct20}%, A/D: {ad_ratio}).")

    # 8. Historical evidence sufficiency
    if total_cnt > 0 and avail_cnt == total_cnt and atr14 is not None and deliv_state == "MEASURED":
        hist_q = _dim("SUPPORTED", {"available_count": avail_cnt, "total_tracked_components": total_cnt},
                      f"All {avail_cnt}/{total_cnt} tracked evidence components and ATR(14) are measured.")
    elif avail_cnt > 0:
        hist_q = _dim("INSUFFICIENT", {"available_count": avail_cnt, "total_tracked_components": total_cnt},
                      f"{avail_cnt}/{total_cnt} tracked components measured; missing items remain explicitly excluded.", unavail)
    else:
        hist_q = _dim("UNAVAILABLE", {"available_count": 0, "total_tracked_components": total_cnt},
                      "Insufficient historical observations.", unavail)

    dims = {
        "trend_quality": trend_q,
        "breakout_quality": brk_q,
        "volume_confirmation": vol_q,
        "delivery_participation": del_q,
        "liquidity_adequacy": liq_q,
        "volatility_extension_risk": volat_q,
        "broader_market_support": mkt_q,
        "historical_evidence_sufficiency": hist_q,
    }

    strong = [f"{k}: {v['explanation']}" for k, v in dims.items() if v["classification"] == "SUPPORTED"]
    conflicting = [f"{k}: {v['explanation']}" for k, v in dims.items() if v["classification"] in ("MIXED", "WEAK")]
    missing_info = [f"{k}: {v['explanation']}" for k, v in dims.items() if v["classification"] in ("INSUFFICIENT", "UNAVAILABLE")]

    # Invalidation intelligence (strictly observable conditions, never fabricated levels)
    inv_conds: List[Dict[str, Any]] = []
    if sma20 is not None:
        inv_conds.append({"condition": f"Close falls below SMA20 ({sma20})", "reference_available": True, "status": "MONITOR"})
    elif sma5 is not None:
        inv_conds.append({"condition": f"Close falls below SMA5 ({sma5}); SMA20 unavailable", "reference_available": False, "status": "INSUFFICIENT_EVIDENCE"})
    if prior_high is not None and (brk20 == "CONFIRMED_BREAKOUT" or win_brk):
        inv_conds.append({"condition": f"Breakout fails and close drops back below prior high ({prior_high})", "reference_available": True, "status": "MONITOR"})
    else:
        inv_conds.append({"condition": "20-session breakout reference high unavailable", "reference_available": False, "status": "INSUFFICIENT_EVIDENCE"})
    if vol_ratio is not None:
        inv_conds.append({"condition": "Volume expansion disappears (< 1.0x trailing baseline)", "reference_available": True, "status": "MONITOR"})
    if deliv_state == "MEASURED":
        inv_conds.append({"condition": "Delivery participation weakens below its 20-day trailing average", "reference_available": True, "status": "MONITOR"})
    else:
        inv_conds.append({"condition": f"Relative delivery baseline unavailable ({deliv_state})", "reference_available": False, "status": "INSUFFICIENT_EVIDENCE"})
    if atr14 is not None:
        inv_conds.append({"condition": f"ATR extension exceeds {ATR_EXTENSION_LIMIT}x ATR14 ({atr14})", "reference_available": True, "status": "MONITOR"})
    else:
        inv_conds.append({"condition": "ATR(14) extension threshold unavailable (< 15 sessions)", "reference_available": False, "status": "INSUFFICIENT_EVIDENCE"})
    inv_conds.append({"condition": "Market breadth deteriorates further or liquidity drops below ₹25L / 10,000 shares", "reference_available": True, "status": "MONITOR"})

    main_risk = risk_flags[0] if risk_flags else ("INSUFFICIENT_EVIDENCE" if missing_info else "NONE_OBSERVED")
    monitor_list = [c["condition"] for c in inv_conds if c["status"] == "MONITOR"]

    opp_quality = {
        "dimensions": dims,
        "summary": {
            "strong_supporting_evidence": strong,
            "conflicting_evidence": conflicting,
            "main_risk": main_risk,
            "missing_information": missing_info,
            "conditions_worth_monitoring": monitor_list,
        },
    }
    invalidation_intel = {
        "observed_risks": risk_flags,
        "invalidation_conditions": inv_conds,
        "unavailable_evidence": unavail,
    }
    return opp_quality, invalidation_intel


class MarketIntelligenceService:
    """Deterministic, read-only NSE Market Intelligence Engine v1."""

    def __init__(
        self,
        *,
        data_root: Optional[Path] = None,
        environ: Optional[Mapping[str, str]] = None,
        archive_source: str = DEFAULT_ARCHIVE_SOURCE,
    ) -> None:
        if archive_source not in ARCHIVE_SOURCES:
            raise ValueError(f"Unsupported archive_source: {archive_source!r}. Allowed: {sorted(ARCHIVE_SOURCES)}")
        self.archive_source = archive_source
        self.data_root = Path(data_root) if data_root is not None else resolve_research_data_root(environ)
        self.eod_service = PublicNseEodService(
            data_root=self.data_root,
            environ=environ,
            archive_subdir=ARCHIVE_SOURCES[archive_source],
        )

    def _load_cm_and_delivery(
        self,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[Tuple[str, str, str], Dict[str, Any]], set]:
        cm_rows = self.eod_service._load_cm_rows()
        idx_rows = self.eod_service._load_indices_rows()
        deliv_by_key, deliv_ambiguous = self.eod_service._load_delivery_index()
        return cm_rows, idx_rows, deliv_by_key, deliv_ambiguous

    def _build_bars_by_isin_date(
        self,
        cm_rows: Sequence[Mapping[str, Any]],
        target_date: str,
    ) -> Tuple[List[str], Dict[str, Dict[str, Dict[str, Any]]], Dict[str, List[str]], Dict[str, List[str]]]:
        """Group CM EQ rows by ISIN (or fallback key) and date strictly <= target_date."""
        all_dates = sorted({str(r.get("date") or "").strip() for r in cm_rows if r.get("date")})
        causal_dates = [d for d in all_dates if d <= target_date]
        bars_by_isin_date: Dict[str, Dict[str, Dict[str, Any]]] = {}
        duplicate_keys: Dict[str, List[str]] = {}
        conflicting_duplicates: Dict[str, List[str]] = {}

        for r in cm_rows:
            dt = str(r.get("date") or "").strip()
            if not dt or dt > target_date:
                continue
            sym = str(r.get("symbol") or "").strip().upper()
            ser = str(r.get("series") or "EQ").strip().upper()
            isin = str(r.get("isin") or "").strip()
            key = isin if isin else f"MISSING_ISIN:{sym}:{ser}"
            o = _safe_float(r.get("open"))
            h = _safe_float(r.get("high"))
            l = _safe_float(r.get("low"))
            c = _safe_float(r.get("close"))
            pc = _safe_float(r.get("prev_close"))
            vol = _safe_float(r.get("volume"))
            turn = _safe_float(r.get("turnover"))
            bar = {
                "date": dt,
                "isin": isin or None,
                "symbol": sym,
                "series": ser,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "prev_close": pc,
                "volume": vol,
                "turnover": turn if turn is not None else 0.0,
                "source_file": str(r.get("source_file") or "UNAVAILABLE"),
            }
            per_isin = bars_by_isin_date.setdefault(key, {})
            if dt in per_isin:
                duplicate_keys.setdefault(key, []).append(dt)
                existing = per_isin[dt]
                same_obs = (
                    existing.get("symbol") == bar["symbol"]
                    and existing.get("series") == bar["series"]
                    and existing.get("open") == bar["open"]
                    and existing.get("high") == bar["high"]
                    and existing.get("low") == bar["low"]
                    and existing.get("close") == bar["close"]
                    and existing.get("prev_close") == bar["prev_close"]
                    and existing.get("volume") == bar["volume"]
                )
                if not same_obs:
                    conflicting_duplicates.setdefault(key, []).append(dt)
            else:
                per_isin[dt] = bar

        return causal_dates, bars_by_isin_date, duplicate_keys, conflicting_duplicates

    def _compute_supported_breadth(
        self,
        *,
        target_date: str,
        causal_dates: Sequence[str],
        bars_by_isin_date: Mapping[str, Mapping[str, Mapping[str, Any]]],
        duplicate_keys: Mapping[str, Sequence[str]],
    ) -> Dict[str, Any]:
        """Compute breadth reusing breakout_intelligence and adding supported shorter-window metrics."""
        base_breadth = compute_universe_breadth(
            target_date,
            causal_dates,
            bars_by_isin_date,
            historical_membership_verified=False,
            universe_label="PROSPECTIVE_NSE_CM_EQ_ARCHIVE",
        )

        # Evaluate short-term (5-SMA) and supported window highs/lows causally
        eligible_5 = 0
        above_5 = 0
        window_lookback = min(DEFAULT_BREAKOUT_LOOKBACK, max(0, len(causal_dates) - 1))
        eligible_win_hl = 0
        win_highs = 0
        win_lows = 0
        zero_vol_count = 0
        missing_isin_count = 0
        duplicate_count = len(duplicate_keys)

        for key, date_map in bars_by_isin_date.items():
            if key.startswith("MISSING_ISIN:"):
                missing_isin_count += 1
            today_bar = date_map.get(target_date)
            if not today_bar:
                continue
            vol = today_bar.get("volume")
            if vol is None or vol <= 0:
                zero_vol_count += 1

            # Gather contiguous trailing valid closes up to target_date
            seq_bars: List[Mapping[str, Any]] = []
            for d in reversed(causal_dates):
                b = date_map.get(d)
                if b is None:
                    break
                o, h, l, c = b.get("open"), b.get("high"), b.get("low"), b.get("close")
                if None in (o, h, l, c) or min(o, h, l, c) <= 0 or h < max(o, c) or l > min(o, c) or h < l:
                    break
                seq_bars.append(b)
            seq_bars.reverse()
            closes = [float(b["close"]) for b in seq_bars]

            if len(closes) >= SHORT_TREND_LOOKBACK:
                sma5 = _trailing_sma(closes, SHORT_TREND_LOOKBACK)
                if sma5 is not None:
                    eligible_5 += 1
                    if closes[-1] > sma5:
                        above_5 += 1

            if window_lookback >= MIN_WINDOW_BREAKOUT_LOOKBACK and len(closes) >= window_lookback + 1:
                prior_closes = closes[-(window_lookback + 1):-1]
                eligible_win_hl += 1
                if closes[-1] > max(prior_closes):
                    win_highs += 1
                if closes[-1] < min(prior_closes):
                    win_lows += 1

        adv = int(base_breadth.get("advances") or 0)
        dec = int(base_breadth.get("declines") or 0)
        unch = int(base_breadth.get("unchanged") or 0)
        elig = int(base_breadth.get("eligible_count") or 0)
        pct_adv = round((adv / elig) * 100.0, 2) if elig > 0 else None
        pct_5 = round((above_5 / eligible_5) * 100.0, 2) if eligible_5 > 0 else None

        has_20d_history = len(causal_dates) >= DEFAULT_BREAKOUT_LOOKBACK + 1
        has_50d_history = len(causal_dates) >= DEFAULT_SMA_LONG

        exclusion_summary: Dict[str, int] = {}
        for reasons in (base_breadth.get("exclusion_reasons") or {}).values():
            for rsn in reasons:
                exclusion_summary[rsn] = exclusion_summary.get(rsn, 0) + 1

        return {
            "session_date": target_date,
            "available_history_sessions": len(causal_dates),
            "universe_label": base_breadth.get("universe_label"),
            "historical_membership_verified": False,
            "survivorship_warning": (
                "Available universe reflects prospective normalized NSE CM EQ files and is not "
                "a complete point-in-time historical survivorship-free universe."
            ),
            "eligible_count": elig,
            "excluded_count": int(base_breadth.get("excluded_count") or 0),
            "exclusion_summary": exclusion_summary,
            "zero_or_missing_volume_count": zero_vol_count,
            "missing_isin_count": missing_isin_count,
            "duplicate_isin_date_count": duplicate_count,
            "advances": adv,
            "declines": dec,
            "unchanged": unch,
            "advance_decline_ratio": base_breadth.get("advance_decline_ratio"),
            "advance_decline_status": base_breadth.get("advance_decline_status"),
            "pct_advancing": pct_adv,
            "pct_above_5_sma": pct_5,
            "eligible_5_sma_count": eligible_5,
            "pct_above_20_sma": base_breadth.get("pct_above_20_sma") if has_20d_history else None,
            "eligible_20_sma_count": int(base_breadth.get("eligible_20_sma_count") or 0),
            "sma_20_status": "AVAILABLE" if has_20d_history else f"UNAVAILABLE_INSUFFICIENT_HISTORY (requires 20 sessions; {len(causal_dates)} available)",
            "pct_above_50_sma": base_breadth.get("pct_above_50_sma") if has_50d_history else None,
            "eligible_50_sma_count": int(base_breadth.get("eligible_50_sma_count") or 0),
            "sma_50_status": "AVAILABLE" if has_50d_history else f"UNAVAILABLE_INSUFFICIENT_HISTORY (requires 50 sessions; {len(causal_dates)} available)",
            "new_20d_closing_highs": base_breadth.get("new_20d_closing_highs") if has_20d_history else None,
            "new_20d_closing_lows": base_breadth.get("new_20d_closing_lows") if has_20d_history else None,
            "new_20d_hl_status": "AVAILABLE" if has_20d_history else f"UNAVAILABLE_INSUFFICIENT_HISTORY (requires 21 sessions; {len(causal_dates)} available)",
            "window_lookback_sessions": window_lookback if eligible_win_hl > 0 else 0,
            "new_window_closing_highs": win_highs if eligible_win_hl > 0 else None,
            "new_window_closing_lows": win_lows if eligible_win_hl > 0 else None,
            "eligible_window_hl_count": eligible_win_hl,
        }

    def _evaluate_instrument(
        self,
        *,
        key: str,
        date_map: Mapping[str, Mapping[str, Any]],
        causal_dates: Sequence[str],
        target_date: str,
        deliv_by_key: Mapping[Tuple[str, str, str], Mapping[str, Any]],
        deliv_ambiguous: set,
        deliv_history_by_sym_ser: Mapping[Tuple[str, str], Sequence[Mapping[str, Any]]],
        breadth_summary: Mapping[str, Any],
        conflicting_duplicate_dates: Sequence[str] = (),
        ambiguous_delivery_sym_ser: Optional[Mapping[Tuple[str, str], Any]] = None,
        cm_isin_by_date_sym_ser: Optional[Mapping[Tuple[str, str, str], Any]] = None,
        min_turnover_inr: float = DEFAULT_MIN_TURNOVER_INR,
        min_volume_shares: int = DEFAULT_MIN_VOLUME_SHARES,
    ) -> Dict[str, Any]:
        today_bar = date_map.get(target_date)
        if not today_bar:
            return {"eligible": False, "key": key, "reason": "MISSING_SESSION_BAR"}

        sym = str(today_bar.get("symbol") or "").strip().upper()
        ser = str(today_bar.get("series") or "EQ").strip().upper()
        isin = today_bar.get("isin")
        instrument_type, classification_basis = classify_instrument(isin, ser)
        o, h, l, c = today_bar.get("open"), today_bar.get("high"), today_bar.get("low"), today_bar.get("close")
        pc = today_bar.get("prev_close")
        vol = today_bar.get("volume")
        turn = today_bar.get("turnover")

        risk_flags: List[str] = []
        exclusion_reasons: List[str] = []
        if conflicting_duplicate_dates:
            exclusion_reasons.append("CONFLICTING_DUPLICATE_CM_OBSERVATION")
        if not isin:
            exclusion_reasons.append("MISSING_ISIN")
        if None in (o, h, l, c) or min(o, h, l, c) <= 0 or h < max(o, c) or l > min(o, c) or h < l:
            exclusion_reasons.append("INVALID_OHLCV")
        if vol is None or vol <= 0:
            exclusion_reasons.append("ZERO_OR_MISSING_VOLUME")

        if exclusion_reasons:
            return {
                "eligible": False,
                "instrument_type": instrument_type,
                "classification_basis": classification_basis,
                "symbol": sym,
                "isin": isin,
                "series": ser,
                "session_date": target_date,
                "close": c,
                "volume": int(vol) if vol is not None else None,
                "turnover": turn,
                "liquidity_status": "UNAVAILABLE" if (vol is None or vol <= 0) else "UNCHECKED",
                "caution_status": "EXCLUDED",
                "exclusion_reasons": exclusion_reasons,
                "risk_flags": sorted(set(exclusion_reasons)),
            }

        # Build causal contiguous bar series up to target_date
        seq_bars: List[Mapping[str, Any]] = []
        for d in reversed(causal_dates):
            b = date_map.get(d)
            if b is None:
                break
            bo, bh, bl, bc = b.get("open"), b.get("high"), b.get("low"), b.get("close")
            if None in (bo, bh, bl, bc) or min(bo, bh, bl, bc) <= 0 or bh < max(bo, bc) or bl > min(bo, bc) or bh < bl:
                break
            seq_bars.append(b)
        seq_bars.reverse()

        # Check discontinuity in contiguous window
        has_discontinuity = False
        for i in range(1, len(seq_bars)):
            prev_c = float(seq_bars[i - 1]["close"])
            curr_c = float(seq_bars[i]["close"])
            if prev_c > 0 and (abs(curr_c - prev_c) / prev_c) * 100.0 > DEFAULT_DISCONTINUITY_PCT:
                has_discontinuity = True
                break
        if has_discontinuity:
            return {
                "eligible": False,
                "symbol": sym,
                "isin": isin,
                "series": ser,
                "session_date": target_date,
                "close": c,
                "exclusion_reasons": ["SUSPICIOUS_CA_DISCONTINUITY"],
                "risk_flags": ["SUSPICIOUS_CA_DISCONTINUITY"],
            }

        closes = [float(b["close"]) for b in seq_bars]
        daily_chg_pct = round(((c - pc) / pc) * 100.0, 4) if (pc is not None and pc > 0) else None
        overnight_gap_pct = round(((o - pc) / pc) * 100.0, 4) if (pc is not None and pc > 0) else None
        clv = round((c - l) / (h - l), 4) if h > l else None

        sma_5 = round(_trailing_sma(closes, SHORT_TREND_LOOKBACK), 4) if len(closes) >= SHORT_TREND_LOOKBACK else None
        # 5-session return spans 5 trading intervals (closes[-1] vs closes[-6], requiring >= 6 closes)
        ret_5d_pct = (
            round(((closes[-1] - closes[-(SHORT_TREND_LOOKBACK + 1)]) / closes[-(SHORT_TREND_LOOKBACK + 1)]) * 100.0, 4)
            if len(closes) >= SHORT_TREND_LOOKBACK + 1 and closes[-(SHORT_TREND_LOOKBACK + 1)] > 0
            else None
        )
        sma_20 = round(_trailing_sma(closes, DEFAULT_SMA_SHORT), 4) if len(closes) >= DEFAULT_SMA_SHORT else None

        # Causal ATR(14) & ATR extension (requires >= 15 closed bars)
        atr_14_raw = _causal_atr(seq_bars, DEFAULT_ATR_PERIOD)
        atr_14 = round(atr_14_raw, 4) if atr_14_raw is not None else None
        atr_extension: Optional[float] = None
        ref_sma = sma_20 if sma_20 is not None else sma_5
        if atr_14_raw is not None and atr_14_raw > 0 and ref_sma is not None:
            atr_extension = round((c - ref_sma) / atr_14_raw, 4)
            if atr_extension > ATR_EXTENSION_LIMIT:
                risk_flags.append("ATR_EXTENSION")
        elif atr_14_raw is None:
            risk_flags.append("INSUFFICIENT_RISK_HISTORY")

        if daily_chg_pct is not None and abs(daily_chg_pct) >= EXTREME_DAILY_MOVE_PCT:
            risk_flags.append("EXTREME_DAILY_MOVE")
        if overnight_gap_pct is not None and abs(overnight_gap_pct) >= LARGE_OVERNIGHT_GAP_PCT:
            risk_flags.append("LARGE_OVERNIGHT_GAP")

        # Liquidity assessment (validated close * volume vs exchange turnover)
        computed_turnover_inr = round(float(c) * float(vol), 2)
        turnover_inr = round(float(turn), 2) if (turn is not None and float(turn) > 0) else computed_turnover_inr
        if turnover_inr is None or turnover_inr <= 0 or vol <= 0:
            liquidity_status = "UNAVAILABLE"
            risk_flags.append("MISSING_LIQUIDITY_EVIDENCE")
        elif turnover_inr < min_turnover_inr or int(vol) < min_volume_shares:
            liquidity_status = "FAIL_LOW_LIQUIDITY"
            risk_flags.append("LOW_LIQUIDITY")
        else:
            liquidity_status = "PASS"

        # Breakout 20d via existing breakout_intelligence when >=21 sessions exist
        breakout_20d_status = "UNAVAILABLE_INSUFFICIENT_HISTORY"
        breakout_20d_result: Optional[Dict[str, Any]] = None
        if len(causal_dates) >= DEFAULT_BREAKOUT_LOOKBACK + 1:
            breakout_20d_result = evaluate_breakout_candidate(
                isin,
                date_map,
                causal_dates,
                target_date,
                breadth_summary=breadth_summary,
            )
            breakout_20d_status = str(breakout_20d_result.get("breakout_state") or "UNAVAILABLE")
            risk_flags.extend(breakout_20d_result.get("failure_risk_flags") or [])

        # Window breakout over supported prior sessions (5..20)
        win_lookback = min(DEFAULT_BREAKOUT_LOOKBACK, max(0, len(seq_bars) - 1))
        window_high_breakout: Optional[bool] = None
        prior_window_high: Optional[float] = None
        if win_lookback >= MIN_WINDOW_BREAKOUT_LOOKBACK:
            prior_closes = closes[-(win_lookback + 1):-1]
            prior_window_high = round(max(prior_closes), 4)
            window_high_breakout = c > prior_window_high

        # Causal volume expansion over prior valid positive-volume sessions
        prior_vols = [
            float(b["volume"])
            for b in seq_bars[-(win_lookback + 1):-1]
            if b.get("volume") is not None and float(b["volume"]) > 0
        ]
        volume_ratio: Optional[float] = None
        if win_lookback >= MIN_WINDOW_BREAKOUT_LOOKBACK and len(prior_vols) == win_lookback:
            avg_vol = sum(prior_vols) / float(len(prior_vols))
            if avg_vol > 0:
                volume_ratio = round(float(vol) / avg_vol, 4)

        # Delivery participation join on (target_date, symbol, series)
        dkey = (target_date, sym, ser)
        deliv_qty: Optional[int] = None
        deliv_pct: Optional[float] = None
        src_deliv_pct: Optional[float] = None
        if dkey in deliv_ambiguous:
            deliv_status = "AMBIGUOUS_DELIVERY_JOIN"
            risk_flags.append("AMBIGUOUS_DELIVERY_JOIN")
        elif dkey in deliv_by_key:
            drow = deliv_by_key[dkey]
            if str(drow.get("validation_status") or "") == "VALID":
                deliv_qty = _safe_int(drow.get("deliverable_qty"))
                deliv_pct = _safe_float(drow.get("delivery_pct"))
                src_deliv_pct = _safe_float(drow.get("source_delivery_pct"))
                deliv_status = "AVAILABLE" if (deliv_qty is not None and deliv_pct is not None) else "INCOMPLETE"
            else:
                deliv_status = f"UNVERIFIED:{drow.get('validation_status') or 'INVALID'}"
                risk_flags.append("UNVERIFIED_DELIVERY")
        else:
            deliv_status = "MISSING"
            risk_flags.append("MISSING_DELIVERY")

        # Component scoring (v2_continuous_causal: strictly measurable, continuous, missing = 0.0)
        available_evidence: List[str] = []
        unavailable_evidence: List[str] = []

        # 1. Trend Persistence (max 25.0): multi-session MA gap & 5d return
        trend_score = 0.0
        if sma_20 is not None and sma_20 > 0:
            available_evidence.append("SMA_20")
            if sma_5 is not None and sma_5 > 0:
                available_evidence.append("SMA_5")
                sma5_pct = ((c - sma_5) / sma_5) * 100.0
                trend_score += 10.0 * _clamp(sma5_pct / 5.0, 0.0, 1.0)
            else:
                unavailable_evidence.append("SMA_5")
            sma20_pct = ((c - sma_20) / sma_20) * 100.0
            trend_score += 15.0 * _clamp(sma20_pct / 8.0, 0.0, 1.0)
        else:
            unavailable_evidence.append("SMA_20")
            if sma_5 is not None and sma_5 > 0:
                available_evidence.append("SMA_5")
                sma5_pct = ((c - sma_5) / sma_5) * 100.0
                trend_score += 15.0 * _clamp(sma5_pct / 6.0, 0.0, 1.0)
            else:
                unavailable_evidence.append("SMA_5")
            if ret_5d_pct is not None:
                available_evidence.append("RETURN_5D")
                trend_score += 10.0 * _clamp(ret_5d_pct / 10.0, 0.0, 1.0)
            else:
                unavailable_evidence.append("RETURN_5D")
        trend_score = round(_clamp(trend_score, 0.0, 25.0), 2)

        # 2. Breakout & Intraday Candle Quality (max 25.0): orthogonal to multi-day SMA slope
        breakout_score = 0.0
        if breakout_20d_status == "CONFIRMED_BREAKOUT":
            available_evidence.append("BREAKOUT_20D")
            breakout_score += 15.0
        elif breakout_20d_status == "UNAVAILABLE_INSUFFICIENT_HISTORY":
            unavailable_evidence.append("BREAKOUT_20D")
            if window_high_breakout is not None:
                available_evidence.append(f"BREAKOUT_{win_lookback}D")
                if window_high_breakout and prior_window_high and prior_window_high > 0:
                    brk_pct = ((c - prior_window_high) / prior_window_high) * 100.0
                    breakout_score += 6.0 + 4.0 * _clamp(brk_pct / 3.0, 0.0, 1.0)
            else:
                unavailable_evidence.append("BREAKOUT_WINDOW")
        else:
            available_evidence.append("BREAKOUT_20D")

        if daily_chg_pct is not None and clv is not None:
            available_evidence.append("CLV")
            if daily_chg_pct > 0:
                breakout_score += 10.0 * _clamp((clv - 0.35) / 0.65, 0.0, 1.0)
            if daily_chg_pct > 0 and clv < 0.35:
                risk_flags.append("WEAK_CLOSE_LOCATION")
        else:
            unavailable_evidence.append("CLV")
        breakout_score = round(_clamp(breakout_score, 0.0, 25.0), 2)

        # 3. Volume Expansion (max 25.0): smooth log-scaled volume_ratio (0.8x -> 0, 5.0x -> 25)
        volume_score = 0.0
        if volume_ratio is not None:
            available_evidence.append("VOLUME_RATIO")
            if volume_ratio > 0.8:
                num = math.log1p(volume_ratio) - math.log1p(0.8)
                den = math.log1p(5.0) - math.log1p(0.8)
                volume_score = 25.0 * _clamp(num / den, 0.0, 1.0)
            if window_high_breakout and volume_ratio < 1.0:
                risk_flags.append("UNCONFIRMED_LOW_VOLUME_BREAKOUT")
        else:
            unavailable_evidence.append("VOLUME_RATIO")
            risk_flags.append("UNAVAILABLE_VOLUME_BASELINE")
        volume_score = round(_clamp(volume_score, 0.0, 25.0), 2)

        # 4. Relative Delivery Participation (max 25.0): requires >= 20 prior valid sessions
        delivery_score = 0.0
        trailing_avg_delivery_pct: Optional[float] = None
        relative_delivery_vs_avg_pct_points: Optional[float] = None
        if instrument_type == "ETF_OR_MF_UNIT":
            relative_delivery_status = "EXCLUDED_ETF_NON_EQUITY"
            unavailable_evidence.append("RELATIVE_DELIVERY_20D")
        elif deliv_status == "AVAILABLE" and deliv_pct is not None:
            available_evidence.append("DELIVERY_PCT_OBSERVED")
            raw_hist = sorted(
                (r for r in deliv_history_by_sym_ser.get((sym, ser), ()) if str(r.get("date") or "") <= target_date),
                key=lambda r: str(r.get("date") or ""),
            )
            window_obs = raw_hist[-(RELATIVE_DELIVERY_TRAILING_WINDOW + 1):]
            window_isins = set()
            if cm_isin_by_date_sym_ser is not None:
                for obs in window_obs:
                    window_isins.update(cm_isin_by_date_sym_ser.get((str(obs.get("date") or ""), sym, ser), ()))
                window_isins.update(cm_isin_by_date_sym_ser.get((target_date, sym, ser), ()))
            elif ambiguous_delivery_sym_ser is not None:
                window_isins.update(ambiguous_delivery_sym_ser.get((sym, ser), ()))

            if len(window_isins) > 1:
                relative_delivery_status = "IDENTITY_AMBIGUOUS"
                delivery_evidence_state = "IDENTITY_AMBIGUOUS"
                unavailable_evidence.append("RELATIVE_DELIVERY_20D")
                risk_flags.append("IDENTITY_AMBIGUOUS")
            else:
                sym_hist = window_obs
                if cm_isin_by_date_sym_ser is not None and isin:
                    sym_hist = [
                        r for r in sym_hist
                        if set(cm_isin_by_date_sym_ser.get((str(r.get("date") or ""), sym, ser), ())) == {isin}
                    ]
                if len(sym_hist) >= RELATIVE_DELIVERY_TRAILING_WINDOW + 1:
                    hist_eval = evaluate_delivery_history(
                        f"SYMBOL:{sym}",
                        sym_hist,
                        target_date,
                        series=ser,
                        trailing_window=RELATIVE_DELIVERY_TRAILING_WINDOW,
                        expected_session_dates=causal_dates,
                    )
                    dc = hist_eval.get("derived_comparisons") or {}
                    trailing_avg_delivery_pct = dc.get("trailing_avg_delivery_pct")
                    relative_delivery_vs_avg_pct_points = dc.get("vs_trailing_avg_pct_points")
                if relative_delivery_vs_avg_pct_points is not None:
                    relative_delivery_status = "AVAILABLE"
                    delivery_evidence_state = "MEASURED"
                    available_evidence.append("RELATIVE_DELIVERY_20D")
                    level_pts = 10.0 * _clamp(deliv_pct / 80.0, 0.0, 1.0)
                    rel_pts = 15.0 * _clamp(relative_delivery_vs_avg_pct_points / 20.0, 0.0, 1.0)
                    delivery_score = round(_clamp(level_pts + rel_pts, 0.0, 25.0), 2)
                else:
                    relative_delivery_status = "INSUFFICIENT_HISTORY"
                    delivery_evidence_state = "INSUFFICIENT_HISTORY"
                    unavailable_evidence.append("RELATIVE_DELIVERY_20D")
        else:
            relative_delivery_status = "UNAVAILABLE"
            delivery_evidence_state = "UNAVAILABLE"
            unavailable_evidence.append("DELIVERY_PCT_OBSERVED")
            unavailable_evidence.append("RELATIVE_DELIVERY_20D")
        if instrument_type == "ETF_OR_MF_UNIT":
            delivery_evidence_state = "EXCLUDED_ETF_NON_EQUITY"

        total_score = round(_clamp(trend_score + breakout_score + volume_score + delivery_score, 0.0, 100.0), 2)
        risk_flags = sorted(set(risk_flags))
        caution_flags = (
            "EXTREME_DAILY_MOVE",
            "LARGE_OVERNIGHT_GAP",
            "ATR_EXTENSION",
            "LOW_LIQUIDITY",
            "MISSING_LIQUIDITY_EVIDENCE",
            "AMBIGUOUS_DELIVERY_JOIN",
            "UNVERIFIED_DELIVERY",
            "MISSING_DELIVERY",
            "UNAVAILABLE_VOLUME_BASELINE",
            "UNCONFIRMED_LOW_VOLUME_BREAKOUT",
            "WEAK_CLOSE_LOCATION",
        )
        is_watch_only = any(f in risk_flags for f in caution_flags)
        if instrument_type in ("OTHER_EQUITY_SERIES", "UNKNOWN"):
            risk_flags = sorted(set(risk_flags + ["NON_OPERATING_EQUITY_OR_UNKNOWN_TYPE"]))
            is_watch_only = True
        caution_status = (
            "WATCH_CAUTION" if is_watch_only
            else "ETF_SEPARATE" if instrument_type == "ETF_OR_MF_UNIT"
            else "NORMAL"
        )

        explanation = (
            f"Trend {trend_score}/25, Breakout/CLV {breakout_score}/25, "
            f"Volume {volume_score}/25, RelDelivery {delivery_score}/25 [{delivery_evidence_state}]"
        )
        total_tracked = len(available_evidence) + len(unavailable_evidence)
        evidence_coverage = {
            "available_count": len(available_evidence),
            "unavailable_count": len(unavailable_evidence),
            "total_tracked_components": total_tracked,
            "coverage_ratio": round(len(available_evidence) / float(total_tracked), 4) if total_tracked > 0 else 0.0,
        }

        return {
            "eligible": True,
            "watch_only": is_watch_only,
            "scoring_version": SCORING_VERSION,
            "instrument_type": instrument_type,
            "classification_basis": classification_basis,
            "caution_status": caution_status,
            "symbol": sym,
            "isin": isin,
            "series": ser,
            "session_date": target_date,
            "close": c,
            "prev_close": pc,
            "daily_change_pct": daily_chg_pct,
            "overnight_gap_pct": overnight_gap_pct,
            "atr_14": atr_14,
            "atr_extension": atr_extension,
            "volume": int(vol),
            "turnover": turn,
            "turnover_inr": turnover_inr,
            "computed_turnover_inr": computed_turnover_inr,
            "liquidity_status": liquidity_status,
            "sma_5": sma_5,
            "ret_5d_pct": ret_5d_pct,
            "sma_20": sma_20,
            "short_term_trend": (
                "ABOVE_5SMA" if (sma_5 is not None and c > sma_5)
                else "BELOW_OR_AT_5SMA" if sma_5 is not None
                else "UNAVAILABLE"
            ),
            "medium_term_trend": (
                "ABOVE_20SMA" if (sma_20 is not None and c > sma_20)
                else "BELOW_OR_AT_20SMA" if sma_20 is not None
                else "UNAVAILABLE_INSUFFICIENT_HISTORY"
            ),
            "window_lookback_sessions": win_lookback if window_high_breakout is not None else 0,
            "prior_window_high": prior_window_high,
            "window_high_breakout": window_high_breakout,
            "breakout_20d_status": breakout_20d_status,
            "volume_ratio": volume_ratio,
            "close_location_value": clv,
            "deliverable_qty": deliv_qty,
            "delivery_pct": deliv_pct,
            "source_delivery_pct": src_deliv_pct,
            "delivery_status": deliv_status,
            "delivery_evidence_state": delivery_evidence_state,
            "relative_delivery_status": relative_delivery_status,
            "trailing_avg_delivery_pct": trailing_avg_delivery_pct,
            "relative_delivery_vs_avg_pct_points": relative_delivery_vs_avg_pct_points,
            "component_scores": {
                "trend_persistence": trend_score,
                "breakout_candle_quality": breakout_score,
                "volume_expansion": volume_score,
                "delivery_participation": delivery_score,
            },
            "component_states": {
                "trend_persistence": "MEASURED" if (sma_5 is not None or sma_20 is not None) else "UNAVAILABLE",
                "breakout_candle_quality": "MEASURED" if (window_high_breakout is not None or breakout_20d_status != "UNAVAILABLE_INSUFFICIENT_HISTORY") else "UNAVAILABLE",
                "volume_expansion": "MEASURED" if volume_ratio is not None else "UNAVAILABLE",
                "delivery_participation": delivery_evidence_state,
            },
            "component_maximums": {
                "trend_persistence": 25.0,
                "breakout_candle_quality": 25.0,
                "volume_expansion": 25.0,
                "delivery_participation": 25.0,
            },
            "total_score": total_score,
            "max_possible_score": 100.0,
            "evidence_coverage": evidence_coverage,
            "available_evidence": available_evidence,
            "unavailable_evidence": unavailable_evidence,
            "risk_flags": risk_flags,
            "explanation": explanation,
            "provenance": {
                "ohlcv": PROVENANCE_EXCHANGE_OBSERVED,
                "daily_change_pct": PROVENANCE_CALCULATED if daily_chg_pct is not None else "UNAVAILABLE",
                "deliverable_qty": PROVENANCE_EXCHANGE_OBSERVED if deliv_qty is not None else "UNAVAILABLE",
                "delivery_pct": PROVENANCE_CALCULATED if deliv_pct is not None else "UNAVAILABLE",
                "source_delivery_pct": PROVENANCE_EXCHANGE_OBSERVED if src_deliv_pct is not None else "UNAVAILABLE",
            },
        }

    def generate_report(
        self,
        *,
        session_date: Optional[str] = None,
        limit: int = 25,
        min_turnover_inr: float = DEFAULT_MIN_TURNOVER_INR,
        min_volume_shares: int = DEFAULT_MIN_VOLUME_SHARES,
    ) -> Dict[str, Any]:
        """Generate deterministic NSE Market Intelligence Report for session_date."""
        effective_limit = max(1, min(int(limit), MAX_SHORTLIST_LIMIT))
        eff_min_turnover = max(0.0, float(min_turnover_inr))
        eff_min_volume = max(0, int(min_volume_shares))
        liquidity_policy = {
            "min_turnover_inr": eff_min_turnover,
            "min_volume_shares": eff_min_volume,
            "empirically_validated": False,
            "limitation": (
                "Default liquidity thresholds are heuristic tradability filters, not empirically validated "
                "execution-capacity bounds. Daily EOD turnover does not measure order-book depth or bid-ask spread."
            ),
        }
        cm_rows, idx_rows, deliv_by_key, deliv_ambiguous = self._load_cm_and_delivery()
        if not cm_rows:
            return {
                "status": "UNAVAILABLE",
                "reason": "NORMALIZED_CM_EOD_UNAVAILABLE",
                "archive_source": self.archive_source,
                "data_freshness": "UNAVAILABLE",
                "timeframe": "1D_EOD",
                "data_source": "PUBLIC_NSE_EOD",
                "requires_broker_auth": False,
                "order_execution_enabled": False,
                "liquidity_policy": liquidity_policy,
                "session_date": None,
                "latest_available_session": None,
                "available_dates": [],
            }

        all_dates = sorted({str(r.get("date") or "").strip() for r in cm_rows if r.get("date")})
        latest_date = all_dates[-1] if all_dates else None
        target_date = (session_date or "").strip() or latest_date
        if not target_date or target_date not in all_dates:
            return {
                "status": "UNAVAILABLE",
                "reason": f"SESSION_DATE_UNAVAILABLE:{target_date}",
                "data_source": "PUBLIC_NSE_EOD",
                "requires_broker_auth": False,
                "order_execution_enabled": False,
                "liquidity_policy": liquidity_policy,
                "session_date": target_date,
                "latest_available_session": latest_date,
                "available_dates": all_dates,
            }

        causal_dates, bars_by_isin_date, duplicate_keys, conflicting_duplicates = self._build_bars_by_isin_date(cm_rows, target_date)
        breadth = self._compute_supported_breadth(
            target_date=target_date,
            causal_dates=causal_dates,
            bars_by_isin_date=bars_by_isin_date,
            duplicate_keys=duplicate_keys,
        )

        # Index snapshot for Nifty 50 / Nifty Bank on target_date
        index_snapshot: Dict[str, Any] = {}
        for r in idx_rows:
            if str(r.get("date") or "").strip() == target_date:
                iname = str(r.get("index_name") or "").strip()
                if iname in ("Nifty 50", "Nifty Bank"):
                    index_snapshot[iname] = {
                        "close": _safe_float(r.get("close")),
                        "open": _safe_float(r.get("open")),
                        "high": _safe_float(r.get("high")),
                        "low": _safe_float(r.get("low")),
                        "volume": _safe_int(r.get("volume")),
                        "source_file": str(r.get("source_file") or "UNAVAILABLE"),
                    }

        deliv_history_by_sym_ser: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for (dt, sym, ser), drow in deliv_by_key.items():
            if not dt or dt > target_date:
                continue
            if str(drow.get("validation_status") or "") != "VALID":
                continue
            deliv_history_by_sym_ser.setdefault((sym, ser), []).append({
                "symbol": sym,
                "series": ser,
                "date": dt,
                "traded_qty": drow.get("traded_qty"),
                "deliverable_qty": drow.get("deliverable_qty"),
                "source_delivery_pct": drow.get("source_delivery_pct"),
                "source_file": drow.get("source_file") or "UNAVAILABLE",
                "source_format": drow.get("source_format") or "NSE_SEC_BHAVDATA_FULL_CSV",
            })

        cm_isin_by_date_sym_ser: Dict[Tuple[str, str, str], set] = {}
        sym_ser_isins_causal: Dict[Tuple[str, str], set] = {}
        for dmap in bars_by_isin_date.values():
            for dt_bar, bar in dmap.items():
                if not dt_bar or dt_bar > target_date:
                    continue
                b_isin = str(bar.get("isin") or "").strip().upper()
                b_sym = str(bar.get("symbol") or "").strip().upper()
                b_ser = str(bar.get("series") or "EQ").strip().upper()
                if b_isin and b_sym:
                    cm_isin_by_date_sym_ser.setdefault((dt_bar, b_sym, b_ser), set()).add(b_isin)
                    sym_ser_isins_causal.setdefault((b_sym, b_ser), set()).add(b_isin)

        shortlist_candidates: List[Dict[str, Any]] = []
        etf_candidates: List[Dict[str, Any]] = []
        avoid_watch_items: List[Dict[str, Any]] = []

        for key in sorted(bars_by_isin_date.keys()):
            ev = self._evaluate_instrument(
                key=key,
                date_map=bars_by_isin_date[key],
                causal_dates=causal_dates,
                target_date=target_date,
                deliv_by_key=deliv_by_key,
                deliv_ambiguous=deliv_ambiguous,
                deliv_history_by_sym_ser=deliv_history_by_sym_ser,
                breadth_summary=breadth,
                conflicting_duplicate_dates=conflicting_duplicates.get(key, ()),
                ambiguous_delivery_sym_ser=sym_ser_isins_causal,
                cm_isin_by_date_sym_ser=cm_isin_by_date_sym_ser,
                min_turnover_inr=eff_min_turnover,
                min_volume_shares=eff_min_volume,
            )
            if not ev.get("eligible"):
                if ev.get("reason") != "MISSING_SESSION_BAR":
                    avoid_watch_items.append({
                        "category": "EXCLUDED_OR_INVALID",
                        "instrument_type": ev.get("instrument_type", "UNKNOWN"),
                        "symbol": ev.get("symbol"),
                        "isin": ev.get("isin"),
                        "series": ev.get("series"),
                        "close": ev.get("close"),
                        "volume": ev.get("volume"),
                        "turnover_inr": ev.get("turnover"),
                        "liquidity_status": ev.get("liquidity_status", "UNAVAILABLE"),
                        "caution_status": ev.get("caution_status", "EXCLUDED"),
                        "reasons": ev.get("exclusion_reasons") or [],
                    })
                continue

            if ev.get("instrument_type") == "ETF_OR_MF_UNIT":
                etf_row = dict(ev)
                etf_row["etf_note"] = "ETF_DELIVERY_NOT_EQUIVALENT_TO_EQUITY"
                etf_candidates.append(etf_row)
            elif ev.get("watch_only"):
                avoid_watch_items.append({
                    "category": "WATCH_CAUTION",
                    "instrument_type": ev.get("instrument_type"),
                    "classification_basis": ev.get("classification_basis"),
                    "symbol": ev.get("symbol"),
                    "isin": ev.get("isin"),
                    "series": ev.get("series"),
                    "close": ev.get("close"),
                    "daily_change_pct": ev.get("daily_change_pct"),
                    "overnight_gap_pct": ev.get("overnight_gap_pct"),
                    "volume": ev.get("volume"),
                    "turnover_inr": ev.get("turnover_inr"),
                    "liquidity_status": ev.get("liquidity_status"),
                    "caution_status": ev.get("caution_status"),
                    "delivery_pct": ev.get("delivery_pct"),
                    "volume_ratio": ev.get("volume_ratio"),
                    "total_score": ev.get("total_score"),
                    "reasons": ev.get("risk_flags") or [],
                })
            else:
                shortlist_candidates.append(ev)

        shortlist_candidates.sort(
            key=lambda x: (
                -(_safe_float(x.get("total_score")) or 0.0),
                -int((x.get("evidence_coverage") or {}).get("available_count") or 0),
                -(_safe_float(x.get("turnover_inr")) or 0.0),
                str(x.get("symbol") or ""),
                str(x.get("series") or ""),
            )
        )
        ranked_shortlist: List[Dict[str, Any]] = []
        for idx, item in enumerate(shortlist_candidates[:effective_limit], start=1):
            row = dict(item)
            row["rank"] = idx
            opp_q, inv_i = build_opportunity_quality_and_invalidation(row, breadth, target_date)
            row["opportunity_quality"] = opp_q
            row["invalidation_intelligence"] = inv_i
            ranked_shortlist.append(row)

        etf_candidates.sort(
            key=lambda x: (
                -(_safe_float(x.get("turnover_inr")) or 0.0),
                -(_safe_float(x.get("total_score")) or 0.0),
                str(x.get("symbol") or ""),
            )
        )
        ranked_etfs: List[Dict[str, Any]] = []
        for idx, item in enumerate(etf_candidates[:effective_limit], start=1):
            row = dict(item)
            row["etf_rank"] = idx
            ranked_etfs.append(row)

        avoid_watch_items.sort(
            key=lambda x: (
                0 if x.get("category") == "WATCH_CAUTION" else 1,
                -(_safe_float(x.get("total_score")) or -1.0),
                str(x.get("symbol") or ""),
            )
        )

        return {
            "status": "AVAILABLE",
            "data_source": "PUBLIC_NSE_EOD",
            "archive_source": self.archive_source,
            "data_freshness": "HISTORICAL_EOD",
            "scoring_version": SCORING_VERSION,
            "timeframe": "1D_EOD",
            "is_intraday": False,
            "timezone": "Asia/Kolkata",
            "requires_broker_auth": False,
            "order_execution_enabled": False,
            "session_date": target_date,
            "latest_available_session": latest_date,
            "date_range": {"start": all_dates[0], "end": all_dates[-1]} if all_dates else None,
            "available_dates": all_dates,
            "liquidity_policy": liquidity_policy,
            "relative_delivery_policy": {
                "trailing_window_sessions": RELATIVE_DELIVERY_TRAILING_WINDOW,
                "minimum_sessions_required": RELATIVE_DELIVERY_TRAILING_WINDOW + 1,
                "available_sessions": len(causal_dates),
                "status": (
                    "AVAILABLE" if len(causal_dates) >= RELATIVE_DELIVERY_TRAILING_WINDOW + 1
                    else "INSUFFICIENT_HISTORY"
                ),
                "note": (
                    "Relative delivery scoring requires >= 20 prior valid sessions (21 total) via "
                    "evaluate_delivery_history(). When insufficient, delivery_participation=0.0 and "
                    "absolute delivery% is never silently substituted as historical confirmation."
                ),
            },
            "freshness_notice": (
                f"Verified NSE EOD data for {target_date} (latest available session: {latest_date}). "
                "Do not interpret historical EOD observations as live or current-day market data."
            ),
            "market_overview": {
                **breadth,
                "index_snapshot": index_snapshot,
            },
            "opportunity_shortlist_total": len(shortlist_candidates),
            "opportunity_shortlist_limit": effective_limit,
            "opportunity_shortlist": ranked_shortlist,
            "etf_research_total": len(etf_candidates),
            "etf_research_results": ranked_etfs,
            "avoid_watch_total": len(avoid_watch_items),
            "avoid_watch": avoid_watch_items[:effective_limit],
            "methodology_and_provenance": {
                "observation_date": target_date,
                "archive_source": self.archive_source,
                "timeframe": "1D_EOD",
                "data_freshness": "HISTORICAL_EOD",
                "date_range": {"start": all_dates[0], "end": all_dates[-1]} if all_dates else None,
                "source_files": [
                    f"prospective/archive/{ARCHIVE_SOURCES[self.archive_source]}/indices_daily.csv",
                    f"prospective/archive/{ARCHIVE_SOURCES[self.archive_source]}/cm_eq_isin_prospective.csv",
                    f"prospective/archive/{ARCHIVE_SOURCES[self.archive_source]}/delivery_prospective.csv",
                ],
                "instrument_classification": (
                    "Classified deterministically from verified ISIN prefix and exchange series: "
                    "INF* -> ETF_OR_MF_UNIT (separated from operating-equity shortlist), "
                    "INE* + EQ -> OPERATING_EQUITY, INE* + other series -> OTHER_EQUITY_SERIES, else UNKNOWN."
                ),
                "risk_diagnostics": (
                    f"EXTREME_DAILY_MOVE (|daily_chg| >= {EXTREME_DAILY_MOVE_PCT}%), "
                    f"LARGE_OVERNIGHT_GAP (|open-prev_close|/prev_close >= {LARGE_OVERNIGHT_GAP_PCT}%), "
                    f"ATR_EXTENSION (> {ATR_EXTENSION_LIMIT}x ATR(14), requires >= 15 closed sessions; "
                    "else INSUFFICIENT_RISK_HISTORY)."
                ),
                "ranking_methodology": {
                    "scoring_version": SCORING_VERSION,
                    "trend_persistence_max_25": "Continuous MA-gap & 5d return slope (10+15 pts via 5-SMA/20-SMA when >=20 sessions; 15+10 pts via 5-SMA/5d-return when <20 sessions).",
                    "breakout_candle_quality_max_25": "15 pts 20d closing-high breakout (or 6..10 pts window breakout when <21 sessions) + 0..10 pts smooth CLV (0.35..1.0 on positive day).",
                    "volume_expansion_max_25": "Smooth log1p scaling from 0.8x (0 pts) to 5.0x+ (25 pts) vs prior valid sessions.",
                    "delivery_participation_max_25": "Requires >=20 prior valid sessions via evaluate_delivery_history(): 0..10 pts level + 0..15 pts vs trailing avg; 0.0 when INSUFFICIENT_HISTORY.",
                },
                "exclusions": (
                    "Records with missing ISIN, invalid OHLCV, zero/missing volume, >35% corporate-action discontinuity, "
                    "LOW_LIQUIDITY, EXTREME_DAILY_MOVE, LARGE_OVERNIGHT_GAP, ATR_EXTENSION, or non-operating-equity type "
                    "are excluded from the primary operating-equity shortlist and disclosed under avoid_watch or etf_research_results."
                ),
                "limitations": [
                    f"Dataset currently contains {len(causal_dates)} causal sessions up to {target_date}; 20-DMA, 50-DMA, and ATR(14) require 20, 50, and 15 sessions respectively.",
                    "Prospective CM EQ universe is not a complete point-in-time survivorship-free historical universe.",
                    "Default liquidity thresholds are heuristic tradability filters, not empirically validated execution-capacity bounds.",
                    "Research shortlist only — not a probability of profit, guaranteed signal, or order instruction.",
                ],
            },
        }
