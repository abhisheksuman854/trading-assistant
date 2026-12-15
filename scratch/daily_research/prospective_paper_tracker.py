#!/usr/bin/env python3
"""
Prospective Daily EOD Paper Validation Tracker for Frozen C_Baseline_Uptrend.

Hardened for:
1. Strict frozen-config SHA-256 verification and direct parameter consumption.
2. Causal prospective corporate-action handling:
   - Detection-date suspension + append-only event ledger.
   - Minimum 20 consecutive valid post-detection trading sessions before resumption.
   - Pure post-event lookback (ATR(14), 20d breakout, 20d turnover never mix pre-event prices).
   - Manual clearance records reviewer, timestamp, reason, evidence, and still requires >= 20 post-event sessions.
3. CA-flagged open-position lifecycle:
   - Stops ordinary SL/Target/horizon return calculation on discontinuous prices.
   - Retains position as OPEN_CA_FLAGGED_FOR_REVIEW / UNRESOLVED_CA_REVIEW_REQUIRED,
     valued conservatively at last clean pre-CA price until explicit review resolution.
4. Controlled verified session-calendar maintenance & enforcement.
5. Reconciled universe counts and idempotent, immutable ledger writes.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

def _default_research_root() -> Path:
    raw = str(os.environ.get("TRADELENS_RESEARCH_DATA_ROOT", "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "Library" / "Application Support" / "TradeLens AI" / "research"


EXPECTED_CONFIG_SHA256 = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"
DEFAULT_ARCHIVE = _default_research_root() / "archive_502"
DEFAULT_CONFIG = Path(__file__).resolve().parent / "frozen_c_baseline_uptrend.json"
DEFAULT_PAPER_DIR = _default_research_root() / "prospective" / "paper_tracking_final"
CA_RESUME_CLEAN_SESSIONS = 20
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


config_sha256 = file_sha256


def load_verified_frozen_config(
    config_path: Path, expected_hash: str = EXPECTED_CONFIG_SHA256
) -> Tuple[Dict[str, Any], str]:
    actual_hash = file_sha256(config_path)
    if actual_hash != expected_hash:
        raise RuntimeError(
            f"Frozen config SHA-256 mismatch for {config_path}: expected {expected_hash}, got {actual_hash}"
        )
    return json.loads(config_path.read_text(encoding="utf-8")), actual_hash


def load_verified_calendar(calendar_path: Path) -> Set[str]:
    data = json.loads(calendar_path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "verified_sessions" in data:
        return set(data["verified_sessions"])
    if isinstance(data, list):
        return set(data)
    raise ValueError(f"Invalid calendar schema in {calendar_path}")


def default_nse_url_fetcher(url: str) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return getattr(resp, "status", 200), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return 0, b""


def extend_verified_calendar(
    calendar_path: Path,
    candidate_date: str,
    fetcher: Callable[[str], Tuple[int, bytes]] = default_nse_url_fetcher,
    is_special_session: bool = False,
) -> Dict[str, Any]:
    """
    Controlled calendar extension using official NSE Index + CM BhavCopy URLs.
    Never infers weekend or weekday sessions without HTTP 200 verification.
    """
    d_obj = date.fromisoformat(candidate_date)
    ddmmyyyy = d_obj.strftime("%d%m%Y")
    yyyymmdd = d_obj.strftime("%Y%m%d")
    idx_url = f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{ddmmyyyy}.csv"
    cm_url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip"

    cal = json.loads(calendar_path.read_text(encoding="utf-8"))
    verified = set(cal.get("verified_sessions", []))
    updates = cal.setdefault("calendar_updates", [])

    idx_code, idx_bytes = fetcher(idx_url)
    cm_code, cm_bytes = fetcher(cm_url)
    retrieved_at = datetime.now(timezone.utc).isoformat()

    if idx_code == 200 and len(idx_bytes) > 0 and cm_code == 200 and len(cm_bytes) > 0:
        status = "VERIFIED_TRADING_SESSION"
        verified.add(candidate_date)
        cal["verified_sessions"] = sorted(verified)
        cal["total_verified_sessions"] = len(verified)
        if is_special_session or d_obj.weekday() >= 5:
            cal.setdefault("special_weekend_sessions", []).append({
                "date": candidate_date,
                "day": d_obj.strftime("%A"),
                "reason": "Verified Official NSE Special Session",
                "verified_http": 200,
            })
    elif idx_code == 404 or cm_code == 404:
        status = "HOLIDAY_OR_NON_TRADING_404"
    else:
        status = f"UNVERIFIED_ERROR_IDX_{idx_code}_CM_{cm_code}"

    rec = {
        "date": candidate_date,
        "verification_status": status,
        "retrieved_at_utc": retrieved_at,
        "source_urls": {"nse_indices": idx_url, "nse_cm": cm_url},
        "source_hashes": {
            "nse_indices_sha256": hashlib.sha256(idx_bytes).hexdigest() if idx_bytes else None,
            "nse_cm_sha256": hashlib.sha256(cm_bytes).hexdigest() if cm_bytes else None,
        },
    }
    updates.append(rec)
    calendar_path.write_text(json.dumps(cal, indent=2), encoding="utf-8")
    return rec


def load_causal_data(
    archive_dir: Path, as_of_date: Optional[str] = None
) -> Tuple[List[str], Dict[str, Dict[str, float]], Dict[str, Dict[str, Dict[str, Any]]], Dict[str, str]]:
    """Loads Nifty 50 and ISIN-keyed EQ bars strictly <= as_of_date plus source SHA-256 hashes."""
    idx_path = archive_dir / "normalized/indices_daily.csv"
    cm_path = archive_dir / "benchmark/cm_eq_isin_502.csv"
    source_hashes = {
        "indices_daily_sha256": file_sha256(idx_path),
        "cm_eq_isin_sha256": file_sha256(cm_path),
    }

    nifty: Dict[str, Dict[str, float]] = {}
    with idx_path.open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            dt = r["date"].strip()
            if as_of_date and dt > as_of_date:
                continue
            if r["index_name"].strip() == "Nifty 50":
                nifty[dt] = {
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                }
    dates = sorted(nifty.keys())
    date_set = set(dates)

    bars_by_isin_date: Dict[str, Dict[str, Dict[str, Any]]] = defaultdict(dict)
    with cm_path.open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            dt = r["date"]
            if dt not in date_set:
                continue
            o, h, l, c = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
            if o <= 0 or h < l or o > h or o < l or c > h or c < l:
                continue
            bars_by_isin_date[r["isin"]][dt] = {
                "date": dt,
                "isin": r["isin"],
                "symbol": r["symbol"],
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": int(r["volume"]),
                "turnover": float(r["turnover"]),
            }
    return dates, nifty, bars_by_isin_date, source_hashes


def causal_nifty_regime(dates: List[str], nifty: Dict[str, Dict[str, float]], cfg: Optional[Dict[str, Any]] = None) -> str:
    """Computes Nifty 50 regime at dates[-1] using strictly closed bars <= dates[-1]."""
    rg = (cfg or {}).get("regime_gate", {})
    k = int(rg.get("pivot_confirmation_k", 2))
    hyst = float(rg.get("hysteresis_pct", 0.1)) / 100.0
    trans_bars = int(rg.get("transition_window_bars", 2))

    bars = [nifty[d] for d in dates]
    sh: List[Tuple[int, float]] = []
    sl: List[Tuple[int, float]] = []
    base: List[str] = []

    for t in range(len(bars)):
        j = t - k
        if j >= k:
            if all(bars[j]["high"] > bars[j - m]["high"] for m in range(1, k + 1)) and all(
                bars[j]["high"] > bars[j + m]["high"] for m in range(1, k + 1)
            ):
                sh.append((j, bars[j]["high"]))
            if all(bars[j]["low"] < bars[j - m]["low"] for m in range(1, k + 1)) and all(
                bars[j]["low"] < bars[j + m]["low"] for m in range(1, k + 1)
            ):
                sl.append((j, bars[j]["low"]))

        if len(sh) >= 2 and len(sl) >= 2:
            h1, h2 = sh[-2][1], sh[-1][1]
            l1, l2 = sl[-2][1], sl[-1][1]
            if h2 > h1 * (1.0 + hyst) and l2 > l1 * (1.0 + hyst):
                reg = "UPTREND"
            elif h2 < h1 * (1.0 - hyst) and l2 < l1 * (1.0 - hyst):
                reg = "DOWNTREND"
            else:
                reg = "SIDEWAYS"
        else:
            reg = "INSUFFICIENT_PIVOTS"
        base.append(reg)

    last_chg = -999
    for t in range(len(dates)):
        if t > 0 and base[t] != base[t - 1] and base[t - 1] != "INSUFFICIENT_PIVOTS":
            last_chg = t
    if 0 <= (len(dates) - 1 - last_chg) < trans_bars and base[-1] != "INSUFFICIENT_PIVOTS":
        return "TRANSITION"
    return base[-1] if base else "INSUFFICIENT_PIVOTS"


def trailing_atr(bars: List[Dict[str, Any]], period: int) -> Optional[float]:
    if len(bars) < period + 1:
        return None
    trs = []
    for i in range(len(bars) - period, len(bars)):
        b = bars[i]
        pc = bars[i - 1]["close"]
        trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    return sum(trs) / period


def manual_clear_ca_suspension(
    state: Dict[str, Any],
    isin: str,
    reviewer: str,
    timestamp_utc: str,
    reason: str,
    evidence: str,
    dates: List[str],
    bars_by_isin_date: Dict[str, Dict[str, Dict[str, Any]]],
) -> Dict[str, Any]:
    """
    Manual research clearance for a CA-suspended ISIN.
    Records reviewer, timestamp, reason, and evidence, and enforces >= 20 valid
    post-detection trading sessions (cannot silently bypass missing data).
    """
    ca_rec = state.get("ca_suspended_isins", {}).get(isin)
    if not ca_rec:
        raise ValueError(f"ISIN {isin} is not in ca_suspended_isins.")
    det_date = ca_rec["detection_date"]
    dmap = bars_by_isin_date.get(isin, {})
    post_bars = [dt for dt in dates if dt >= det_date and dt in dmap]
    if len(post_bars) < CA_RESUME_CLEAN_SESSIONS + 1:
        raise ValueError(
            f"Cannot clear {isin}: only {len(post_bars)} post-event bars since {det_date}; "
            f"requires >= {CA_RESUME_CLEAN_SESSIONS + 1} valid post-event sessions."
        )
    ca_rec["status"] = "RESUMED"
    ca_rec["manual_clearance"] = {
        "reviewer": reviewer,
        "timestamp_utc": timestamp_utc,
        "reason": reason,
        "evidence": evidence,
    }
    return {
        "event_type": "CA_MANUAL_CLEARANCE",
        "isin": isin,
        "detection_date": det_date,
        "reviewer": reviewer,
        "timestamp_utc": timestamp_utc,
        "reason": reason,
        "evidence": evidence,
        "post_event_bars_verified": len(post_bars),
    }


def resolve_ca_flagged_position(
    state: Dict[str, Any],
    isin: str,
    reviewer: str,
    timestamp_utc: str,
    reason: str,
    evidence: str,
    authoritative_exit_price: float,
    exit_date: str,
    cost_bps_scenarios: List[int] = (10, 20, 30, 50),
) -> Dict[str, Any]:
    """Explicitly resolves a CA-flagged open position after manual research review."""
    open_pos = state.get("open_positions", [])
    target_idx = next((i for i, p in enumerate(open_pos) if p["isin"] == isin and p.get("ca_flagged")), None)
    if target_idx is None:
        raise ValueError(f"No CA-flagged open position found for ISIN {isin}.")
    p = open_pos.pop(target_idx)
    gross_ret = (authoritative_exit_price - p["entry_price"]) / p["entry_price"]
    cost_rets = {f"{bps}bps": round((gross_ret - bps / 10000.0) * 100.0, 4) for bps in cost_bps_scenarios}
    net_proceeds_10 = p["shares_10bps"] * authoritative_exit_price * (1.0 - (10.0 / 2.0) / 10000.0)
    state["cash_10bps"] += net_proceeds_10
    pnl_10 = net_proceeds_10 - p["cost_basis_10bps"]
    closed = {
        "isin": isin,
        "symbol": p["symbol"],
        "entry_date": p["entry_date"],
        "exit_date": exit_date,
        "entry_price": p["entry_price"],
        "exit_price": round(authoritative_exit_price, 4),
        "outcome": "CA_REVIEW_RESOLVED",
        "ca_flagged": True,
        "pnl_10bps_inr": round(pnl_10, 2),
        "returns_by_cost": cost_rets,
        "review": {
            "reviewer": reviewer,
            "timestamp_utc": timestamp_utc,
            "reason": reason,
            "evidence": evidence,
        },
    }
    state.setdefault("closed_trades", []).append(closed)
    return closed


def evaluate_session(
    dates: List[str],
    nifty: Dict[str, Dict[str, float]],
    bars_by_isin_date: Dict[str, Dict[str, Dict[str, Any]]],
    state: Dict[str, Any],
    cfg: Dict[str, Any],
    cfg_hash: str,
    verified_calendar: Optional[Set[str]] = None,
    source_hashes: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Runs one idempotent, strictly causal EOD prospective paper-tracking step for dates[-1].
    """
    if not dates:
        raise ValueError("No trading dates available.")
    d = dates[-1]
    t = len(dates) - 1

    if verified_calendar is not None and d not in verified_calendar:
        raise ValueError(f"Session date {d} is NOT in the verified trading-session calendar.")

    processed = state.setdefault("processed_dates", {})
    if d in processed:
        existing_rep = dict(processed[d])
        existing_rep["idempotent_skip"] = True
        return state, existing_rep

    lookback = int(cfg["universe"]["lookback_sessions"])
    min_valid = int(cfg["universe"]["min_valid_sessions_in_lookback"])
    top_n = int(cfg["universe"]["top_n"])
    ca_thresh = float(cfg["corporate_action_policy"]["overnight_discontinuity_threshold_pct"]) / 100.0
    brk_lookback = int(cfg["signal"]["breakout_lookback"])
    required_regime = str(cfg["regime_gate"]["required_regime"])
    atr_period = int(cfg["execution_and_risk"]["atr_period"])
    max_hold = int(cfg["execution_and_risk"]["max_holding_sessions"])
    cost_scenarios = [int(x) for x in cfg["execution_and_risk"]["cost_bps_scenarios"]]
    max_slots = int(cfg["portfolio"]["max_concurrent_positions"])
    initial_cap = float(cfg["portfolio"]["initial_capital_inr"])

    if "cash_10bps" not in state:
        state["cash_10bps"] = initial_cap

    regime = causal_nifty_regime(dates, nifty, cfg)

    # 1. Causal Corporate-Action Detection & >= 20 Post-Event Session Resumption
    ca_suspended: Dict[str, Dict[str, Any]] = state.setdefault("ca_suspended_isins", {})
    new_ca_events: List[Dict[str, Any]] = []
    resumed_ca_events: List[Dict[str, Any]] = []

    # Cold-start causal trailing check: if state has no processed_dates yet, check trailing [t-lookback..t]
    # for any recent discontinuity so an ISIN with a recent split (e.g. TECHM 2026-11-30) starts suspended.
    is_cold_start = len(processed) == 0 and len(ca_suspended) == 0
    trail_start = max(1, t - lookback) if is_cold_start else t

    for isin, dmap in bars_by_isin_date.items():
        if d not in dmap:
            continue
        # Scan from trail_start..t (only t on normal daily runs)
        detected_today_or_cold = False
        for scan_i in range(trail_start, t + 1):
            sd = dates[scan_i]
            if sd not in dmap:
                continue
            cur_bar = dmap[sd]
            prev_bar = None
            for k in range(scan_i - 1, -1, -1):
                if dates[k] in dmap:
                    prev_bar = dmap[dates[k]]
                    break
            if prev_bar and prev_bar["close"] > 0:
                jump = abs(cur_bar["open"] - prev_bar["close"]) / prev_bar["close"]
                if jump > ca_thresh:
                    # Count clean post-event sessions from sd..d
                    post_cnt = sum(1 for k in range(scan_i + 1, t + 1) if dates[k] in dmap)
                    ev = {
                        "event_type": "CA_DISCONTINUITY_DETECTED",
                        "detection_date": sd,
                        "prev_date": prev_bar["date"],
                        "isin": isin,
                        "symbol": cur_bar["symbol"],
                        "prev_close": prev_bar["close"],
                        "open": cur_bar["open"],
                        "pct_jump": round((cur_bar["open"] - prev_bar["close"]) / prev_bar["close"] * 100.0, 2),
                        "status": "SUSPENDED_PENDING_RESEARCH_REVIEW",
                    }
                    new_ca_events.append(ev)
                    ca_suspended[isin] = {
                        "detection_date": sd,
                        "symbol": cur_bar["symbol"],
                        "clean_sessions_since": post_cnt,
                        "status": "SUSPENDED" if post_cnt < CA_RESUME_CLEAN_SESSIONS else "RESUMED",
                    }
                    detected_today_or_cold = True

        if not detected_today_or_cold and isin in ca_suspended and ca_suspended[isin]["status"] == "SUSPENDED":
            ca_suspended[isin]["clean_sessions_since"] += 1
            if ca_suspended[isin]["clean_sessions_since"] >= CA_RESUME_CLEAN_SESSIONS:
                ca_suspended[isin]["status"] = "RESUMED"
                ca_suspended[isin]["resumed_date"] = d
                resumed_ca_events.append({
                    "event_type": "CA_SUSPENSION_RESUMED",
                    "resumed_date": d,
                    "detection_date": ca_suspended[isin]["detection_date"],
                    "isin": isin,
                    "symbol": dmap[d]["symbol"],
                    "clean_sessions_observed": ca_suspended[isin]["clean_sessions_since"],
                })

    # 2. Process pending entries from previous session at Open[d]
    new_entries = []
    missing_entry_skips = []
    capacity_skips = []
    open_pos = state.get("open_positions", [])
    open_isins = {p["isin"] for p in open_pos}

    for sig in state.get("pending_signals", []):
        isin = sig["isin"]
        if isin in open_isins:
            continue
        if isin in ca_suspended and ca_suspended[isin]["status"] == "SUSPENDED":
            missing_entry_skips.append({"isin": isin, "symbol": sig["symbol"], "reason": "CA_DETECTED_ON_ENTRY_DAY"})
            continue
        bar = bars_by_isin_date[isin].get(d)
        if bar is None or bar["open"] <= 0:
            missing_entry_skips.append({"isin": isin, "symbol": sig["symbol"], "reason": "MISSING_OR_INVALID_OPEN"})
            continue
        if len(open_pos) >= max_slots:
            capacity_skips.append({"isin": isin, "symbol": sig["symbol"], "reason": f"CAPACITY_FULL_{max_slots}_SLOTS"})
            continue

        entry_p = bar["open"]
        sl = entry_p - 1.0 * sig["atr_14"]
        tgt = entry_p + 2.0 * sig["atr_14"]
        est_eq = state["cash_10bps"] + sum(p["shares_10bps"] * p.get("last_clean_pre_ca_price", p["last_price"]) for p in open_pos)
        alloc = min(state["cash_10bps"], est_eq / max_slots)
        if alloc <= 1.0:
            capacity_skips.append({"isin": isin, "symbol": sig["symbol"], "reason": "INSUFFICIENT_CASH"})
            continue

        half_10 = (10.0 / 2.0) / 10000.0
        shares = (alloc / (1.0 + half_10)) / entry_p
        state["cash_10bps"] -= alloc

        pos = {
            "isin": isin,
            "symbol": bar["symbol"],
            "signal_date": sig["signal_date"],
            "entry_date": d,
            "entry_price": round(entry_p, 4),
            "sl": round(sl, 4),
            "tgt": round(tgt, 4),
            "bars_held": 0,
            "shares_10bps": shares,
            "cost_basis_10bps": alloc,
            "last_price": entry_p,
            "last_clean_pre_ca_price": entry_p,
            "last_price_date": d,
            "stale_days": 0,
            "just_entered": True,
            "ca_flagged": False,
            "status": "OPEN",
        }
        open_pos.append(pos)
        open_isins.add(isin)
        new_entries.append({
            "isin": isin,
            "symbol": bar["symbol"],
            "entry_price": pos["entry_price"],
            "sl": pos["sl"],
            "tgt": pos["tgt"],
            "alloc_inr": round(alloc, 2),
        })

    # 3. Evaluate exits, CA-flagged open-position lifecycle, and MTM on bar d
    exits = []
    still_open = []
    suspended_alerts = []
    ca_flagged_open_positions = []
    realized_pnl_today = 0.0

    for p in open_pos:
        isin = p["isin"]
        is_new = p.pop("just_entered", False)

        # If a CA discontinuity is detected on d (or already flagged), freeze ordinary SL/Target evaluation!
        if isin in ca_suspended and ca_suspended[isin]["detection_date"] == d:
            if not p.get("ca_flagged"):
                p["last_clean_pre_ca_price"] = p["last_price"]
            p["ca_flagged"] = True
            p["status"] = "OPEN_CA_FLAGGED_FOR_REVIEW"

        bar = bars_by_isin_date[isin].get(d)
        if p.get("ca_flagged"):
            p["bars_held"] += 1
            if bar is not None:
                p["last_price"] = bar["close"]
                p["last_price_date"] = d
            if p["bars_held"] >= max_hold:
                p["status"] = "UNRESOLVED_CA_REVIEW_REQUIRED"
            ca_flagged_open_positions.append({
                "isin": isin,
                "symbol": p["symbol"],
                "entry_date": p["entry_date"],
                "last_clean_pre_ca_price": p["last_clean_pre_ca_price"],
                "last_observed_post_ca_price": p["last_price"],
                "bars_held": p["bars_held"],
                "status": p["status"],
            })
            still_open.append(p)
            continue

        if bar is None:
            p["stale_days"] += 1
            p["bars_held"] += 1
            if p["bars_held"] >= max_hold:
                p["status"] = "UNRESOLVED_SUSPENDED"
            suspended_alerts.append({
                "isin": isin,
                "symbol": p["symbol"],
                "last_price": p["last_price"],
                "stale_days": p["stale_days"],
                "status": p["status"],
            })
            still_open.append(p)
            continue

        p["bars_held"] += 1
        p["last_price"] = bar["close"]
        p["last_clean_pre_ca_price"] = bar["close"]
        p["last_price_date"] = d
        p["stale_days"] = 0

        outcome, exit_p = None, None
        if not is_new:
            if bar["open"] <= p["sl"]:
                outcome, exit_p = "LOSS_GAP_OPEN", bar["open"]
            elif bar["open"] >= p["tgt"]:
                outcome, exit_p = "WIN_GAP_OPEN", bar["open"]
        if outcome is None:
            if bar["low"] <= p["sl"]:
                outcome, exit_p = "LOSS", p["sl"]
            elif bar["high"] >= p["tgt"]:
                outcome, exit_p = "WIN", p["tgt"]
            elif p["bars_held"] >= max_hold:
                outcome, exit_p = "EXPIRED_HORIZON", bar["close"]

        if outcome is not None and exit_p is not None:
            gross_ret = (exit_p - p["entry_price"]) / p["entry_price"]
            cost_rets = {f"{bps}bps": round((gross_ret - bps / 10000.0) * 100.0, 4) for bps in cost_scenarios}
            net_proceeds_10 = p["shares_10bps"] * exit_p * (1.0 - (10.0 / 2.0) / 10000.0)
            state["cash_10bps"] += net_proceeds_10
            pnl_10 = net_proceeds_10 - p["cost_basis_10bps"]
            realized_pnl_today += pnl_10
            exits.append({
                "isin": isin,
                "symbol": p["symbol"],
                "entry_date": p["entry_date"],
                "exit_date": d,
                "entry_price": p["entry_price"],
                "exit_price": round(exit_p, 4),
                "outcome": outcome,
                "ca_flagged": False,
                "pnl_10bps_inr": round(pnl_10, 2),
                "returns_by_cost": cost_rets,
            })
        else:
            still_open.append(p)

    state["open_positions"] = still_open
    state["closed_trades"].extend(exits)

    # 4. Reconciled Universe Construction & Pure Post-Event Signal Scan on closed bar d
    lookback_dates = dates[max(0, t - lookback) : t]
    brk_dates = dates[max(0, t - brk_lookback) : t]

    total_valid_eq_isins = 0
    eligible_18_of_20_isins = 0
    excluded_insufficient_history = 0
    excluded_ca_suspended = 0
    eligible_candidates: List[Tuple[float, str, str]] = []

    for isin, dmap in bars_by_isin_date.items():
        if d not in dmap:
            continue
        total_valid_eq_isins += 1
        if isin in ca_suspended and ca_suspended[isin]["status"] == "SUSPENDED":
            excluded_ca_suspended += 1
            continue

        min_post_date = ca_suspended[isin]["detection_date"] if isin in ca_suspended else None
        hist_20 = [dmap[dt] for dt in lookback_dates if dt in dmap and (min_post_date is None or dt >= min_post_date)]
        if len(hist_20) < min_valid:
            excluded_insufficient_history += 1
            continue
        eligible_18_of_20_isins += 1
        avg_turn = sum(x["turnover"] for x in hist_20) / len(hist_20)
        eligible_candidates.append((avg_turn, dmap[d]["symbol"], isin))

    eligible_candidates.sort(key=lambda x: (-x[0], x[1]))
    top_selected = eligible_candidates[:top_n]
    selected_isins_scanned = 0
    skipped_atr = 0
    raw_breakouts = []
    accepted_signals = []
    rejected_regime = []

    for rank, (avg_turn, sym, isin) in enumerate(top_selected, 1):
        dmap = bars_by_isin_date[isin]
        cur = dmap[d]
        min_post_date = ca_suspended[isin]["detection_date"] if isin in ca_suspended else None
        hist_brk = [dmap[dt] for dt in brk_dates if dt in dmap and (min_post_date is None or dt >= min_post_date)]
        atr_bars = [dmap[dt] for dt in dates[max(0, t - 20) : t + 1] if dt in dmap and (min_post_date is None or dt >= min_post_date)]
        atr = trailing_atr(atr_bars, atr_period)
        if not atr or atr <= 0 or len(hist_brk) < min_valid:
            skipped_atr += 1
            continue
        selected_isins_scanned += 1
        brk_lvl = max(x["high"] for x in hist_brk)
        if cur["close"] <= brk_lvl:
            continue

        sig_rec = {
            "signal_date": d,
            "isin": isin,
            "symbol": sym,
            "turnover_rank": rank,
            "avg_turnover_20d": round(avg_turn, 2),
            "breakout_level": round(brk_lvl, 4),
            "close": round(cur["close"], 4),
            "atr_14": round(atr, 4),
            "regime": regime,
            "entry_assumption": "next_session_open",
            "stop_rule": "entry - 1.0*ATR(14)",
            "target_rule": "entry + 2.0*ATR(14)",
            "max_horizon_sessions": max_hold,
        }
        raw_breakouts.append(sig_rec)
        if regime == required_regime:
            accepted_signals.append(sig_rec)
        else:
            rejected_regime.append({**sig_rec, "rejected_reason": f"REGIME_{regime}"})

    state["pending_signals"] = accepted_signals
    state["last_processed_date"] = d

    # Conservative valuation: CA-flagged positions valued at last_clean_pre_ca_price
    pos_val = sum(
        p["shares_10bps"] * (p["last_clean_pre_ca_price"] if p.get("ca_flagged") else p["last_price"])
        for p in still_open
    )
    unrealized_pnl = sum(
        ((p["last_clean_pre_ca_price"] if p.get("ca_flagged") else p["last_price"]) - p["entry_price"]) * p["shares_10bps"]
        for p in still_open
    )
    total_eq = state["cash_10bps"] + pos_val

    report = {
        "run_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "idempotent_skip": False,
        "strategy_id": cfg["strategy_id"],
        "strategy_version": cfg["version"],
        "strategy_hash": cfg_hash,
        "source_hashes": source_hashes or {},
        "session_date": d,
        "market_regime": regime,
        "universe_reconciliation": {
            "total_valid_eq_isins": total_valid_eq_isins,
            "excluded_insufficient_history": excluded_insufficient_history,
            "excluded_ca_suspended": excluded_ca_suspended,
            "eligible_18_of_20_isins": eligible_18_of_20_isins,
            "actual_top_100_selected": len(top_selected),
            "selected_isins_scanned": selected_isins_scanned,
            "skipped_insufficient_atr": skipped_atr,
            "top_100_isins": [x[2] for x in top_selected],
        },
        "raw_breakout_signals_count": len(raw_breakouts),
        "accepted_signals_count": len(accepted_signals),
        "rejected_by_regime_count": len(rejected_regime),
        "accepted_signals": accepted_signals,
        "rejected_regime_signals": rejected_regime,
        "trade_decision": "QUALIFIED_SIGNALS" if accepted_signals else "NO TRADE",
        "new_entries": new_entries,
        "exits": exits,
        "open_positions": [
            {k: p[k] for k in ("isin", "symbol", "entry_date", "entry_price", "sl", "tgt", "bars_held", "last_price", "last_clean_pre_ca_price", "stale_days", "ca_flagged", "status")}
            for p in still_open
        ],
        "ca_events_detected": new_ca_events,
        "ca_suspensions_resumed": resumed_ca_events,
        "ca_flagged_open_positions": ca_flagged_open_positions,
        "suspended_or_missing_alerts": suspended_alerts,
        "capacity_skips": capacity_skips,
        "missing_entry_skips": missing_entry_skips,
        "portfolio_10bps": {
            "equity_inr": round(total_eq, 2),
            "cash_inr": round(state["cash_10bps"], 2),
            "exposure_pct": round(pos_val / total_eq * 100.0, 2) if total_eq > 0 else 0.0,
            "realized_pnl_today_inr": round(realized_pnl_today, 2),
            "unrealized_pnl_inr": round(unrealized_pnl, 2),
        },
    }
    processed[d] = report
    return state, report


