"""
TradeLens AI - Historical & Intraday OHLCV Chart Data Foundation + Study Engine.

Provides:
- Canonical OHLCV bar schema with explicit provenance & completeness metadata.
- Accurate NSE exchange-session-aligned aggregation across 1m, 5m, 15m, 30m, 1h, 1d.
- Persistent atomic storage for WebSocket V2 intraday 1m bars & fetched broker history
  so restarts preserve intraday chart continuity without faking missing intervals.
- Reusable technical & price-structure study computations (EMA 9/20/50/200, SMA, VWAP,
  RSI 14, MACD 12/26/9, ATR 14, Bollinger Bands, Prior Day High/Low, Pivots, Opening Range)
  strictly labeled with warm-up & data-completeness status.
- Never mutates live health freshness from historical/persisted reads.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, asdict
from datetime import datetime, date, time, timedelta
import json
import math
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from backend.app.core.technicals import (
    calculate_ema,
    calculate_macd,
    calculate_rsi,
    calculate_sma,
    get_rsi_warmup_status,
)
from backend.app.data.candle_store import Timeframe, determine_candle_closure
from backend.app.data.fno_tokens import FNO_TOKEN_MAP
from backend.app.data.historical_spot_store import (
    HistoricalSpotStore,
    INDEX_SYMBOL_ALIASES,
    VolumeSemantics,
)
from backend.app.data.session_clock import IndianMarketSessionClock, IST_ZONE


SUPPORTED_CHART_TIMEFRAMES: Tuple[str, ...] = ("1m", "5m", "15m", "30m", "1h", "1d")

_TIMEFRAME_ALIASES: Dict[str, str] = {
    "1m": "1m",
    "1min": "1m",
    "ONE_MINUTE": "1m",
    "5m": "5m",
    "5min": "5m",
    "FIVE_MINUTE": "5m",
    "15m": "15m",
    "15min": "15m",
    "FIFTEEN_MINUTE": "15m",
    "30m": "30m",
    "30min": "30m",
    "THIRTY_MINUTE": "30m",
    "1h": "1h",
    "60m": "1h",
    "ONE_HOUR": "1h",
    "1d": "1d",
    "1D": "1d",
    "D": "1d",
    "ONE_DAY": "1d",
}

_TIMEFRAME_MINUTES: Dict[str, int] = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "1d": 375,
}

_NSE_SESSION_OPEN = time(9, 15, 0)
_NSE_SESSION_CLOSE = time(15, 30, 0)


def normalize_chart_timeframe(timeframe: Optional[str]) -> str:
    raw = (timeframe or "5m").strip()
    mapped = _TIMEFRAME_ALIASES.get(raw) or _TIMEFRAME_ALIASES.get(raw.lower())
    if mapped not in SUPPORTED_CHART_TIMEFRAMES:
        raise ValueError(
            f"Unsupported chart timeframe '{timeframe}'. Supported: {', '.join(SUPPORTED_CHART_TIMEFRAMES)}"
        )
    return mapped


def normalize_chart_symbol(symbol: Optional[str]) -> str:
    raw = (symbol or "NIFTY 50").strip().upper()
    if raw in INDEX_SYMBOL_ALIASES:
        return "NIFTY 50"
    if raw in ("BANK NIFTY", "NIFTY BANK", "NSE:BANKNIFTY"):
        return "BANKNIFTY"
    if raw in ("FIN NIFTY", "NIFTY FIN SERVICE", "FINNIFTY"):
        return "FINNIFTY"
    return raw


@dataclass(frozen=True)
class OHLCVBar:
    """Canonical OHLCV bar with strict provenance and completeness status."""

    timestamp: str
    end_time: str
    open: float
    high: float
    low: float
    close: float
    volume: Optional[int]
    instrument_identity: str
    exchange: str
    timeframe: str
    data_source: str
    session_date: str
    data_completeness_status: str  # COMPLETE | INCOMPLETE | DEVELOPING | UNAVAILABLE
    is_closed: bool = True
    is_session_open: bool = False
    is_session_close: bool = False
    expected_bars_in_bucket: int = 1
    observed_bars_in_bucket: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.tmp.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _parse_ist_dt(ts_val: Any) -> datetime:
    if isinstance(ts_val, datetime):
        return IndianMarketSessionClock.to_ist(ts_val)
    text = str(ts_val).strip()
    if "T" in text:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    else:
        fmt = "%Y-%m-%d %H:%M:%S" if len(text) >= 19 else "%Y-%m-%d %H:%M"
        dt = datetime.strptime(text[:19] if len(text) >= 19 else text[:16], fmt)
    return IndianMarketSessionClock.to_ist(dt)


def get_nse_bucket_bounds(dt_ist: datetime, timeframe: str) -> Tuple[datetime, datetime, int]:
    """
    Compute exact NSE session-aligned bucket bounds (09:15–15:30 IST) and
    expected 1-minute bar count within that bucket.
    """
    tf = normalize_chart_timeframe(timeframe)
    local = IndianMarketSessionClock.to_ist(dt_ist)
    s_date = local.date()
    session_open_dt = datetime.combine(s_date, _NSE_SESSION_OPEN, tzinfo=IST_ZONE)
    session_close_dt = datetime.combine(s_date, _NSE_SESSION_CLOSE, tzinfo=IST_ZONE)

    if tf == "1d":
        return session_open_dt, session_close_dt, 375

    minutes = _TIMEFRAME_MINUTES[tf]
    if local < session_open_dt:
        start_dt = local.replace(second=0, microsecond=0)
        end_dt = start_dt + timedelta(minutes=minutes)
        return start_dt, end_dt, minutes

    elapsed_mins = int((local - session_open_dt).total_seconds() // 60)
    bucket_idx = max(0, elapsed_mins // minutes)
    start_dt = session_open_dt + timedelta(minutes=bucket_idx * minutes)
    raw_end = start_dt + timedelta(minutes=minutes)
    capped_end = min(raw_end, session_close_dt) if start_dt < session_close_dt else raw_end
    expected_1m = max(1, int((capped_end - start_dt).total_seconds() // 60))
    return start_dt, raw_end, expected_1m


def aggregate_ohlcv_bars(
    source_bars: Sequence[OHLCVBar],
    target_timeframe: str,
    *,
    is_index: bool = False,
    now_ist: Optional[datetime] = None,
) -> List[OHLCVBar]:
    """
    Deterministically aggregate chronologically ordered source bars into the target
    NSE-session-aligned timeframe without manufacturing missing bars or volumes.
    """
    tf = normalize_chart_timeframe(target_timeframe)
    if not source_bars:
        return []

    # Sort and deduplicate exact timestamps while keeping latest observation per bucket key
    dedup: Dict[str, OHLCVBar] = {}
    for bar in sorted(source_bars, key=lambda b: b.timestamp):
        if bar.high < max(bar.open, bar.close) or bar.low > min(bar.open, bar.close):
            continue
        dedup[bar.timestamp] = bar
    ordered = [dedup[k] for k in sorted(dedup.keys())]
    if not ordered:
        return []

    if tf == "1m":
        out_1m: List[OHLCVBar] = []
        session_indices: Dict[str, List[int]] = defaultdict(list)
        for idx, b in enumerate(ordered):
            dt_ist = _parse_ist_dt(b.timestamp)
            start_dt, end_dt, _ = get_nse_bucket_bounds(dt_ist, "1m")
            is_open_bar = dt_ist.time() == _NSE_SESSION_OPEN
            out_1m.append(
                OHLCVBar(
                    timestamp=start_dt.isoformat(),
                    end_time=end_dt.isoformat(),
                    open=round(float(b.open), 4),
                    high=round(float(b.high), 4),
                    low=round(float(b.low), 4),
                    close=round(float(b.close), 4),
                    volume=None if is_index else int(b.volume or 0),
                    instrument_identity=b.instrument_identity,
                    exchange=b.exchange,
                    timeframe="1m",
                    data_source=b.data_source,
                    session_date=b.session_date,
                    data_completeness_status=b.data_completeness_status,
                    is_closed=b.is_closed,
                    is_session_open=is_open_bar,
                    is_session_close=False,
                    expected_bars_in_bucket=1,
                    observed_bars_in_bucket=1,
                )
            )
            session_indices[b.session_date].append(idx)
        for s_date, idxs in session_indices.items():
            last_i = idxs[-1]
            last_b = out_1m[last_i]
            if last_b.is_closed and _parse_ist_dt(last_b.end_time).time() >= _NSE_SESSION_CLOSE:
                out_1m[last_i] = OHLCVBar(**{**asdict(last_b), "is_session_close": True})
        return out_1m

    buckets: Dict[Tuple[str, str], List[OHLCVBar]] = defaultdict(list)
    bucket_meta: Dict[Tuple[str, str], Tuple[datetime, datetime, int]] = {}

    for b in ordered:
        dt_ist = _parse_ist_dt(b.timestamp)
        start_dt, end_dt, expected_1m = get_nse_bucket_bounds(dt_ist, tf)
        # Convert expected_1m into expected source bars relative to source bar timeframe
        src_mins = _TIMEFRAME_MINUTES.get(b.timeframe, 1)
        expected_src = max(1, math.ceil(expected_1m / max(1, src_mins)))
        key = (b.session_date, start_dt.isoformat())
        buckets[key].append(b)
        if key not in bucket_meta:
            bucket_meta[key] = (start_dt, end_dt, expected_src)

    curr_ist = IndianMarketSessionClock.to_ist(now_ist or IndianMarketSessionClock.now_ist())
    aggregated: List[OHLCVBar] = []
    session_idxs: Dict[str, List[int]] = defaultdict(list)

    for key in sorted(buckets.keys()):
        s_date, _ = key
        grp = sorted(buckets[key], key=lambda item: item.timestamp)
        start_dt, end_dt, expected_src = bucket_meta[key]
        observed = sum(max(1, item.observed_bars_in_bucket) if item.timeframe == grp[0].timeframe else 1 for item in grp)
        src_tf_mins = _TIMEFRAME_MINUTES.get(grp[0].timeframe, 1)
        tgt_mins = _TIMEFRAME_MINUTES[tf]
        # Recompute observed normalized against target source resolution
        if src_tf_mins == 1:
            observed_count = len(grp)
        else:
            observed_count = sum(item.observed_bars_in_bucket for item in grp)
            expected_src = _TIMEFRAME_MINUTES[tf] if tf != "1d" else 375
            if tf in ("30m", "1h", "1d"):
                _, _, exp_1m = get_nse_bucket_bounds(start_dt, tf)
                expected_src = max(1, math.ceil(exp_1m / max(1, src_tf_mins))) if src_tf_mins == 1 else exp_1m

        all_closed = all(item.is_closed for item in grp) and (
            curr_ist >= end_dt or (curr_ist.date() > start_dt.date()) or (curr_ist.date() == start_dt.date() and curr_ist.time() >= _NSE_SESSION_CLOSE)
        )
        # Preserve original expected count accurately when aggregating 1m bars
        if src_tf_mins == 1:
            exp_expected = get_nse_bucket_bounds(start_dt, tf)[2]
            obs_effective = len(grp)
        else:
            exp_expected = max(1, get_nse_bucket_bounds(start_dt, tf)[2] // max(1, src_tf_mins))
            obs_effective = len(grp)

        any_incomplete = any(item.data_completeness_status == "INCOMPLETE" for item in grp)
        if not all_closed:
            completeness = "DEVELOPING"
        elif any_incomplete or obs_effective < exp_expected:
            completeness = "INCOMPLETE"
        else:
            completeness = "COMPLETE"

        distinct_sources = []
        for item in grp:
            if item.data_source not in distinct_sources:
                distinct_sources.append(item.data_source)
        combined_source = distinct_sources[0] if len(distinct_sources) == 1 else "+".join(distinct_sources)

        vol_val: Optional[int]
        if is_index:
            vol_val = None
        else:
            vol_val = sum(int(item.volume or 0) for item in grp)

        idx = len(aggregated)
        aggregated.append(
            OHLCVBar(
                timestamp=start_dt.isoformat(),
                end_time=end_dt.isoformat(),
                open=round(float(grp[0].open), 4),
                high=round(max(float(item.high) for item in grp), 4),
                low=round(min(float(item.low) for item in grp), 4),
                close=round(float(grp[-1].close), 4),
                volume=vol_val,
                instrument_identity=grp[0].instrument_identity,
                exchange=grp[0].exchange,
                timeframe=tf,
                data_source=combined_source,
                session_date=s_date,
                data_completeness_status=completeness,
                is_closed=all_closed,
                is_session_open=(start_dt.time() == _NSE_SESSION_OPEN),
                is_session_close=False,
                expected_bars_in_bucket=exp_expected,
                observed_bars_in_bucket=obs_effective,
            )
        )
        session_idxs[s_date].append(idx)

    for s_date, idxs in session_idxs.items():
        if not idxs:
            continue
        last_i = idxs[-1]
        last_b = aggregated[last_i]
        if last_b.is_closed and _parse_ist_dt(last_b.end_time).time() >= _NSE_SESSION_CLOSE:
            aggregated[last_i] = OHLCVBar(**{**asdict(last_b), "is_session_close": True})

    return aggregated


def _calculate_atr_series(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> List[Optional[float]]:
    n = len(closes)
    if n < 2:
        return [None] * n
    trs: List[Optional[float]] = [None]
    for i in range(1, n):
        trs.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    if n <= period:
        return [None] * n
    out: List[Optional[float]] = [None] * period
    first_atr = sum(v for v in trs[1 : period + 1] if v is not None) / float(period)
    out.append(round(first_atr, 2))
    atr = first_atr
    for i in range(period + 1, n):
        tr_val = trs[i]
        assert tr_val is not None
        atr = (atr * (period - 1) + tr_val) / float(period)
        out.append(round(atr, 2))
    return out


def _calculate_bollinger_series(
    closes: Sequence[float], period: int = 20, num_std: float = 2.0
) -> Dict[str, Any]:
    n = len(closes)
    sma = calculate_sma(list(closes), period, round_output=False)
    upper: List[Optional[float]] = [None] * n
    middle: List[Optional[float]] = [None] * n
    lower: List[Optional[float]] = [None] * n
    if n >= period:
        for i in range(period - 1, n):
            mid = sma[i]
            if mid is None:
                continue
            window = closes[i - period + 1 : i + 1]
            var = sum((p - mid) ** 2 for p in window) / float(period)
            sd = math.sqrt(var)
            middle[i] = round(mid, 2)
            upper[i] = round(mid + num_std * sd, 2)
            lower[i] = round(mid - num_std * sd, 2)
    return {
        "period": period,
        "num_std": num_std,
        "bars_available": n,
        "warmup_complete": n >= period,
        "middle": middle,
        "upper": upper,
        "lower": lower,
    }


def _calculate_macd_series(
    bars: Sequence[OHLCVBar], fast: int = 12, slow: int = 26, signal: int = 9
) -> Dict[str, Any]:
    closes = [b.close for b in bars]
    n = len(closes)
    ema_fast = calculate_ema(closes, fast, round_output=False)
    ema_slow = calculate_ema(closes, slow, round_output=False)

    macd_raw: List[Optional[float]] = [
        (f - s) if (f is not None and s is not None) else None for f, s in zip(ema_fast, ema_slow)
    ]
    valid_macd = [v for v in macd_raw if v is not None]
    if len(valid_macd) >= signal:
        sig_raw = calculate_ema(valid_macd, signal, round_output=False)
        lead = len(macd_raw) - len(valid_macd)
        signal_raw = [None] * lead + sig_raw
    else:
        signal_raw = [None] * n

    hist_raw = [
        (m - s) if (m is not None and s is not None) else None for m, s in zip(macd_raw, signal_raw)
    ]
    candles_meta = [{"is_closed": b.is_closed, "timestamp": b.timestamp} for b in bars]
    summary = calculate_macd(closes, fast=fast, slow=slow, signal=signal, candles_metadata=candles_meta)
    min_req = slow + signal - 1
    return {
        "fast": fast,
        "slow": slow,
        "signal": signal,
        "bars_available": n,
        "min_required": min_req,
        "warmup_complete": n >= min_req,
        "status": "WARMUP_COMPLETE" if n >= min_req else "INSUFFICIENT_DATA",
        "macd_line": [round(v, 2) if v is not None else None for v in macd_raw],
        "signal_line": [round(v, 2) if v is not None else None for v in signal_raw],
        "histogram": [round(v, 2) if v is not None else None for v in hist_raw],
        "crossover_status": summary["crossover_status"],
        "last_bar_is_closed": summary["last_bar_is_closed"],
    }


def _calculate_session_vwap_series(
    bars: Sequence[OHLCVBar], is_index: bool = False
) -> Dict[str, Any]:
    n = len(bars)
    if n == 0:
        return {"status": "UNAVAILABLE_NO_DATA", "series": [None] * 0}
    has_vol = (not is_index) and any((b.volume or 0) > 0 for b in bars)
    if not has_vol:
        return {
            "status": "UNAVAILABLE_NO_VOLUME",
            "series": [None] * n,
            "reason": "Volume is unavailable or not applicable for spot index.",
        }

    series: List[Optional[float]] = []
    curr_session: Optional[str] = None
    cum_pv = 0.0
    cum_vol = 0
    for b in bars:
        if b.session_date != curr_session:
            curr_session = b.session_date
            cum_pv = 0.0
            cum_vol = 0
        vol = int(b.volume or 0)
        if vol > 0:
            tp = (b.high + b.low + b.close) / 3.0
            cum_pv += tp * vol
            cum_vol += vol
        series.append(round(cum_pv / cum_vol, 2) if cum_vol > 0 else None)
    return {
        "status": "VALID_SESSION_VWAP",
        "series": series,
        "reason": None,
    }


def compute_chart_studies(
    bars: Sequence[OHLCVBar],
    *,
    is_index: bool = False,
) -> Dict[str, Any]:
    """
    Calculate verified technical & structural studies from chronologically ordered OHLCV bars.
    Reuses canonical math in `backend.app.core.technicals` and labels warm-up limits explicitly.
    """
    ordered = sorted(bars, key=lambda b: b.timestamp)
    n = len(ordered)
    closes = [b.close for b in ordered]
    highs = [b.high for b in ordered]
    lows = [b.low for b in ordered]

    ema_series: Dict[str, Any] = {}
    for p in (9, 20, 50, 200):
        vals = calculate_ema(closes, p, round_output=True) if n >= p else [None] * n
        ema_series[str(p)] = {
            "period": p,
            "bars_available": n,
            "warmup_complete": n >= p,
            "status": "WARMUP_COMPLETE" if n >= p else "INSUFFICIENT_DATA",
            "series": vals,
        }

    sma_series: Dict[str, Any] = {}
    for p in (20, 50):
        vals = calculate_sma(closes, p, round_output=True) if n >= p else [None] * n
        sma_series[str(p)] = {
            "period": p,
            "bars_available": n,
            "warmup_complete": n >= p,
            "status": "WARMUP_COMPLETE" if n >= p else "INSUFFICIENT_DATA",
            "series": vals,
        }

    rsi_vals = calculate_rsi(closes, 14)
    rsi_meta = get_rsi_warmup_status(n, 14)

    # Structural Levels (Prior Completed Day, Prior Week, Floor Pivots, Latest 15m Opening Range)
    sessions_grouped: Dict[str, List[OHLCVBar]] = defaultdict(list)
    for b in ordered:
        sessions_grouped[b.session_date].append(b)
    sorted_dates = sorted(sessions_grouped.keys())

    prev_day_levels: Dict[str, Any] = {"available": False}
    pivots: Dict[str, Any] = {"available": False}
    opening_range: Dict[str, Any] = {"available": False}

    if len(sorted_dates) >= 2:
        prev_d = sorted_dates[-2]
        prev_bars = sessions_grouped[prev_d]
        pdh = round(max(b.high for b in prev_bars), 2)
        pdl = round(min(b.low for b in prev_bars), 2)
        pdc = round(prev_bars[-1].close, 2)
        prev_day_levels = {
            "available": True,
            "session_date": prev_d,
            "high": pdh,
            "low": pdl,
            "close": pdc,
        }
        pp = round((pdh + pdl + pdc) / 3.0, 2)
        pivots = {
            "available": True,
            "session_date": prev_d,
            "pp": pp,
            "r1": round(2.0 * pp - pdl, 2),
            "s1": round(2.0 * pp - pdh, 2),
            "r2": round(pp + (pdh - pdl), 2),
            "s2": round(pp - (pdh - pdl), 2),
        }

    if sorted_dates:
        latest_d = sorted_dates[-1]
        latest_bars = sessions_grouped[latest_d]
        or_cutoff = datetime.combine(datetime.strptime(latest_d, "%Y-%m-%d").date(), time(9, 30, 0), tzinfo=IST_ZONE)
        or_bars = [b for b in latest_bars if _parse_ist_dt(b.timestamp) < or_cutoff]
        if or_bars:
            opening_range = {
                "available": True,
                "session_date": latest_d,
                "window": "09:15-09:30 IST",
                "high": round(max(b.high for b in or_bars), 2),
                "low": round(min(b.low for b in or_bars), 2),
            }

    return {
        "bars_count": n,
        "ema": ema_series,
        "sma": sma_series,
        "vwap": _calculate_session_vwap_series(ordered, is_index=is_index),
        "rsi": {
            "period": 14,
            "series": rsi_vals,
            **rsi_meta,
        },
        "macd": _calculate_macd_series(ordered),
        "atr_14": {
            "period": 14,
            "bars_available": n,
            "warmup_complete": n >= 15,
            "series": _calculate_atr_series(highs, lows, closes, 14),
        },
        "bollinger_20": _calculate_bollinger_series(closes, 20, 2.0),
        "structure_levels": {
            "previous_day": prev_day_levels,
            "pivots": pivots,
            "opening_range": opening_range,
        },
    }


class ChartOHLCVService:
    """
    Unified Chart Data & Persistence Manager bridging:
    1. Verified offline HistoricalSpotStore (local NIFTY 1m partitions).
    2. Persistent intraday WebSocket V2 1m bar builder across restarts.
    3. Cached/fetched Angel One historical candles (when authenticated on Home Mac).
    Strictly preserves provenance and never fakes live freshness.
    """

    def __init__(
        self,
        *,
        state_dir: Path | str,
        historical_store: Optional[HistoricalSpotStore] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.chart_cache_dir = self.state_dir / "chart_candles"
        self.chart_cache_dir.mkdir(parents=True, exist_ok=True)
        self.historical_store = historical_store or HistoricalSpotStore()
        self._session_clock = IndianMarketSessionClock()
        self._clock = clock or self._session_clock.now_ist
        self._lock = threading.RLock()
        # In-memory WebSocket V2 1m bars keyed by symbol -> (session_date, bar_start_iso) -> OHLCVBar
        self._ws_intraday_1m: Dict[str, Dict[str, OHLCVBar]] = defaultdict(dict)
        self._ws_last_cum_vol: Dict[Tuple[str, str], int] = {}
        self._load_persisted_ws_bars()

    def _ws_file_path(self, symbol: str) -> Path:
        safe = symbol.replace("/", "_").replace(" ", "_")
        return self.chart_cache_dir / f"ws_intraday_1m_{safe}.json"

    def _broker_hist_file_path(self, symbol: str, timeframe: str) -> Path:
        safe = symbol.replace("/", "_").replace(" ", "_")
        return self.chart_cache_dir / f"broker_hist_{safe}_{timeframe}.json"

    def _load_persisted_ws_bars(self) -> None:
        for fpath in self.chart_cache_dir.glob("ws_intraday_1m_*.json"):
            try:
                raw = json.loads(fpath.read_text(encoding="utf-8"))
                if not isinstance(raw, list):
                    continue
                for row in raw:
                    if not isinstance(row, dict):
                        continue
                    sym = str(row.get("instrument_identity") or "")
                    ts = str(row.get("timestamp") or "")
                    if sym and ts:
                        row_clean = {**row, "data_source": "PERSISTED_WS_V2", "is_closed": True}
                        self._ws_intraday_1m[sym][ts] = OHLCVBar(**row_clean)
            except Exception:
                continue

    def _persist_ws_bars_for_symbol(self, symbol: str) -> None:
        bars_map = self._ws_intraday_1m.get(symbol, {})
        rows = [
            b.to_dict()
            for b in sorted(bars_map.values(), key=lambda x: x.timestamp)
        ]
        # Keep bounded last 2,500 1m bars (~6.5 trading days) cleanly
        _atomic_write_json(self._ws_file_path(symbol), rows[-2500:])

    def record_ws_packet(
        self,
        *,
        symbol: str,
        ltp: float,
        exchange_dt_utc: Optional[datetime],
        volume: Optional[int] = None,
        is_index: bool = False,
        exchange: str = "NSE",
    ) -> Optional[OHLCVBar]:
        """
        Fold a verified WebSocket V2 binary tick into an exchange-session-aligned 1m bar.
        Persists closed bars safely without fabricating missing intervals.
        """
        if exchange_dt_utc is None or ltp is None or float(ltp) <= 0:
            return None
        exch_ist = IndianMarketSessionClock.to_ist(exchange_dt_utc)
        if not self._session_clock.is_market_open(exch_ist):
            # Reject out-of-session ticks from constructing bogus intraday candles
            return None

        norm_sym = normalize_chart_symbol(symbol)
        start_dt, end_dt, _ = get_nse_bucket_bounds(exch_ist, "1m")
        s_date = start_dt.date().isoformat()
        ts_key = start_dt.isoformat()
        px = round(float(ltp), 4)

        with self._lock:
            vol_delta: Optional[int] = None
            if not is_index and volume is not None and int(volume) >= 0:
                curr_cum = int(volume)
                prev_cum = self._ws_last_cum_vol.get((norm_sym, s_date))
                vol_delta = 0 if prev_cum is None else max(0, curr_cum - prev_cum)
                self._ws_last_cum_vol[(norm_sym, s_date)] = curr_cum

            sym_bars = self._ws_intraday_1m[norm_sym]
            # Close earlier 1m bars belonging to previous minutes
            newly_closed = False
            for old_ts, old_bar in list(sym_bars.items()):
                if old_ts < ts_key and not old_bar.is_closed:
                    sym_bars[old_ts] = OHLCVBar(
                        **{
                            **old_bar.to_dict(),
                            "is_closed": True,
                            "data_completeness_status": "COMPLETE",
                        }
                    )
                    newly_closed = True

            existing = sym_bars.get(ts_key)
            if existing is None:
                bar = OHLCVBar(
                    timestamp=ts_key,
                    end_time=end_dt.isoformat(),
                    open=px,
                    high=px,
                    low=px,
                    close=px,
                    volume=None if is_index else (vol_delta or 0),
                    instrument_identity=norm_sym,
                    exchange=exchange,
                    timeframe="1m",
                    data_source="WEBSOCKET_V2_LIVE",
                    session_date=s_date,
                    data_completeness_status="DEVELOPING",
                    is_closed=False,
                    is_session_open=(start_dt.time() == _NSE_SESSION_OPEN),
                    is_session_close=False,
                    expected_bars_in_bucket=1,
                    observed_bars_in_bucket=1,
                )
            else:
                new_vol = None if is_index else (int(existing.volume or 0) + int(vol_delta or 0))
                bar = OHLCVBar(
                    **{
                        **existing.to_dict(),
                        "high": round(max(existing.high, px), 4),
                        "low": round(min(existing.low, px), 4),
                        "close": px,
                        "volume": new_vol,
                    }
                )
            sym_bars[ts_key] = bar
            if newly_closed or len(sym_bars) == 1:
                self._persist_ws_bars_for_symbol(norm_sym)
            return bar

    def flush_all(self) -> None:
        """Persist buffered intraday WS bars on clean shutdown."""
        with self._lock:
            for sym in list(self._ws_intraday_1m.keys()):
                self._persist_ws_bars_for_symbol(sym)

    def store_broker_historical_candles(
        self,
        *,
        symbol: str,
        timeframe: str,
        raw_candles: Sequence[Dict[str, Any]],
        is_index: bool = False,
        exchange: str = "NSE",
    ) -> List[OHLCVBar]:
        """Validate, normalize, and persist broker historical OHLCV candles with full provenance."""
        tf = normalize_chart_timeframe(timeframe)
        norm_sym = normalize_chart_symbol(symbol)
        now_ist = IndianMarketSessionClock.to_ist(self._clock())
        bars: List[OHLCVBar] = []
        for c in raw_candles:
            try:
                dt_ist = _parse_ist_dt(c.get("start_time") or c.get("timestamp"))
                start_dt, end_dt, exp_cnt = get_nse_bucket_bounds(dt_ist, tf)
                o = float(c["open"])
                h = float(c["high"])
                l = float(c["low"])
                cl = float(c["close"])
                if h < max(o, cl) or l > min(o, cl) or cl <= 0:
                    continue
                is_closed = bool(c.get("is_closed")) if "is_closed" in c else determine_candle_closure(start_dt, tf, current_exchange_time=now_ist)[0]
                vol = None if is_index else int(c.get("volume") or 0)
                bars.append(
                    OHLCVBar(
                        timestamp=start_dt.isoformat(),
                        end_time=end_dt.isoformat(),
                        open=round(o, 4),
                        high=round(h, 4),
                        low=round(l, 4),
                        close=round(cl, 4),
                        volume=vol,
                        instrument_identity=norm_sym,
                        exchange=exchange,
                        timeframe=tf,
                        data_source="ANGEL_ONE_HISTORICAL",
                        session_date=start_dt.date().isoformat(),
                        data_completeness_status="COMPLETE" if is_closed else "DEVELOPING",
                        is_closed=is_closed,
                        is_session_open=(start_dt.time() == _NSE_SESSION_OPEN),
                        is_session_close=(is_closed and end_dt.time() >= _NSE_SESSION_CLOSE),
                        expected_bars_in_bucket=exp_cnt,
                        observed_bars_in_bucket=exp_cnt if is_closed else 1,
                    )
                )
            except Exception:
                continue

        if bars:
            dedup = {b.timestamp: b for b in bars}
            ordered = [dedup[k] for k in sorted(dedup.keys())]
            with self._lock:
                _atomic_write_json(
                    self._broker_hist_file_path(norm_sym, tf),
                    [b.to_dict() for b in ordered],
                )
            return ordered
        return []

    def _load_persisted_broker_candles(self, symbol: str, timeframe: str) -> List[OHLCVBar]:
        fpath = self._broker_hist_file_path(symbol, timeframe)
        if not fpath.exists():
            return []
        try:
            rows = json.loads(fpath.read_text(encoding="utf-8"))
            return [OHLCVBar(**r) for r in rows if isinstance(r, dict)]
        except Exception:
            return []

    def _load_historical_spot_bars(self, symbol: str) -> List[OHLCVBar]:
        norm_sym = normalize_chart_symbol(symbol)
        if norm_sym != "NIFTY 50":
            return []
        raw_candles = self.historical_store.query_candles("NIFTY")
        out: List[OHLCVBar] = []
        for c in raw_candles:
            st = c.start_time.astimezone(IST_ZONE)
            en = c.end_time.astimezone(IST_ZONE)
            comp = (
                "INCOMPLETE"
                if any("GAP" in f or "ISOLATED" in f or "UNVERIFIED" in f for f in (getattr(c, "validation_flags", None) or []))
                else "COMPLETE"
            )
            out.append(
                OHLCVBar(
                    timestamp=st.isoformat(),
                    end_time=en.isoformat(),
                    open=round(float(c.open), 4),
                    high=round(float(c.high), 4),
                    low=round(float(c.low), 4),
                    close=round(float(c.close), 4),
                    volume=None if c.volume_semantics == VolumeSemantics.NOT_APPLICABLE else (int(c.volume) if c.volume is not None else 0),
                    instrument_identity="NIFTY 50",
                    exchange="NSE",
                    timeframe="1m",
                    data_source="HISTORICAL_SPOT_STORE",
                    session_date=st.date().isoformat(),
                    data_completeness_status=comp,
                    is_closed=bool(c.is_closed),
                    is_session_open=(st.time() == _NSE_SESSION_OPEN),
                    is_session_close=(en.time() >= _NSE_SESSION_CLOSE and bool(c.is_closed)),
                    expected_bars_in_bucket=1,
                    observed_bars_in_bucket=1,
                )
            )
        return out

    def list_supported_instruments(self) -> List[Dict[str, Any]]:
        """List chartable indices and NSE F&O equities cleanly."""
        items: List[Dict[str, Any]] = []
        prioritized = ["NIFTY 50", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "INDIA VIX"]
        seen = set()
        for sym in prioritized:
            if sym in FNO_TOKEN_MAP:
                meta = FNO_TOKEN_MAP[sym]
                items.append(
                    {
                        "symbol": sym,
                        "name": sym,
                        "token": str(meta["token"]),
                        "is_index": True,
                        "exchange": "NSE",
                        "has_local_spot_archive": sym == "NIFTY 50",
                    }
                )
                seen.add(sym)
        for sym in sorted(FNO_TOKEN_MAP.keys()):
            if sym in seen:
                continue
            meta = FNO_TOKEN_MAP[sym]
            items.append(
                {
                    "symbol": sym,
                    "name": meta.get("name", sym),
                    "token": str(meta["token"]),
                    "is_index": bool(meta.get("is_index", False)),
                    "exchange": "NSE",
                    "has_local_spot_archive": False,
                }
            )
        return items

    def get_chart_payload(
        self,
        *,
        symbol: str = "NIFTY 50",
        timeframe: str = "5m",
        session_date: Optional[str] = None,
        limit: int = 240,
        provider: Optional[Any] = None,
        allow_broker_fetch: bool = False,
        health_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Build validated OHLCV candles, provenance metadata, session markers, and technical
        studies for the requested symbol and timeframe without mutating live freshness.
        """
        tf = normalize_chart_timeframe(timeframe)
        norm_sym = normalize_chart_symbol(symbol)
        meta = FNO_TOKEN_MAP.get(norm_sym)
        if meta is None:
            return {
                "symbol": norm_sym,
                "timeframe": tf,
                "data_status": "UNAVAILABLE",
                "chart_status": "UNAVAILABLE",
                "reason": f"UNKNOWN_INSTRUMENT:{norm_sym}",
                "bars": [],
                "studies": compute_chart_studies([], is_index=False),
                "available_sessions": [],
                "is_live": False,
            }

        is_index = bool(meta.get("is_index", False))
        now_ist = IndianMarketSessionClock.to_ist(self._clock())
        health_signals = (health_snapshot or {}).get("signals") or {}
        in_hours = health_signals.get("in_trading_hours")
        if in_hours is None:
            in_hours = self._session_clock.is_market_open(now_ist)
        ws_live_stream = bool(
            health_snapshot
            and health_snapshot.get("data_status") == "LIVE"
            and health_signals.get("feed_source") == "WEBSOCKET_V2"
            and in_hours
        )

        # 1. Gather genuine sources strictly tagged by provenance
        with self._lock:
            ws_1m_bars = sorted(self._ws_intraday_1m.get(norm_sym, {}).values(), key=lambda b: b.timestamp)
        broker_tf_bars = self._load_persisted_broker_candles(norm_sym, tf)
        broker_1m_bars = self._load_persisted_broker_candles(norm_sym, "1m") if tf != "1m" else broker_tf_bars
        spot_1m_bars = self._load_historical_spot_bars(norm_sym)

        # Optional explicit authenticated broker historical fetch
        if allow_broker_fetch and provider is not None and getattr(provider, "is_authenticated", False):
            api_interval = getattr(provider, "INTERVAL_MAP", {}).get(tf, tf)
            raw_hist = provider.fetch_historical_candles(
                token=str(meta["token"]),
                exchange="NSE",
                interval=api_interval,
                _allow_reconnect=False,
            )
            if raw_hist:
                fetched_bars = self.store_broker_historical_candles(
                    symbol=norm_sym,
                    timeframe=tf,
                    raw_candles=raw_hist,
                    is_index=is_index,
                    exchange="NSE",
                )
                if fetched_bars:
                    broker_tf_bars = fetched_bars

        all_dates_set = set()
        for b_list in (broker_tf_bars, broker_1m_bars, ws_1m_bars, spot_1m_bars):
            for b in b_list:
                all_dates_set.add(b.session_date)
        available_sessions = sorted(all_dates_set)

        # Aggregate 1m sources when native timeframe bars are unavailable
        if broker_tf_bars and (session_date is None or any(b.session_date == session_date for b in broker_tf_bars)):
            selected_bars = broker_tf_bars
            primary_source = "ANGEL_ONE_HISTORICAL"
        elif broker_1m_bars and tf != "1m" and (session_date is None or any(b.session_date == session_date for b in broker_1m_bars)):
            selected_bars = aggregate_ohlcv_bars(broker_1m_bars, tf, is_index=is_index, now_ist=now_ist)
            primary_source = "ANGEL_ONE_HISTORICAL"
        elif ws_1m_bars and (not spot_1m_bars or (session_date is not None and any(b.session_date == session_date for b in ws_1m_bars)) or (session_date is None and ws_live_stream)):
            selected_bars = aggregate_ohlcv_bars(ws_1m_bars, tf, is_index=is_index, now_ist=now_ist)
            primary_source = "WEBSOCKET_V2_INTRADAY" if ws_live_stream else "PERSISTED_WS_V2"
        elif spot_1m_bars:
            selected_bars = aggregate_ohlcv_bars(spot_1m_bars, tf, is_index=True, now_ist=now_ist)
            primary_source = "HISTORICAL_SPOT_STORE"
        elif ws_1m_bars:
            selected_bars = aggregate_ohlcv_bars(ws_1m_bars, tf, is_index=is_index, now_ist=now_ist)
            primary_source = "PERSISTED_WS_V2"
        else:
            selected_bars = []
            primary_source = "NONE"

        full_source_bars = list(selected_bars)
        if session_date:
            selected_bars = [b for b in selected_bars if b.session_date == session_date]

        safe_limit = max(10, min(1500, int(limit or 240)))
        if len(selected_bars) > safe_limit:
            selected_bars = selected_bars[-safe_limit:]

        # Determine chart status strictly without conflating historical with live
        if not selected_bars:
            chart_status = "UNAVAILABLE"
            data_status = "UNAVAILABLE"
            is_live = False
        elif primary_source == "WEBSOCKET_V2_INTRADAY" and ws_live_stream:
            chart_status = "LIVE"
            data_status = "LIVE"
            is_live = True
        elif primary_source == "PERSISTED_WS_V2" and not in_hours:
            chart_status = "LAST_RECEIVED"
            data_status = "LAST_RECEIVED"
            is_live = False
        else:
            chart_status = "HISTORICAL"
            data_status = "HISTORICAL"
            is_live = False

        # Attach latest quote snapshot metadata if available on provider (never overriding bar history)
        quote_presentation: Optional[Dict[str, Any]] = None
        if provider is not None:
            idx_list = getattr(provider, "get_indices", lambda **kw: [])(
                allow_rest_fetch=False,
                market_data_status="LIVE" if ws_live_stream else ("LAST_RECEIVED" if not in_hours else None),
                market_session_status=health_signals.get("market_session_state") or "UNKNOWN",
                freshness_status=health_signals.get("market_data_freshness") or "UNAVAILABLE",
                age_seconds=health_signals.get("market_data_age_seconds"),
            )
            quote_presentation = next((x for x in idx_list if x.get("symbol") == norm_sym), None)
            if quote_presentation is None:
                cached = (getattr(provider, "cached_quotes", None) or {}).get(norm_sym) or (getattr(provider, "cached_quotes", None) or {}).get(f"{norm_sym}-EQ")
                if cached and cached.get("ltp"):
                    quote_presentation = {
                        "symbol": norm_sym,
                        "value": float(cached["ltp"]),
                        "previous_close": float(cached["close"]) if cached.get("close") else None,
                        "data_status": "LIVE" if ws_live_stream else "LAST_RECEIVED",
                        "source": cached.get("data_source") or "REST_SNAPSHOT",
                        "source_timestamp": cached.get("exchange_timestamp_utc"),
                        "receipt_timestamp": cached.get("received_at_utc"),
                        "market_session_status": health_signals.get("market_session_state") or self._session_clock.get_session_state(now_ist),
                        "is_live": ws_live_stream,
                    }

        studies = compute_chart_studies(selected_bars, is_index=is_index)
        # If filtered to a single session date, enrich structure_levels from prior session in full_source_bars
        if session_date and full_source_bars and not (studies["structure_levels"]["previous_day"].get("available")):
            full_dates = sorted({b.session_date for b in full_source_bars})
            if session_date in full_dates:
                pos = full_dates.index(session_date)
                if pos > 0:
                    prev_d = full_dates[pos - 1]
                    prev_bars = [b for b in full_source_bars if b.session_date == prev_d]
                    if prev_bars:
                        pdh = round(max(b.high for b in prev_bars), 2)
                        pdl = round(min(b.low for b in prev_bars), 2)
                        pdc = round(prev_bars[-1].close, 2)
                        pp = round((pdh + pdl + pdc) / 3.0, 2)
                        studies["structure_levels"]["previous_day"] = {
                            "available": True,
                            "session_date": prev_d,
                            "high": pdh,
                            "low": pdl,
                            "close": pdc,
                        }
                        studies["structure_levels"]["pivots"] = {
                            "available": True,
                            "session_date": prev_d,
                            "pp": pp,
                            "r1": round(2.0 * pp - pdl, 2),
                            "s1": round(2.0 * pp - pdh, 2),
                            "r2": round(pp + (pdh - pdl), 2),
                            "s2": round(pp - (pdh - pdl), 2),
                        }
        incomplete_count = sum(1 for b in selected_bars if b.data_completeness_status == "INCOMPLETE")

        return {
            "symbol": norm_sym,
            "exchange": "NSE",
            "is_index": is_index,
            "volume_semantics": "NOT_APPLICABLE_FOR_SPOT_INDEX" if is_index else "CONTRACT_VOLUME",
            "timeframe": tf,
            "supported_timeframes": list(SUPPORTED_CHART_TIMEFRAMES),
            "session_date_filter": session_date,
            "available_sessions": available_sessions,
            "data_source": primary_source,
            "data_status": data_status,
            "chart_status": chart_status,
            "is_live": is_live,
            "market_session_status": health_signals.get("market_session_state") or self._session_clock.get_session_state(now_ist),
            "in_trading_hours": bool(in_hours),
            "bar_count": len(selected_bars),
            "incomplete_bars_count": incomplete_count,
            "data_completeness_summary": "COMPLETE" if (selected_bars and incomplete_count == 0) else ("INCOMPLETE" if incomplete_count > 0 else "UNAVAILABLE"),
            "quote_presentation": quote_presentation,
            "bars": [b.to_dict() for b in selected_bars],
            "studies": studies,
        }
