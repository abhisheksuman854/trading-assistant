from pathlib import Path
from unittest.mock import patch
from backend.app.data.candle_cache import (
    CandleCacheKey,
    HistoricalRequestScheduler,
    LocalCandleCache,
    compute_universe_candle_coverage,
)


def _sample_candle(ts: str, close: float = 1300.0) -> dict:
    return {
        "timestamp": ts,
        "open": close - 10,
        "high": close + 15,
        "low": close - 15,
        "close": close,
        "volume": 100000,
    }


def test_coverage_multi_symbol_ready_incomplete_unavailable(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0)

    # RELIANCE: 3 candles (READY for req=3)
    cache.save_candles(
        CandleCacheKey("angel_one", "NSE", "2885", "2885", "ONE_DAY"),
        [_sample_candle(f"2026-12-2{i}T00:00:00+05:30") for i in range(1, 4)],
    )
    # TCS: 1 candle (INCOMPLETE for req=3)
    cache.save_candles(
        CandleCacheKey("angel_one", "NSE", "11536", "11536", "ONE_DAY"),
        [_sample_candle("2026-12-23T00:00:00+05:30")],
    )
    universe = [
        {"symbol": "RELIANCE", "token": "2885", "exchange": "NSE"},
        {"symbol": "TCS", "token": "11536", "exchange": "NSE"},
        {"symbol": "INFY", "token": "1594", "exchange": "NSE"},
    ]

    with patch.object(scheduler, "acquire_candles", side_effect=AssertionError("Must not call scheduler")):
        cov = compute_universe_candle_coverage(
            cache, scheduler, universe, required_candle_count=3, broker_authenticated=True
        )

    assert cov["universe_count"] == 3
    assert cov["ready_count"] == 1
    assert cov["incomplete_count"] == 1
    assert cov["unavailable_count"] == 1
    assert cov["stale_count"] == 0
    assert [s["freshness"] for s in cov["stocks"]] == ["UNKNOWN", "UNKNOWN", "UNAVAILABLE"]
    assert cov["coverage_percentage"] == 33.33
    assert [s["scanner_readiness"] for s in cov["stocks"]] == ["READY", "INCOMPLETE", "UNAVAILABLE"]


def test_coverage_rate_limited_and_auth_required_preserve_cached(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0)
    cache.save_candles(
        CandleCacheKey("angel_one", "NSE", "2885", "2885", "ONE_DAY"),
        [_sample_candle("2026-12-23T00:00:00+05:30")],
    )
    universe = [
        {"symbol": "RELIANCE", "token": "2885", "exchange": "NSE"},
        {"symbol": "INFY", "token": "1594", "exchange": "NSE"},
    ]

    cov_rl = compute_universe_candle_coverage(
        cache, scheduler, universe, required_candle_count=2, broker_authenticated=True, last_error_category="REST_FORBIDDEN"
    )
    assert cov_rl["stocks"][0]["scanner_readiness"] == "INCOMPLETE"
    assert cov_rl["stocks"][1]["scanner_readiness"] == "RATE_LIMITED"
    assert cov_rl["acquisition_blocked_count"] == 1

    cov_auth = compute_universe_candle_coverage(
        cache, scheduler, universe, required_candle_count=2, broker_authenticated=False
    )
    assert cov_auth["stocks"][0]["scanner_readiness"] == "INCOMPLETE"
    assert cov_auth["stocks"][1]["scanner_readiness"] == "AUTH_REQUIRED"


def test_coverage_empty_universe(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0)
    cov = compute_universe_candle_coverage(cache, scheduler, [])
    assert cov["universe_count"] == 0
    assert cov["coverage_percentage"] == 0.0
    assert cov["stocks"] == []
