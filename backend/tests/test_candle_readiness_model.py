from pathlib import Path
from backend.app.data.candle_cache import (
    CandleCacheKey,
    HistoricalRequestScheduler,
    LocalCandleCache,
    build_candle_readiness_status,
)


def _sample_candle(ts: str = "2026-12-23T00:00:00+05:30", close: float = 1300.0) -> dict:
    return {
        "timestamp": ts,
        "open": close - 10,
        "high": close + 15,
        "low": close - 15,
        "close": close,
        "volume": 100000,
    }


def test_readiness_auth_required_when_unauthenticated_and_empty(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0)
    key = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "ONE_DAY")

    res = build_candle_readiness_status(cache, scheduler, key, broker_authenticated=False)
    assert res["scanner_readiness"] == "AUTH_REQUIRED"
    assert res["available_candle_count"] == 0
    assert res["cache_status"] == "UNAVAILABLE"
    assert res["data_freshness"] == "UNAVAILABLE"


def test_readiness_rate_limited_distinct_from_auth_required(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0)
    key = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "ONE_DAY")

    res = build_candle_readiness_status(
        cache, scheduler, key, broker_authenticated=True, last_error_category="REST_FORBIDDEN"
    )
    assert res["scanner_readiness"] == "RATE_LIMITED"
    assert "throttling" in res["unavailable_reason"].lower()


def test_readiness_cached_never_claims_fresh_or_live(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0)
    key = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "ONE_DAY")
    cache.save_candles(key, [_sample_candle()])

    res = build_candle_readiness_status(cache, scheduler, key, broker_authenticated=True)
    assert res["scanner_readiness"] == "CACHED"
    assert res["cache_status"] == "CACHED"
    assert res["data_freshness"] == "STALE"
    assert res["available_candle_count"] == 1
    assert res["retrieved_at_utc"] is not None


def test_readiness_incomplete_and_unavailable(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0)
    key = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "ONE_DAY")

    res_unavail = build_candle_readiness_status(cache, scheduler, key, broker_authenticated=True)
    assert res_unavail["scanner_readiness"] == "UNAVAILABLE"

    cache.save_candles(key, [_sample_candle()])
    res_inc = build_candle_readiness_status(
        cache, scheduler, key, broker_authenticated=True, min_required_candles=5
    )
    assert res_inc["scanner_readiness"] == "INCOMPLETE"
    assert res_inc["is_complete"] is False
