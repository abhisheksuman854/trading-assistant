import threading
from pathlib import Path
from backend.app.data.candle_cache import (
    CandleCacheKey,
    HistoricalRequestScheduler,
    LocalCandleCache,
    validate_candle,
)


class _FakeHttpError(Exception):
    def __init__(self, http_status: int | None, error_code: str = "", message: str = "") -> None:
        super().__init__(message)
        self.http_status = http_status
        self.error_code = error_code


def _sample_candle(ts: str = "2026-12-23T00:00:00+05:30", close: float = 1300.0) -> dict:
    return {
        "timestamp": ts,
        "open": close - 10,
        "high": close + 15,
        "low": close - 15,
        "close": close,
        "volume": 100000,
    }


def test_cache_hit_avoids_broker_and_isolation(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    key_1d = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "ONE_DAY")
    key_5m = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "FIVE_MINUTE")
    key_eod = CandleCacheKey("nse_eod", "NSE", "RELIANCE", "2885", "ONE_DAY")

    cache.save_candles(key_1d, [_sample_candle()])
    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0)

    called = {"n": 0}
    def _fetcher():
        called["n"] += 1
        return []

    res = scheduler.acquire_candles(key_1d, _fetcher)
    assert res.cache_hit is True
    assert len(res.candles) == 1
    assert called["n"] == 0

    # Timeframe and source isolation
    assert cache.get_candles(key_5m)[1] is False
    assert cache.get_candles(key_eod)[1] is False


def test_invalid_candles_rejected_and_duplicates_deduped(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    key = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "ONE_DAY")

    assert validate_candle({"timestamp": "2026-12-23", "open": -1, "high": 10, "low": 5, "close": 8}) is False
    assert validate_candle({"timestamp": "2026-12-23", "open": 10, "high": 5, "low": 10, "close": 8}) is False

    saved = cache.save_candles(key, [
        _sample_candle("2026-12-23T00:00:00+05:30", 1300.0),
        _sample_candle("2026-12-23T00:00:00+05:30", 1305.0),
        {"timestamp": "", "open": 1, "high": 2, "low": 1, "close": 1},
    ])
    assert saved == 2
    candles, hit = cache.get_candles(key)
    assert hit is True
    assert len(candles) == 1
    assert candles[0]["close"] == 1305.0


def test_403_rate_limit_stops_queue_without_invalidating_auth(tmp_path: Path) -> None:
    t = {"now": 100.0}
    cache = LocalCandleCache(tmp_path)
    scheduler = HistoricalRequestScheduler(
        cache=cache,
        min_interval_sec=0.0,
        cooldown_sec=60.0,
        clock=lambda: t["now"],
        sleeper=lambda _: None,
    )
    key1 = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "ONE_DAY")
    key2 = CandleCacheKey("angel_one", "NSE", "TCS", "11536", "ONE_DAY")

    res1 = scheduler.acquire_candles(
        key1,
        lambda: (_ for _ in ()).throw(_FakeHttpError(403, "AB1021", "Access denied because of exceeding access rate")),
    )
    assert res1.rate_limited is True
    assert res1.auth_invalidated is False
    assert res1.error_category == "REST_FORBIDDEN"

    # Queued request during cooldown is stopped immediately without calling fetcher
    called = {"n": 0}
    res2 = scheduler.acquire_candles(key2, lambda: called.__setitem__("n", called["n"] + 1) or [])
    assert res2.rate_limited is True
    assert res2.error_code == "COOLDOWN_ACTIVE"
    assert called["n"] == 0


def test_401_vs_ab1004_and_network_error_preserves_cache(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    key = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "ONE_DAY")
    cache.save_candles(key, [_sample_candle()])

    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0, sleeper=lambda _: None)

    cat_401, rl_401, inv_401 = scheduler.classify_error(401, "", "Invalid Token")
    assert (cat_401, rl_401, inv_401) == ("AUTH_EXPIRED", False, True)

    cat_1004, rl_1004, inv_1004 = scheduler.classify_error(400, "AB1004", "Something went wrong")
    assert (cat_1004, rl_1004, inv_1004) == ("PROVIDER_SERVICE_ERROR", False, False)

    # Force refresh with network error must not corrupt existing cache
    res = scheduler.acquire_candles(key, lambda: (_ for _ in ()).throw(ConnectionError("timeout")), force_refresh=True)
    assert res.error_category == "NETWORK_OR_UNKNOWN"
    candles, hit = cache.get_candles(key)
    assert hit is True
    assert len(candles) == 1


def test_concurrent_calls_share_cache_after_first_fetch(tmp_path: Path) -> None:
    cache = LocalCandleCache(tmp_path)
    scheduler = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0, sleeper=lambda _: None)
    key = CandleCacheKey("angel_one", "NSE", "RELIANCE", "2885", "ONE_DAY")
    calls = {"n": 0}

    def _fetch():
        calls["n"] += 1
        return [_sample_candle()]

    threads = [threading.Thread(target=lambda: scheduler.acquire_candles(key, _fetch)) for _ in range(5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert calls["n"] == 1
