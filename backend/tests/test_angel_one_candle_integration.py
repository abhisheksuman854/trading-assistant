import io
import json
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend.app.data.angel_one import AngelOneSmartAPIProvider
from backend.app.data.candle_cache import HistoricalRequestScheduler, LocalCandleCache


def _make_provider(tmp_path: Path) -> AngelOneSmartAPIProvider:
    p = AngelOneSmartAPIProvider()
    p.is_authenticated = True
    p.jwt_token = "dummy_jwt"
    p._candle_scheduler = HistoricalRequestScheduler(
        cache=LocalCandleCache(tmp_path),
        min_interval_sec=0.0,
        cooldown_sec=60.0,
        sleeper=lambda _: None,
    )
    return p


def _mock_candle_response():
    payload = {
        "status": True,
        "message": "SUCCESS",
        "errorcode": "",
        "data": [
            ["2026-12-23T00:00:00+05:30", 1300.0, 1320.0, 1290.0, 1310.0, 100000],
        ],
    }
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__ = lambda s: s
    resp.__exit__ = lambda s, *a: False
    return resp


def test_provider_cache_miss_then_hit_makes_one_http_call(tmp_path: Path) -> None:
    p = _make_provider(tmp_path)
    with patch("backend.app.data.angel_one.urllib.request.urlopen", return_value=_mock_candle_response()) as mock_open:
        c1 = p.fetch_historical_candles("2885", "NSE", "ONE_DAY", "2026-12-20 09:15", "2026-12-24 15:30", _allow_reconnect=False)
        c2 = p.fetch_historical_candles("2885", "NSE", "ONE_DAY", "2026-12-20 09:15", "2026-12-24 15:30", _allow_reconnect=False)

    assert len(c1) == 1
    assert len(c2) == 1
    assert mock_open.call_count == 1


def test_provider_403_activates_cooldown_and_keeps_auth(tmp_path: Path) -> None:
    p = _make_provider(tmp_path)
    err = urllib.error.HTTPError(
        url="https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData",
        code=403,
        msg="Forbidden",
        hdrs=None,
        fp=io.BytesIO(b'{"message":"Access denied because of exceeding access rate"}'),
    )
    with patch("backend.app.data.angel_one.urllib.request.urlopen", side_effect=err) as mock_open:
        c1 = p.fetch_historical_candles("2885", "NSE", "ONE_DAY", "2026-12-20 09:15", "2026-12-24 15:30", _allow_reconnect=False)
        c2 = p.fetch_historical_candles("11536", "NSE", "ONE_DAY", "2026-12-20 09:15", "2026-12-24 15:30", _allow_reconnect=False)

    assert c1 == []
    assert c2 == []
    assert mock_open.call_count == 1
    assert p.is_authenticated is True
    assert p._candle_scheduler.in_cooldown() is True


def test_provider_401_invalidates_auth(tmp_path: Path) -> None:
    p = _make_provider(tmp_path)
    err = urllib.error.HTTPError(
        url="https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData",
        code=401,
        msg="Unauthorized",
        hdrs=None,
        fp=io.BytesIO(b'{"message":"Invalid Token"}'),
    )
    with patch("backend.app.data.angel_one.urllib.request.urlopen", side_effect=err):
        c1 = p.fetch_historical_candles("2885", "NSE", "ONE_DAY", "2026-12-20 09:15", "2026-12-24 15:30", _allow_reconnect=False)

    assert c1 == []
    assert p.is_authenticated is False
    assert p.jwt_token == ""
