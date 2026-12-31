"""Deterministic EOD Recommendation Outcome Evaluator (Phase 1.3).

Evaluates immutable recommendation snapshots from ``RecommendationJournal``
against subsequent validated local NSE EOD bars without look-ahead bias,
without modifying ``recommendation_snapshots``, and without fabricating prices,
targets, stop-losses, or strategy performance.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.data.session_clock import IST_ZONE, IndianMarketSessionClock
from backend.app.core.market_scanner import (
    DEFAULT_DISCONTINUITY_PCT,
    _load_nse_eod_dataset,
    is_valid_ohlcv_bar,
)
from backend.app.core.recommendation_journal import RecommendationJournal

EVALUATOR_VERSION = "eod_outcome_v1"
SUPPORTED_EOD_HORIZONS: Dict[str, int] = {
    "1D": 1,
    "3D": 3,
    "5D": 5,
    "10D": 10,
}


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
        return out if out == out else None
    except (TypeError, ValueError):
        return None


def _parse_iso_to_ist(raw: Optional[str]) -> Optional[datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        if len(text) == 10:
            d = date.fromisoformat(text)
            return datetime.combine(d, time(15, 30), tzinfo=IST_ZONE)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.replace(tzinfo=IST_ZONE) if dt.tzinfo is None else dt.astimezone(IST_ZONE)
    except ValueError:
        return None


def compute_actionable_start_date(
    *,
    data_as_of: Optional[str],
    generated_at: Optional[str],
    clock: IndianMarketSessionClock,
    return_details: bool = False,
) -> Any:
    """
    Derive the first NSE trading session whose market open (09:15 IST) is strictly
    after max(data_as_of_close_ist, generated_at_ist), requiring VERIFIED_TRADING_DAY.
    Returns (actionable_start_date, error_reason) or (actionable_start_date, error_reason, details) if return_details=True.
    """
    as_of_dt = _parse_iso_to_ist(data_as_of)
    if as_of_dt is None:
        details = {"calendar_status": "NOT_EVALUABLE", "uncertainty_reason": "MISSING_OR_INVALID_DATA_AS_OF"}
        return (None, "MISSING_OR_INVALID_DATA_AS_OF", details) if return_details else (None, "MISSING_OR_INVALID_DATA_AS_OF")

    gen_dt = _parse_iso_to_ist(generated_at)
    effective_ts = max(as_of_dt, gen_dt) if gen_dt is not None else as_of_dt

    cur = effective_ts.date()
    for _ in range(45):
        cal = clock.assess_trading_day(cur)
        c_status = cal["calendar_status"]
        session_open = datetime.combine(cur, time(9, 15), tzinfo=IST_ZONE)
        if c_status == "VERIFIED_NON_TRADING_DAY":
            cur += timedelta(days=1)
            continue
        if session_open <= effective_ts:
            cur += timedelta(days=1)
            continue
        if c_status in {"CALENDAR_UNCERTAINTY", "SPECIAL_SESSION_REQUIRES_REVIEW"}:
            details = {
                "candidate_actionable_date": cur.isoformat(),
                "calendar_status": c_status,
                "calendar_source": cal.get("calendar_source"),
                "calendar_effective_range": cal.get("calendar_effective_range"),
                "uncertainty_reason": cal.get("reason"),
            }
            return (None, c_status, details) if return_details else (None, c_status)
        if c_status == "VERIFIED_TRADING_DAY":
            details = {
                "candidate_actionable_date": cur.isoformat(),
                "calendar_status": "VERIFIED_TRADING_DAY",
                "calendar_source": cal.get("calendar_source"),
                "calendar_effective_range": cal.get("calendar_effective_range"),
                "uncertainty_reason": None,
            }
            return (cur.isoformat(), None, details) if return_details else (cur.isoformat(), None)
        cur += timedelta(days=1)
    details = {"calendar_status": "CALENDAR_UNCERTAINTY", "uncertainty_reason": "CALENDAR_HORIZON_EXCEEDED"}
    return (None, "CALENDAR_HORIZON_EXCEEDED", details) if return_details else (None, "CALENDAR_HORIZON_EXCEEDED")


def _compute_dataset_fingerprint(
    *,
    archive_source: str,
    watermark: str,
    session_dates: Sequence[str],
) -> str:
    payload = json.dumps(
        {
            "archive_source": archive_source,
            "watermark": watermark,
            "session_count": len(session_dates),
            "first_session": session_dates[0] if session_dates else None,
            "last_session": session_dates[-1] if session_dates else None,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _extract_symbol_forward_bars(
    *,
    snapshot: Mapping[str, Any],
    actionable_start_date: str,
    bars_by_sym: Mapping[str, List[Dict[str, Any]]],
    nifty_bars: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], int, bool, bool]:
    """
    Extract valid forward EOD bars >= actionable_start_date.
    Returns (valid_bars, invalid_excluded_count, duplicate_dates_detected, discontinuity_suspected).
    """
    inst_type = str(snapshot.get("instrument_type") or "").upper()
    sym = str(snapshot.get("symbol") or "").upper()
    raw_series = list(nifty_bars) if inst_type == "INDEX" else list(bars_by_sym.get(sym, []))

    valid_bars: List[Dict[str, Any]] = []
    seen_dates: set[str] = set()
    invalid_excluded = 0
    dup_detected = False
    discontinuity = False
    prev_close: Optional[float] = None

    for bar in sorted(raw_series, key=lambda b: str(b.get("date") or "")):
        b_date = str(bar.get("date") or "").strip()
        if not b_date:
            continue
        if b_date in seen_dates:
            dup_detected = True
            continue
        seen_dates.add(b_date)

        if b_date < actionable_start_date:
            c = _safe_float(bar.get("close"))
            if c is not None and c > 0:
                prev_close = c
            continue

        if inst_type == "INDEX":
            op_v = _safe_float(bar.get("open"))
            hi_v = _safe_float(bar.get("high"))
            lo_v = _safe_float(bar.get("low"))
            cl_v = _safe_float(bar.get("close"))
            bar_ok = (
                op_v is not None and hi_v is not None and lo_v is not None and cl_v is not None
                and op_v > 0 and lo_v > 0 and cl_v > 0
                and hi_v >= max(op_v, cl_v) and lo_v <= min(op_v, cl_v)
            )
        else:
            bar_ok = is_valid_ohlcv_bar(bar)
        if not bar_ok:
            invalid_excluded += 1
            continue

        op = float(bar["open"])
        cl = float(bar["close"])
        if prev_close is not None and prev_close > 0:
            jump_pct = abs((op - prev_close) / prev_close) * 100.0
            if jump_pct >= DEFAULT_DISCONTINUITY_PCT:
                discontinuity = True
        prev_close = cl
        valid_bars.append(bar)

    return valid_bars, invalid_excluded, dup_detected, discontinuity


def evaluate_snapshot_eod_outcome(
    *,
    snapshot: Mapping[str, Any],
    horizon: str,
    bars_by_sym: Mapping[str, List[Dict[str, Any]]],
    nifty_bars: Sequence[Dict[str, Any]],
    market_data_source: str,
    market_data_watermark: str,
    market_data_fingerprint: str,
    clock: IndianMarketSessionClock,
    evaluated_at_utc: Optional[str] = None,
) -> Dict[str, Any]:
    """Deterministically evaluate one immutable snapshot for a single EOD horizon."""
    hz = str(horizon or "").strip().upper()
    if hz not in SUPPORTED_EOD_HORIZONS:
        raise ValueError(f"Unsupported EOD evaluation horizon '{horizon}'. Expected one of {sorted(SUPPORTED_EOD_HORIZONS)}.")

    required_sessions = SUPPORTED_EOD_HORIZONS[hz]
    rec_id = str(snapshot.get("recommendation_id") or "")
    inst_type = str(snapshot.get("instrument_type") or "").upper()
    snap_hz = str(snapshot.get("horizon") or "").upper()
    decision = str(snapshot.get("decision") or "UNAVAILABLE").upper()
    sym = str(snapshot.get("symbol") or "").upper()
    eval_ts = evaluated_at_utc or datetime.now(timezone.utc).isoformat()

    base_meta: Dict[str, Any] = {
        "anchor_type": "ACTIONABLE_NEXT_SESSION_OPEN",
        "required_forward_sessions": required_sessions,
        "snapshot_horizon": snap_hz,
        "instrument_type": inst_type,
        "decision": decision,
        "data_as_of": snapshot.get("data_as_of"),
        "generated_at": snapshot.get("generated_at"),
        "strategy_version": snapshot.get("strategy_version"),
        "calendar_limitation_note": "Uses IndianMarketSessionClock holiday list; verify new-year circulars.",
    }

    def _make_non_evaluable(status: str, reason: str, extra_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        meta = {**base_meta, **(extra_meta or {})}
        return {
            "recommendation_id": rec_id,
            "horizon": hz,
            "evaluator_version": EVALUATOR_VERSION,
            "market_data_source": market_data_source,
            "market_data_watermark": market_data_watermark,
            "market_data_fingerprint": market_data_fingerprint,
            "evaluated_at_utc": eval_ts,
            "eligibility_status": status,
            "exclusion_reason": reason,
            "actionable_start_date": meta.get("actionable_start_date"),
            "forward_sessions_available": int(meta.get("forward_sessions_available") or 0),
            "forward_return_pct": None,
            "mfe_pct": None,
            "mae_pct": None,
            "outcome_classification": status,
            "evaluation_metadata": meta,
        }

    # 1. Intraday snapshots are never evaluated with EOD data
    if snap_hz == "INTRADAY":
        return _make_non_evaluable("NOT_EVALUABLE", "INTRADAY_RECOMMENDATION_NOT_EVALUABLE_WITH_EOD_DATA")

    # 2. Original INSUFFICIENT_HISTORY / UNAVAILABLE snapshots remain NOT_EVALUABLE
    if decision in {"INSUFFICIENT_HISTORY", "INSUFFICIENT_DATA", "UNAVAILABLE"}:
        return _make_non_evaluable("NOT_EVALUABLE", f"ORIGINAL_DECISION_{decision}")

    # 3. BUY requires persisted reference_price and entry_condition
    if inst_type == "EQUITY" and decision == "BUY":
        ref_px = _safe_float(snapshot.get("reference_price"))
        entry_cond = str(snapshot.get("entry_condition") or "").strip()
        if ref_px is None or ref_px <= 0 or not entry_cond:
            return _make_non_evaluable("NOT_EVALUABLE", "BUY_MISSING_REFERENCE_PRICE_OR_ENTRY_CONDITION")

    # 4. Compute look-ahead-bias-free actionable start date with explicit calendar confidence
    actionable_start, err_reason, cal_details = compute_actionable_start_date(
        data_as_of=snapshot.get("data_as_of"),
        generated_at=snapshot.get("generated_at"),
        clock=clock,
        return_details=True,
    )
    base_meta.update(cal_details)
    if actionable_start is None:
        if err_reason in {"CALENDAR_UNCERTAINTY", "SPECIAL_SESSION_REQUIRES_REVIEW"}:
            return _make_non_evaluable("CALENDAR_UNCERTAINTY", str(cal_details.get("uncertainty_reason") or err_reason), base_meta)
        return _make_non_evaluable("NOT_EVALUABLE", err_reason or "ACTIONABLE_DATE_UNAVAILABLE", base_meta)

    # 5. Extract forward bars
    if inst_type == "EQUITY" and sym not in bars_by_sym:
        return _make_non_evaluable(
            "NOT_EVALUABLE",
            "SYMBOL_ABSENT_FROM_ARCHIVE",
            {"actionable_start_date": actionable_start},
        )

    valid_bars, invalid_excluded, dup_detected, discontinuity = _extract_symbol_forward_bars(
        snapshot=snapshot,
        actionable_start_date=actionable_start,
        bars_by_sym=bars_by_sym,
        nifty_bars=nifty_bars,
    )
    avail_count = len(valid_bars)
    base_meta["actionable_start_date"] = actionable_start
    base_meta["forward_sessions_available"] = avail_count
    base_meta["invalid_bars_excluded"] = invalid_excluded
    base_meta["duplicate_dates_detected"] = dup_detected
    base_meta["corporate_action_or_discontinuity_suspected"] = discontinuity

    if avail_count < required_sessions:
        return _make_non_evaluable(
            "PENDING_FUTURE_SESSIONS",
            f"NEED_{required_sessions}_SESSIONS_HAVE_{avail_count}",
            base_meta,
        )

    window = valid_bars[:required_sessions]
    actionable_open = float(window[0]["open"])
    final_close = float(window[-1]["close"])
    if actionable_open <= 0 or final_close <= 0:
        return _make_non_evaluable("NOT_EVALUABLE", "INVALID_ACTIONABLE_OPEN_OR_CLOSE", base_meta)

    max_high = max(float(b["high"]) for b in window)
    min_low = min(float(b["low"]) for b in window)
    fwd_ret = round(((final_close - actionable_open) / actionable_open) * 100.0, 4)
    mfe_pct = round(((max_high - actionable_open) / actionable_open) * 100.0, 4)
    mae_pct = round(((min_low - actionable_open) / actionable_open) * 100.0, 4)

    base_meta["evaluated_window_dates"] = [str(b["date"]) for b in window]
    base_meta["actionable_open"] = actionable_open
    base_meta["final_close"] = final_close
    base_meta["window_high"] = max_high
    base_meta["window_low"] = min_low
    base_meta["metric_semantics"] = "MARKET_MOVEMENT_NOT_EXECUTED_PNL"

    # Category-specific classification (never conflate WATCH/NO_TRADE with BUY P&L)
    if decision == "WATCH":
        cls = "WATCH_MARKET_POSITIVE" if fwd_ret > 0 else ("WATCH_MARKET_NEGATIVE" if fwd_ret < 0 else "WATCH_MARKET_FLAT")
    elif decision == "NO_TRADE":
        cls = "NO_TRADE_AVOIDED_ADVERSE_MOVE" if fwd_ret < 0 else ("NO_TRADE_MISSED_POSITIVE_MOVE" if fwd_ret > 0 else "NO_TRADE_FLAT")
    elif inst_type == "INDEX" and decision == "SELL":
        orig = snapshot.get("original_payload") if isinstance(snapshot.get("original_payload"), Mapping) else {}
        sl_ref = _safe_float(orig.get("stop_loss_reference"))
        tgt_ref = _safe_float(orig.get("target_reference"))
        cls = "MARKET_WINDOW_FAVORABLE" if fwd_ret < 0 else ("MARKET_WINDOW_ADVERSE" if fwd_ret > 0 else "MARKET_WINDOW_FLAT")
        if sl_ref is not None and tgt_ref is not None:
            for b in window:
                bh = float(b["high"])
                bl = float(b["low"])
                hit_sl = bh >= sl_ref
                hit_tgt = bl <= tgt_ref
                if hit_sl and hit_tgt:
                    cls = "INTRABAR_SEQUENCE_UNKNOWN"
                    base_meta["sequence_assumption"] = "STOP_FIRST_ASSUMPTION"
                    base_meta["ambiguous_bar_date"] = b["date"]
                    break
                if hit_sl:
                    cls = "STOP_LOSS_HIT"
                    base_meta["terminal_bar_date"] = b["date"]
                    break
                if hit_tgt:
                    cls = "TARGET_REACHED"
                    base_meta["terminal_bar_date"] = b["date"]
                    break
    else:
        cls = "MARKET_WINDOW_POSITIVE" if fwd_ret > 0 else ("MARKET_WINDOW_NEGATIVE" if fwd_ret < 0 else "MARKET_WINDOW_FLAT")

    return {
        "recommendation_id": rec_id,
        "horizon": hz,
        "evaluator_version": EVALUATOR_VERSION,
        "market_data_source": market_data_source,
        "market_data_watermark": market_data_watermark,
        "market_data_fingerprint": market_data_fingerprint,
        "evaluated_at_utc": eval_ts,
        "eligibility_status": "ELIGIBLE",
        "exclusion_reason": None,
        "actionable_start_date": actionable_start,
        "forward_sessions_available": avail_count,
        "forward_return_pct": fwd_ret,
        "mfe_pct": mfe_pct,
        "mae_pct": mae_pct,
        "outcome_classification": cls,
        "evaluation_metadata": base_meta,
    }


def evaluate_journal_eod_outcomes(
    *,
    journal: RecommendationJournal,
    data_root: Path,
    archive_source: str = "candidate_34",
    horizons: Sequence[str] = ("1D", "3D", "5D", "10D"),
    batch_id: Optional[str] = None,
    clock: Optional[IndianMarketSessionClock] = None,
) -> Dict[str, Any]:
    """Evaluate all matching snapshots in RecommendationJournal against local EOD archive."""
    from backend.app.core.market_intelligence import ARCHIVE_SOURCES
    from backend.app.core.market_scanner import _find_benchmark_bars

    if archive_source not in ARCHIVE_SOURCES:
        raise ValueError(f"Unsupported archive_source: {archive_source!r}")

    ds = _load_nse_eod_dataset(Path(data_root), archive_subdir=ARCHIVE_SOURCES[archive_source])
    session_dates = list(ds.get("session_dates") or [])
    watermark = session_dates[-1] if session_dates else ""
    fp = _compute_dataset_fingerprint(
        archive_source=archive_source,
        watermark=watermark,
        session_dates=session_dates,
    )

    bars_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    for _isin, date_map in (ds.get("bars_by_isin_date") or {}).items():
        if not isinstance(date_map, Mapping):
            continue
        for _dt, bar in date_map.items():
            sym = str(bar.get("symbol") or "").upper()
            if sym:
                bars_by_sym.setdefault(sym, []).append(bar)

    _, b_map = _find_benchmark_bars(ds.get("indices_by_name_date") or {})
    nifty_bars = [b_map[d] for d in sorted(b_map.keys())]

    # Read all snapshots (paginated cleanly) without mutating snapshots
    snaps: List[Dict[str, Any]] = []
    offset = 0
    while True:
        page = journal.query_snapshots(limit=100, offset=offset)
        page_items = page.get("snapshots") or []
        if batch_id:
            page_items = [s for s in page_items if s.get("batch_id") == batch_id]
        snaps.extend(page_items)
        if not page.get("has_next"):
            break
        offset += 100

    clk = clock or IndianMarketSessionClock()
    eval_ts = datetime.now(timezone.utc).isoformat()
    evaluated_items: List[Dict[str, Any]] = []
    for snap in snaps:
        for hz in horizons:
            evaluated_items.append(
                evaluate_snapshot_eod_outcome(
                    snapshot=snap,
                    horizon=hz,
                    bars_by_sym=bars_by_sym,
                    nifty_bars=nifty_bars,
                    market_data_source="PUBLIC_NSE_EOD",
                    market_data_watermark=watermark,
                    market_data_fingerprint=fp,
                    clock=clk,
                    evaluated_at_utc=eval_ts,
                )
            )

    rec_res = journal.record_outcomes_batch(evaluated_items)
    return {
        "ok": rec_res["ok"],
        "archive_source": archive_source,
        "market_data_watermark": watermark,
        "market_data_fingerprint": fp,
        "evaluator_version": EVALUATOR_VERSION,
        "snapshots_scanned": len(snaps),
        "horizons": list(horizons),
        **rec_res,
    }


def compute_snapshot_level_coverage(
    *,
    journal: RecommendationJournal,
    batch_id: Optional[str] = None,
    data_root: Optional[Path] = None,
    archive_source: str = "candidate_34",
    horizons: Sequence[str] = ("1D", "3D", "5D", "10D"),
    clock: Optional[IndianMarketSessionClock] = None,
) -> Dict[str, Any]:
    """
    Read-only snapshot-level and horizon-level coverage across ALL snapshots in
    RecommendationJournal, reconciling stored outcomes with unevaluated snapshots.
    Never mutates the database.
    """
    from backend.app.core.market_intelligence import ARCHIVE_SOURCES
    from backend.app.core.market_scanner import _find_benchmark_bars

    clk = clock or IndianMarketSessionClock()
    bars_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    nifty_bars: List[Dict[str, Any]] = []
    watermark = ""
    fp = ""

    if data_root is not None and archive_source in ARCHIVE_SOURCES:
        ds = _load_nse_eod_dataset(Path(data_root), archive_subdir=ARCHIVE_SOURCES[archive_source])
        session_dates = list(ds.get("session_dates") or [])
        watermark = session_dates[-1] if session_dates else ""
        fp = _compute_dataset_fingerprint(archive_source=archive_source, watermark=watermark, session_dates=session_dates)
        for _isin, date_map in (ds.get("bars_by_isin_date") or {}).items():
            if not isinstance(date_map, Mapping):
                continue
            for _dt, bar in date_map.items():
                sym = str(bar.get("symbol") or "").upper()
                if sym:
                    bars_by_sym.setdefault(sym, []).append(bar)
        _, b_map = _find_benchmark_bars(ds.get("indices_by_name_date") or {})
        nifty_bars = [b_map[d] for d in sorted(b_map.keys())]

    # Efficient bulk read (paginated cleanly at 100 per page)
    snaps: List[Dict[str, Any]] = []
    offset = 0
    while True:
        page = journal.query_snapshots(limit=100, offset=offset)
        items = page.get("snapshots") or []
        if batch_id:
            items = [s for s in items if s.get("batch_id") == batch_id]
        snaps.extend(items)
        if not page.get("has_next"):
            break
        offset += 100

    # Bulk read latest stored outcome per (recommendation_id, horizon)
    stored_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    total_attempts = 0
    off_o = 0
    while True:
        opage = journal.query_outcomes(batch_id=batch_id, latest_revision_only=False, limit=100, offset=off_o)
        if off_o == 0:
            total_attempts = int(opage.get("total") or 0)
        for o in opage.get("outcomes") or []:
            key = (str(o["recommendation_id"]), str(o["horizon"]).upper())
            prev = stored_map.get(key)
            if prev is None or int(o.get("evaluation_revision") or 0) > int(prev.get("evaluation_revision") or 0):
                stored_map[key] = o
        if not opage.get("has_next"):
            break
        off_o += 100

    snapshot_state_counts: Dict[str, int] = {
        "EVALUATED": 0,
        "PARTIALLY_EVALUATED": 0,
        "ELIGIBLE": 0,
        "PENDING_FUTURE_SESSIONS": 0,
        "CALENDAR_UNCERTAINTY": 0,
        "NOT_EVALUABLE": 0,
        "EXCLUDED": 0,
        "EVALUATION_ERROR": 0,
    }
    horizon_coverage: Dict[str, Dict[str, int]] = {
        hz: {
            "total_applicable_snapshots": 0,
            "evaluated": 0,
            "eligible": 0,
            "pending_future_sessions": 0,
            "calendar_uncertain": 0,
            "not_evaluable": 0,
            "excluded": 0,
            "evaluation_error": 0,
        }
        for hz in horizons
    }
    by_category: Dict[str, Dict[str, int]] = {}
    calendar_uncertain_snaps = 0
    eval_error_snaps = 0

    for snap in snaps:
        rec_id = str(snap["recommendation_id"])
        cat = f"{snap.get('instrument_type')}_{snap.get('decision')}"
        by_category.setdefault(cat, {})
        hz_states: List[str] = []

        for hz in horizons:
            hc = horizon_coverage[hz]
            hc["total_applicable_snapshots"] += 1
            stored = stored_map.get((rec_id, hz))
            if stored is not None:
                st = str(stored.get("eligibility_status") or "NOT_EVALUABLE").upper()
                if st == "ELIGIBLE":
                    hz_states.append("EVALUATED")
                    hc["evaluated"] += 1
                elif st == "PENDING_FUTURE_SESSIONS":
                    hz_states.append("PENDING_FUTURE_SESSIONS")
                    hc["pending_future_sessions"] += 1
                elif st == "CALENDAR_UNCERTAINTY":
                    hz_states.append("CALENDAR_UNCERTAINTY")
                    hc["calendar_uncertain"] += 1
                elif st == "EXCLUDED":
                    hz_states.append("EXCLUDED")
                    hc["excluded"] += 1
                elif st == "EVALUATION_ERROR":
                    hz_states.append("EVALUATION_ERROR")
                    hc["evaluation_error"] += 1
                else:
                    hz_states.append("NOT_EVALUABLE")
                    hc["not_evaluable"] += 1
            else:
                if data_root is not None:
                    res = evaluate_snapshot_eod_outcome(
                        snapshot=snap,
                        horizon=hz,
                        bars_by_sym=bars_by_sym,
                        nifty_bars=nifty_bars,
                        market_data_source="PUBLIC_NSE_EOD",
                        market_data_watermark=watermark,
                        market_data_fingerprint=fp,
                        clock=clk,
                    )
                    st = str(res["eligibility_status"]).upper()
                else:
                    snap_hz = str(snap.get("horizon") or "").upper()
                    dec = str(snap.get("decision") or "UNAVAILABLE").upper()
                    inst = str(snap.get("instrument_type") or "").upper()
                    if snap_hz == "INTRADAY" or dec in {"INSUFFICIENT_HISTORY", "INSUFFICIENT_DATA", "UNAVAILABLE"}:
                        st = "NOT_EVALUABLE"
                    elif inst == "EQUITY" and dec == "BUY" and (
                        _safe_float(snap.get("reference_price")) is None or not str(snap.get("entry_condition") or "").strip()
                    ):
                        st = "NOT_EVALUABLE"
                    else:
                        asd, err_r, _ = compute_actionable_start_date(
                            data_as_of=snap.get("data_as_of"),
                            generated_at=snap.get("generated_at"),
                            clock=clk,
                            return_details=True,
                        )
                        if asd is None:
                            st = "CALENDAR_UNCERTAINTY" if err_r in {"CALENDAR_UNCERTAINTY", "SPECIAL_SESSION_REQUIRES_REVIEW"} else "NOT_EVALUABLE"
                        else:
                            st = "PENDING_FUTURE_SESSIONS"
                if st == "ELIGIBLE":
                    hz_states.append("ELIGIBLE")
                    hc["eligible"] += 1
                elif st == "PENDING_FUTURE_SESSIONS":
                    hz_states.append("PENDING_FUTURE_SESSIONS")
                    hc["pending_future_sessions"] += 1
                elif st == "CALENDAR_UNCERTAINTY":
                    hz_states.append("CALENDAR_UNCERTAINTY")
                    hc["calendar_uncertain"] += 1
                elif st == "EXCLUDED":
                    hz_states.append("EXCLUDED")
                    hc["excluded"] += 1
                else:
                    hz_states.append("NOT_EVALUABLE")
                    hc["not_evaluable"] += 1

        # Deterministic snapshot-level precedence (avoids double-counting)
        if all(s == "EXCLUDED" for s in hz_states):
            snap_state = "EXCLUDED"
        elif all(s == "NOT_EVALUABLE" for s in hz_states):
            snap_state = "NOT_EVALUABLE"
        elif any(s == "EVALUATION_ERROR" for s in hz_states):
            snap_state = "EVALUATION_ERROR"
            eval_error_snaps += 1
        else:
            applicable = [s for s in hz_states if s not in {"EXCLUDED", "NOT_EVALUABLE"}]
            has_eval = any(s == "EVALUATED" for s in applicable)
            if applicable and all(s == "EVALUATED" for s in applicable):
                snap_state = "EVALUATED"
            elif has_eval:
                snap_state = "PARTIALLY_EVALUATED"
            elif any(s == "CALENDAR_UNCERTAINTY" for s in applicable):
                snap_state = "CALENDAR_UNCERTAINTY"
                calendar_uncertain_snaps += 1
            elif any(s == "ELIGIBLE" for s in applicable):
                snap_state = "ELIGIBLE"
            else:
                snap_state = "PENDING_FUTURE_SESSIONS"

        snapshot_state_counts[snap_state] = snapshot_state_counts.get(snap_state, 0) + 1
        by_category[cat][snap_state] = by_category[cat].get(snap_state, 0) + 1

    return {
        "schema_version": journal.get_schema_version(),
        "coverage_mode": "SNAPSHOT_AND_OUTCOME_RECONCILED",
        "batch_id": batch_id,
        "archive_source": archive_source if data_root is not None else None,
        "market_data_watermark": watermark or None,
        "calendar_source": clk.CALENDAR_SOURCE,
        "calendar_effective_range": clk.CALENDAR_EFFECTIVE_RANGE,
        "calendar_provenance": clk.CALENDAR_PROVENANCE,
        "total_snapshots": len(snaps),
        "total_evaluation_attempts": total_attempts,
        "snapshot_state_counts": snapshot_state_counts,
        "horizon_coverage": horizon_coverage,
        "by_category": by_category,
        "evaluated_count": snapshot_state_counts["EVALUATED"],
        "partially_evaluated_count": snapshot_state_counts["PARTIALLY_EVALUATED"],
        "eligible_count": snapshot_state_counts["ELIGIBLE"],
        "pending_future_sessions_count": snapshot_state_counts["PENDING_FUTURE_SESSIONS"],
        "calendar_uncertainty_count": calendar_uncertain_snaps,
        "not_evaluable_count": snapshot_state_counts["NOT_EVALUABLE"],
        "excluded_count": snapshot_state_counts["EXCLUDED"],
        "evaluation_error_count": eval_error_snaps,
    }