def render_markdown_report(rep: Dict[str, Any]) -> str:
    u = rep["universe_reconciliation"]
    lines = [
        f"# Prospective EOD Paper Report — {rep['session_date']}",
        "",
        f"- **Run Timestamp (UTC):** `{rep['run_timestamp_utc']}`",
        f"- **Strategy:** `{rep['strategy_id']}` (`{rep['strategy_version']}`)",
        f"- **Strategy SHA-256:** `{rep['strategy_hash']}`",
        f"- **Market Regime (`Nifty 50` `k=2`):** **`{rep['market_regime']}`**",
        f"- **Decision:** **`{rep['trade_decision']}`**",
        "",
        "## Universe Reconciliation",
        f"- **Total Valid EQ ISINs Traded on {rep['session_date']}:** `{u['total_valid_eq_isins']}`",
        f"- **Excluded (`<18/20` trailing sessions):** `{u['excluded_insufficient_history']}`",
        f"- **Excluded (Causal CA Suspension):** `{u['excluded_ca_suspended']}`",
        f"- **Eligible (`>=18/20` & clean) ISINs:** `{u['eligible_18_of_20_isins']}`",
        f"- **Actual Top-100 Selected ISINs (Ranked by 20d Turnover):** `{u['actual_top_100_selected']}`",
        f"- **Selected ISINs Scanned (`ATR(14)` valid):** `{u['selected_isins_scanned']}` (skipped ATR: `{u['skipped_insufficient_atr']}`)",
        f"- **Breakout Signals:** `{rep['raw_breakout_signals_count']}` raw | `{rep['accepted_signals_count']}` accepted | `{rep['rejected_by_regime_count']}` rejected by regime",
        "",
        "## Portfolio Summary (10 bps Base)",
        f"- **Equity:** `₹{rep['portfolio_10bps']['equity_inr']:,.2f}` | **Cash:** `₹{rep['portfolio_10bps']['cash_inr']:,.2f}` | **Exposure:** `{rep['portfolio_10bps']['exposure_pct']}%`",
        f"- **Realized P&L Today:** `₹{rep['portfolio_10bps']['realized_pnl_today_inr']:,.2f}` | **Unrealized P&L:** `₹{rep['portfolio_10bps']['unrealized_pnl_inr']:,.2f}`",
        "",
        f"## Accepted Signals ({rep['accepted_signals_count']})",
    ]
    if not rep["accepted_signals"]:
        lines.append("- **NO TRADE** — No qualifying signals passed.")
    else:
        for s in rep["accepted_signals"]:
            lines.append(
                f"- `{s['symbol']}` (`{s['isin']}`, rank #{s['turnover_rank']}): Close `{s['close']}` > Breakout `{s['breakout_level']}`, ATR(14) `{s['atr_14']}`, Entry `Open[t+1]`"
            )

    lines.append("")
    lines.append(f"## Rejected by Regime Filter ({rep['rejected_by_regime_count']})")
    if not rep["rejected_regime_signals"]:
        lines.append("- None.")
    else:
        for s in rep["rejected_regime_signals"]:
            lines.append(f"- `{s['symbol']}` (`{s['isin']}`, rank #{s['turnover_rank']}): `{s['rejected_reason']}` (Close `{s['close']}` > `{s['breakout_level']}`)")

    lines.extend([
        "",
        "## Corporate-Action & Data Quality Alerts",
        f"- CA Discontinuities Detected Today: `{len(rep['ca_events_detected'])}` | Resumed: `{len(rep['ca_suspensions_resumed'])}` | Open Positions CA-Flagged: `{len(rep['ca_flagged_open_positions'])}` | Suspended/Missing Bar Alerts: `{len(rep['suspended_or_missing_alerts'])}`",
    ])
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run hardened prospective EOD paper tracking step.")
    parser.add_argument("--as-of-date", default=None, help="YYYY-MM-DD (defaults to latest completed session)")
    parser.add_argument("--archive-dir", default=str(DEFAULT_ARCHIVE))
    parser.add_argument("--out-dir", default=str(DEFAULT_PAPER_DIR))
    parser.add_argument("--calendar", default=None, help="Path to verified_session_calendar.json")
    args = parser.parse_args()

    cfg, cfg_hash = load_verified_frozen_config(DEFAULT_CONFIG, EXPECTED_CONFIG_SHA256)
    archive_dir = Path(args.archive_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    verified_cal = load_verified_calendar(Path(args.calendar)) if args.calendar else None
    dates, nifty, bars_by_isin_date, source_hashes = load_causal_data(archive_dir, args.as_of_date)

    state_path = out_dir / "paper_state.json"
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        state = {
            "strategy_id": cfg["strategy_id"],
            "strategy_hash": cfg_hash,
            "cash_10bps": cfg["portfolio"]["initial_capital_inr"],
            "open_positions": [],
            "pending_signals": [],
            "closed_trades": [],
            "ca_suspended_isins": {},
            "processed_dates": {},
            "last_processed_date": None,
        }

    state, report = evaluate_session(
        dates, nifty, bars_by_isin_date, state, cfg, cfg_hash, verified_cal, source_hashes
    )

    if not report["idempotent_skip"]:
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        with (out_dir / "paper_signals_ledger.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(report) + "\n")
        if report["ca_events_detected"] or report["ca_suspensions_resumed"]:
            with (out_dir / "ca_prospective_events.jsonl").open("a", encoding="utf-8") as f:
                for ev in report["ca_events_detected"] + report["ca_suspensions_resumed"]:
                    f.write(json.dumps(ev) + "\n")
        md_path = out_dir / f"daily_paper_report_{report['session_date']}.md"
        try:
            repo_root = Path(__file__).resolve().parents[2]
            import sys as _sys
            if str(repo_root) not in _sys.path:
                _sys.path.insert(0, str(repo_root))
            from backend.app.runtime.research_exports import ResearchExportService
            svc = ResearchExportService(repo_root=repo_root, archive_dir=archive_dir, paper_dir=out_dir)
            _, _, _, md_text, pdf_bytes = svc._build_canonical_for_date(report["session_date"])
            md_path.write_text(md_text, encoding="utf-8")
            (out_dir / f"daily_paper_report_{report['session_date']}.pdf").write_bytes(pdf_bytes)
        except Exception:
            md_path.write_text(render_markdown_report(report), encoding="utf-8")

    print(json.dumps({
        "session_date": report["session_date"],
        "idempotent_skip": report["idempotent_skip"],
        "strategy_hash": cfg_hash,
        "market_regime": report["market_regime"],
        "trade_decision": report["trade_decision"],
        "universe_reconciliation": {k: v for k, v in report["universe_reconciliation"].items() if k != "top_100_isins"},
        "raw_breakout_signals_count": report["raw_breakout_signals_count"],
        "accepted_signals_count": report["accepted_signals_count"],
        "rejected_by_regime_count": report["rejected_by_regime_count"],
    }, indent=2))


if __name__ == "__main__":
    main()
