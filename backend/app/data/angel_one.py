"""
TradeLens AI - Native Angel One SmartAPI Live Data Provider
Connects directly to Angel One's official production REST APIs (apiconnect.angelone.in).
Fetches 100% real-time streaming quotes for NIFTY, BANKNIFTY, and the user's live watchlist.
"""
import os
import time
import json
import base64
import hmac
import hashlib
import struct
import threading
import urllib.request
import urllib.error
from typing import List, Dict, Any, Optional, Tuple
from datetime import datetime
from .base import MarketDataProvider, DataStatus, issue_provenance_seal
from .candle_cache import CandleCacheKey, HistoricalRequestScheduler, LocalCandleCache
from .fno_tokens import FNO_TOKEN_MAP
from .session_clock import IndianMarketSessionClock, IST_ZONE
from .candle_store import determine_candle_closure
from .historical_acquisition import redact_sensitive_text


def generate_totp_code(secret: str) -> str:
    """Generates 6-digit Time-based OTP (RFC 6238) from standard base32 secret."""
    clean_secret = secret.strip().upper().replace(" ", "")
    missing_padding = len(clean_secret) % 8
    if missing_padding:
        clean_secret += "=" * (8 - missing_padding)
    secret_bytes = base64.b32decode(clean_secret)
    counter = int(time.time() // 30)
    counter_bytes = struct.pack(">Q", counter)
    h = hmac.new(secret_bytes, counter_bytes, hashlib.sha1).digest()
    offset = h[-1] & 0x0F
    code = struct.unpack(">I", h[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code % 1000000).zfill(6)


# 50-Stock Dynamic High-Liquidity F&O Universe on NSE
TOKEN_MAP = FNO_TOKEN_MAP
TOKEN_TO_SYMBOL = {
    str(meta["token"]): sym
    for sym, meta in TOKEN_MAP.items()
    if meta.get("token")
}


class _InflightUniverseFetch:
    """Single-flight coordination handle for concurrent universe fetches."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: List[Dict[str, Any]] = []


class AngelOneSmartAPIProvider(MarketDataProvider):
    BASE_URL = "https://apiconnect.angelone.in"

    def __init__(
        self,
        api_key: Optional[str] = None,
        client_code: Optional[str] = None,
        password: Optional[str] = None,
        totp_secret: Optional[str] = None,
        public_ip: str = "14.194.177.90"
    ):
        self.api_key = api_key or os.environ.get("ANGEL_API_KEY", "")
        self.client_code = client_code or os.environ.get("ANGEL_CLIENT_CODE", "")
        self.password = password or os.environ.get("ANGEL_PASSWORD", "")
        self.totp_secret = totp_secret or os.environ.get("ANGEL_TOTP_SECRET", "")
        self.public_ip = public_ip
        self.jwt_token: Optional[str] = None
        self.feed_token: Optional[str] = None
        self.is_authenticated = False
        self.cached_quotes: Dict[str, Any] = {}
        self.last_fetch_time: float = 0
        self._in_connect: bool = False
        self._skip_prefetch_once: bool = False
        self._retired_secrets: List[str] = []
        self._quotes_lock = threading.RLock()
        self._universe_lock = threading.Lock()
        self._universe_cache: Optional[List[Dict[str, Any]]] = None
        self._universe_cache_at: float = 0.0
        self._universe_cache_ttl_sec: float = 15.0
        self._universe_inflight: Optional[_InflightUniverseFetch] = None
        self._daily_candle_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._daily_candle_ttl_sec: float = 300.0
        self._candle_scheduler: Optional[HistoricalRequestScheduler] = None
        self.last_auth_error: Optional[Dict[str, Any]] = None
        self.last_rest_error: Optional[Dict[str, Any]] = None

    def _record_auth_error(
        self,
        *,
        operation: str,
        http_status: Optional[int] = None,
        error_code: Optional[str] = None,
        message: str = "",
    ) -> None:
        self.last_auth_error = {
            "operation": operation,
            "http_status": http_status,
            "error_code": error_code or None,
            "message": self._redact(message)[:200] if message else None,
            "category": "REST_AUTH_EXPIRED",
            "timestamp_utc": datetime.now(IST_ZONE).astimezone().isoformat(),
        }

    def _read_http_error_body(self, he: urllib.error.HTTPError) -> str:
        try:
            raw = he.read()
            if isinstance(raw, bytes):
                text = raw.decode("utf-8", errors="replace").strip()
            else:
                text = str(raw or "").strip()
            return self._redact(text)[:300]
        except Exception:
            return ""

    def _record_rest_error(
        self,
        *,
        operation: str,
        category: str,
        endpoint: Optional[str] = None,
        http_status: Optional[int] = None,
        error_code: Optional[str] = None,
        message: str = "",
    ) -> None:
        self.last_rest_error = {
            "operation": operation,
            "endpoint": endpoint,
            "category": category,
            "http_status": http_status,
            "error_code": error_code or None,
            "message": self._redact(message)[:300] if message else None,
            "timestamp_utc": datetime.now(IST_ZONE).astimezone().isoformat(),
        }

    def invalidate_universe_cache(self) -> None:
        """Clear any cached stock-universe snapshot."""
        with self._universe_lock:
            self._universe_cache = None
            self._universe_cache_at = 0.0

    def get_ws_subscriptions(self) -> List[Dict[str, Any]]:
        """Return SmartAPI WebSocket V2 NSE_CM subscription groups for indices and equities."""
        tokens = [
            str(meta["token"])
            for meta in TOKEN_MAP.values()
            if meta.get("token")
        ]
        if not tokens:
            return []
        return [{"exchangeType": 1, "tokens": tokens}]

    def apply_ws_tick(self, packet: Dict[str, Any], received_at_utc: datetime) -> Optional[str]:
        """Update cached_quotes safely from a decoded SmartAPI V2 binary packet."""
        if int(packet.get("exchange_type", 0)) != 1:
            return None
        token = str(packet.get("token") or "").strip()
        sym = TOKEN_TO_SYMBOL.get(token)
        if not sym:
            return None

        ltp = packet.get("last_traded_price")
        if ltp is None or float(ltp) <= 0:
            return None
        ltp_val = float(ltp)
        closed_px = packet.get("closed_price")
        pct_chg: Optional[float] = None
        if closed_px is not None and float(closed_px) > 0:
            pct_chg = round(((ltp_val - float(closed_px)) / float(closed_px)) * 100.0, 2)

        exch_dt = packet.get("exchange_timestamp_utc")
        quote_entry: Dict[str, Any] = {
            "tradingSymbol": sym if TOKEN_MAP[sym].get("is_index") else f"{sym}-EQ",
            "symbolToken": token,
            "ltp": ltp_val,
            "open": packet.get("open_price_of_the_day"),
            "high": packet.get("high_price_of_the_day"),
            "low": packet.get("low_price_of_the_day"),
            "close": float(closed_px) if closed_px is not None else None,
            "tradeVolume": packet.get("volume_trade_for_the_day"),
            "percentChange": pct_chg,
            "exchange_timestamp_utc": exch_dt.isoformat() if isinstance(exch_dt, datetime) else None,
            "received_at_utc": received_at_utc.isoformat(),
            "data_source": "WEBSOCKET_V2",
            "sequence_number": packet.get("sequence_number"),
        }

        with self._quotes_lock:
            prev = self.cached_quotes.get(sym, {})
            # Preserve prior close/OHLC if packet was LTP-only (mode=1)
            for k in ("open", "high", "low", "close", "tradeVolume", "percentChange"):
                if quote_entry.get(k) is None and prev.get(k) is not None:
                    quote_entry[k] = prev[k]
            self.cached_quotes[sym] = quote_entry
            if not TOKEN_MAP[sym].get("is_index"):
                self.cached_quotes[f"{sym}-EQ"] = quote_entry
            self.last_fetch_time = time.time()
        return sym

    def get_instrument_diagnostics(self) -> Dict[str, Any]:
        """Report missing/unavailable indices and equities independently."""
        with self._quotes_lock:
            quotes_snap = dict(self.cached_quotes)
        missing_equities: List[str] = []
        missing_indices: List[str] = []
        eq_ok = 0
        idx_ok = 0
        for sym, meta in TOKEN_MAP.items():
            q = quotes_snap.get(sym) or quotes_snap.get(f"{sym}-EQ")
            has_q = bool(q and q.get("ltp"))
            if meta.get("is_index"):
                if has_q:
                    idx_ok += 1
                else:
                    missing_indices.append(sym)
            else:
                if has_q:
                    eq_ok += 1
                else:
                    missing_equities.append(sym)
        return {
            "subscribed_count": len(TOKEN_MAP),
            "indices_available_count": idx_ok,
            "equities_available_count": eq_ok,
            "missing_indices": missing_indices,
            "missing_equities": missing_equities,
        }

    def _retire_session_secrets(self) -> None:
        for val in (self.jwt_token, self.feed_token):
            if val and val not in self._retired_secrets:
                self._retired_secrets.append(val)
        if len(self._retired_secrets) > 16:
            self._retired_secrets = self._retired_secrets[-16:]

    def _secret_values(self) -> List[str]:
        vals = [
            self.api_key,
            self.client_code,
            self.password,
            self.totp_secret,
            self.jwt_token,
            self.feed_token,
            *self._retired_secrets,
        ]
        return [v for v in vals if v]

    def _redact(self, message: Any) -> str:
        return redact_sensitive_text(str(message), extra_secrets=self._secret_values())

    def _reconnect_without_prefetch(self) -> bool:
        self._skip_prefetch_once = True
        try:
            return bool(self.connect())
        finally:
            self._skip_prefetch_once = False

    def _headers(self, authenticated: bool = True) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": self.public_ip,
            "X-ClientPublicIP": self.public_ip,
            "X-MACAddress": "fe80::1",
            "X-PrivateKey": self.api_key
        }
        if authenticated and self.jwt_token:
            headers["Authorization"] = f"Bearer {self.jwt_token}"
        return headers

    def connect(self) -> bool:
        """Authenticates with Angel One loginByPassword endpoint without recursive prefetch."""
        if self._in_connect:
            return False
        if not self.api_key or not self.client_code or not self.password:
            print("[!] Angel One credentials missing in .env.")
            return False

        self._in_connect = True
        should_prefetch = not self._skip_prefetch_once
        try:
            totp_code = generate_totp_code(self.totp_secret) if self.totp_secret else ""
            url = f"{self.BASE_URL}/rest/auth/angelbroking/user/v1/loginByPassword"
            payload = json.dumps({
                "clientcode": self.client_code,
                "password": self.password,
                "totp": totp_code
            }).encode("utf-8")

            req = urllib.request.Request(url, data=payload, headers=self._headers(authenticated=False))
            with urllib.request.urlopen(req, timeout=10) as response:
                res_data = json.loads(response.read().decode("utf-8"))

            if res_data.get("status") and "data" in res_data:
                self.jwt_token = res_data["data"].get("jwtToken")
                self.feed_token = res_data["data"].get("feedToken")
                self.is_authenticated = True
                self.last_auth_error = None
                self.last_rest_error = None
                print("[✔] Successfully authenticated with Angel One SmartAPI (client identity redacted).")
                if should_prefetch:
                    # Strictly non-reconnecting single prefetch to prevent connect <-> fetch recursion loops
                    self.fetch_live_quotes(_allow_reconnect=False)
                return True
            else:
                self.invalidate_universe_cache()
                print(f"[✖] Angel One Login Failed: {self._redact(res_data.get('message'))}")
                return False
        except Exception as e:
            self.invalidate_universe_cache()
            print(f"[✖] Angel One Connection Exception: {self._redact(e)}")
            return False
        finally:
            self._in_connect = False

    def fetch_live_quotes(self, _allow_reconnect: bool = True) -> Dict[str, Any]:
        """Fetches live market quotes for all tracked tokens in batch with strictly bounded reconnect."""
        reconnected = False
        if not self.is_authenticated or not self.jwt_token:
            if not _allow_reconnect or not self._reconnect_without_prefetch():
                return self.cached_quotes
            reconnected = True

        now = time.time()
        # Cache for 2 seconds to avoid excessive rate-limiting
        with self._quotes_lock:
            if self.cached_quotes and (now - self.last_fetch_time) < 2.0:
                return dict(self.cached_quotes)

        tokens = [v["token"] for v in TOKEN_MAP.values()]
        batches = [tokens[i:i + 40] for i in range(0, len(tokens), 40)]
        max_attempts = 2 if (_allow_reconnect and not reconnected) else 1

        for attempt in range(max_attempts):
            try:
                batch_updates: Dict[str, Any] = {}
                for b in batches:
                    url = f"{self.BASE_URL}/rest/secure/angelbroking/market/v1/quote/"
                    payload = json.dumps({
                        "mode": "FULL",
                        "exchangeTokens": {"NSE": b}
                    }).encode("utf-8")

                    req = urllib.request.Request(url, data=payload, headers=self._headers(authenticated=True))
                    with urllib.request.urlopen(req, timeout=10) as response:
                        res = json.loads(response.read().decode("utf-8"))

                    if res.get("status"):
                        fetched = res.get("data", {}).get("fetched", [])
                        for item in fetched:
                            raw_sym = item.get("tradingSymbol", "")
                            sym = raw_sym.replace("-EQ", "")
                            batch_updates[sym] = item
                            batch_updates[raw_sym] = item
                            if sym == "Nifty 50":
                                batch_updates["NIFTY 50"] = item
                            elif sym == "Nifty Bank":
                                batch_updates["BANKNIFTY"] = item
                            elif sym == "Nifty Fin Service":
                                batch_updates["FINNIFTY"] = item
                            elif sym == "NIFTY MID SELECT":
                                batch_updates["MIDCPNIFTY"] = item
                            elif sym == "India VIX":
                                batch_updates["INDIA VIX"] = item

                with self._quotes_lock:
                    self.cached_quotes.update(batch_updates)
                    self.last_fetch_time = now
                    return dict(self.cached_quotes)
            except urllib.error.HTTPError as he:
                body_snippet = self._read_http_error_body(he)
                if he.code == 401:
                    print("[!] Angel One HTTP 401 session expired on quote fetch.")
                    self._record_auth_error(
                        operation="fetch_live_quotes",
                        http_status=401,
                        error_code="HTTP_401",
                        message=body_snippet or "Angel One HTTP 401 session expired.",
                    )
                    self._retire_session_secrets()
                    self.is_authenticated = False
                    self.jwt_token = None
                    self.invalidate_universe_cache()
                    if attempt == 0 and _allow_reconnect and not reconnected and self._reconnect_without_prefetch():
                        reconnected = True
                        continue
                elif he.code == 403:
                    self._record_rest_error(
                        operation="fetch_live_quotes",
                        category="REST_FORBIDDEN",
                        endpoint="/rest/secure/angelbroking/market/v1/quote/",
                        http_status=403,
                        error_code="HTTP_403",
                        message=body_snippet or "Angel One HTTP 403 Forbidden on quote fetch.",
                    )
                    print("[!] Angel One HTTP 403 Forbidden on quote fetch (JWT retained).")
                else:
                    self._record_rest_error(
                        operation="fetch_live_quotes",
                        category="RATE_LIMITED" if he.code == 429 else "HTTP_ERROR",
                        endpoint="/rest/secure/angelbroking/market/v1/quote/",
                        http_status=int(he.code),
                        error_code=f"HTTP_{he.code}",
                        message=body_snippet or f"Angel One HTTP {he.code} on quote fetch.",
                    )
                    print(f"[!] HTTP error fetching live quotes from Angel One: HTTP {he.code}")
                with self._quotes_lock:
                    return dict(self.cached_quotes)
            except Exception as e:
                self._record_rest_error(
                    operation="fetch_live_quotes",
                    category="NETWORK_ERROR",
                    message=str(e),
                )
                print(f"[!] Error fetching live quotes from Angel One: {self._redact(e)}")
                with self._quotes_lock:
                    return dict(self.cached_quotes)

        with self._quotes_lock:
            return dict(self.cached_quotes)

    INTERVAL_MAP = {
        "1m": "ONE_MINUTE", "1min": "ONE_MINUTE", "ONE_MINUTE": "ONE_MINUTE",
        "3m": "THREE_MINUTE", "3min": "THREE_MINUTE", "THREE_MINUTE": "THREE_MINUTE",
        "5m": "FIVE_MINUTE", "5min": "FIVE_MINUTE", "FIVE_MINUTE": "FIVE_MINUTE",
        "10m": "TEN_MINUTE", "TEN_MINUTE": "TEN_MINUTE",
        "15m": "FIFTEEN_MINUTE", "15min": "FIFTEEN_MINUTE", "FIFTEEN_MINUTE": "FIFTEEN_MINUTE",
        "30m": "THIRTY_MINUTE", "THIRTY_MINUTE": "THIRTY_MINUTE",
        "1h": "ONE_HOUR", "ONE_HOUR": "ONE_HOUR",
        "1d": "ONE_DAY", "1D": "ONE_DAY", "D": "ONE_DAY", "ONE_DAY": "ONE_DAY"
    }

    def fetch_historical_candles(
        self,
        token: str,
        exchange: str = "NSE",
        interval: str = "ONE_DAY",
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        current_exchange_time: Optional[datetime] = None,
        _allow_reconnect: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Fetches genuine historical OHLCV candles from Angel One historical API:
        POST /rest/secure/angelbroking/historical/v1/getCandleData
        Guarantees:
        - Normalizes interval strings to Angel One standard format.
        - Accurately distinguishes completed (is_closed=True, HISTORICAL) from forming (is_closed=False, LIVE) bars.
        - Handles token expiration (reconnects when _allow_reconnect=True) and rate limits safely.
        - Returns [] with no fabricated data on failure.
        """
        if not self.is_authenticated or not self.jwt_token:
            if not _allow_reconnect or not self._reconnect_without_prefetch():
                return []

        if interval in ("15s", "15sec", "15_SECOND"):
            print("[!] Angel One SmartAPI getCandleData does NOT support 15-second intervals. 15s candles must be built from timestamped live ticks.")
            return []

        api_interval = self.INTERVAL_MAP.get(interval, "ONE_DAY")
        now = datetime.now()
        to_str = to_date or now.strftime("%Y-%m-%d %H:%M")
        if not from_date:
            from_dt = now.replace(hour=9, minute=15) if "MINUTE" in api_interval else datetime.fromtimestamp(now.timestamp() - 60 * 86400)
            from_str = from_dt.strftime("%Y-%m-%d %H:%M")
        else:
            from_str = from_date

        def _fetch_http_candles() -> List[Dict[str, Any]]:
            class _CandleFetchErr(Exception):
                def __init__(self, msg: str, http_status: Optional[int] = None, error_code: str = "") -> None:
                    super().__init__(msg)
                    self.http_status = http_status
                    self.error_code = error_code

            url = f"{self.BASE_URL}/rest/secure/angelbroking/historical/v1/getCandleData"
            payload = json.dumps({
                "exchange": exchange,
                "symboltoken": str(token),
                "interval": api_interval,
                "fromdate": from_str,
                "todate": to_str,
            }).encode("utf-8")

            try:
                req = urllib.request.Request(url, data=payload, headers=self._headers(authenticated=True))
                with urllib.request.urlopen(req, timeout=10) as response:
                    res = json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as he:
                body_snippet = self._read_http_error_body(he)
                raise _CandleFetchErr(
                    body_snippet or f"Angel One HTTP {he.code} on getCandleData.",
                    http_status=int(he.code),
                    error_code=f"HTTP_{he.code}",
                ) from he
            except Exception as e:
                raise _CandleFetchErr(str(e), http_status=None, error_code="NETWORK_ERROR") from e

            errorcode = str(res.get("errorcode") or "").strip()
            if errorcode in ("AG8001", "AG8002"):
                if _allow_reconnect and self._reconnect_without_prefetch():
                    req2 = urllib.request.Request(url, data=payload, headers=self._headers(authenticated=True))
                    with urllib.request.urlopen(req2, timeout=10) as resp2:
                        res = json.loads(resp2.read().decode("utf-8"))
                    errorcode = str(res.get("errorcode") or "").strip()
                if errorcode in ("AG8001", "AG8002"):
                    raise _CandleFetchErr(
                        str(res.get("message") or f"Angel One JWT expired ({errorcode})."),
                        http_status=401,
                        error_code=errorcode,
                    )
            elif errorcode == "AB1004":
                raise _CandleFetchErr(
                    str(res.get("message") or "Angel One historical candle rate limit reached."),
                    http_status=200,
                    error_code="AB1004",
                )

            if res.get("status") and "data" in res and res["data"]:
                candles = []
                now_ist = current_exchange_time or IndianMarketSessionClock.now_ist()
                for row in res["data"]:
                    ts_str = str(row[0])
                    try:
                        if "T" in ts_str:
                            dt_bar = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                        else:
                            dt_bar = datetime.strptime(ts_str[:16], "%Y-%m-%d %H:%M")
                    except Exception:
                        dt_bar = now_ist

                    dt_bar_ist = IndianMarketSessionClock.to_ist(dt_bar)
                    is_closed, end_dt = determine_candle_closure(dt_bar_ist, interval, current_exchange_time=now_ist)
                    candle_status = DataStatus.HISTORICAL if is_closed else DataStatus.LIVE

                    candles.append({
                        "timestamp": ts_str,
                        "start_time": dt_bar_ist.isoformat(),
                        "end_time": end_dt.isoformat(),
                        "open": float(row[1]),
                        "high": float(row[2]),
                        "low": float(row[3]),
                        "close": float(row[4]),
                        "volume": int(row[5]) if row[5] is not None else 0,
                        "is_closed": is_closed,
                        "timeframe": interval,
                        "candle_status": candle_status,
                    })
                return candles
            return []

        if self._candle_scheduler is not None:
            cache_key = CandleCacheKey(
                provider="angel_one",
                exchange=exchange,
                symbol=str(token),
                token=str(token),
                timeframe=api_interval,
            )
            sched_res = self._candle_scheduler.acquire_candles(
                cache_key,
                _fetch_http_candles,
                from_date=from_str,
                to_date=to_str,
            )
            if sched_res.error_category:
                if sched_res.auth_invalidated or sched_res.error_code in ("AG8001", "AG8002", "HTTP_401"):
                    print(f"[!] Angel One JWT expired ({sched_res.error_code}).")
                    self._record_auth_error(
                        operation="fetch_historical_candles",
                        http_status=401 if sched_res.error_code == "HTTP_401" else 200,
                        error_code=sched_res.error_code,
                        message=sched_res.error_message or "Angel One REST auth expired.",
                    )
                    self._retire_session_secrets()
                    self.jwt_token = ""
                    self.is_authenticated = False
                    self.invalidate_universe_cache()
                else:
                    cat = "RATE_LIMITED" if sched_res.error_code == "AB1004" else (
                        "NETWORK_ERROR" if sched_res.error_category == "NETWORK_OR_UNKNOWN" else sched_res.error_category
                    )
                    self._record_rest_error(
                        operation="fetch_historical_candles",
                        category=cat,
                        endpoint="/rest/secure/angelbroking/historical/v1/getCandleData",
                        http_status=403 if sched_res.error_category == "REST_FORBIDDEN" else 200,
                        error_code=sched_res.error_code,
                        message=sched_res.error_message or "",
                    )
                return []
            return sched_res.candles

        try:
            return _fetch_http_candles()
        except Exception as exc:
            http_st = getattr(exc, "http_status", None)
            err_cd = str(getattr(exc, "error_code", "") or "")
            msg = str(exc)
            if err_cd in ("AG8001", "AG8002") or http_st == 401:
                print(f"[!] Angel One JWT expired ({err_cd or 'HTTP_401'}).")
                self._record_auth_error(
                    operation="fetch_historical_candles",
                    http_status=200 if err_cd in ("AG8001", "AG8002") else 401,
                    error_code=err_cd or "HTTP_401",
                    message=msg,
                )
                self._retire_session_secrets()
                self.jwt_token = ""
                self.is_authenticated = False
                self.invalidate_universe_cache()
            elif http_st == 403:
                self._record_rest_error(
                    operation="fetch_historical_candles",
                    category="REST_FORBIDDEN",
                    endpoint="/rest/secure/angelbroking/historical/v1/getCandleData",
                    http_status=403,
                    error_code="HTTP_403",
                    message=msg,
                )
            elif err_cd == "AB1004":
                self._record_rest_error(
                    operation="fetch_historical_candles",
                    category="RATE_LIMITED",
                    http_status=200,
                    error_code="AB1004",
                    message=msg,
                )
                print(f"[!] Angel One rate limit reached for token {token}.")
            else:
                self._record_rest_error(
                    operation="fetch_historical_candles",
                    category="NETWORK_ERROR" if http_st is None else ("RATE_LIMITED" if http_st == 429 else "HTTP_ERROR"),
                    endpoint="/rest/secure/angelbroking/historical/v1/getCandleData",
                    http_status=http_st,
                    error_code=err_cd or (f"HTTP_{http_st}" if http_st else None),
                    message=msg,
                )
                print(f"[!] Error fetching historical candles from Angel One for token {token}: {self._redact(msg)}")
            return []

    def get_indices(
        self,
        _allow_reconnect: bool = True,
        allow_rest_fetch: bool = True,
        market_data_status: Optional[str] = None,
        market_session_status: Optional[str] = None,
        freshness_status: Optional[str] = None,
        age_seconds: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """
        Return index levels with explicit market-data presentation metadata:
        LIVE, LAST_RECEIVED, LAST_CLOSE, STALE, or UNAVAILABLE.
        Never fabricates prices or promotes closed/last-received prices to LIVE.
        """
        if allow_rest_fetch:
            with self._quotes_lock:
                has_recent = bool(self.cached_quotes) and (time.time() - self.last_fetch_time) < 2.0
            if not has_recent:
                self.fetch_live_quotes(_allow_reconnect=_allow_reconnect)

        with self._quotes_lock:
            quotes_snap = dict(self.cached_quotes)

        now_iso = datetime.now().isoformat()

        def _build_idx(key: str, is_vix: bool = False) -> Dict[str, Any]:
            q = quotes_snap.get(key, {})
            has_val = bool(q and q.get("ltp") is not None and float(q.get("ltp") or 0) > 0)
            if not has_val:
                return {
                    "symbol": key,
                    "value": None,
                    "previous_close": None,
                    "change_pts": None,
                    "change_pct": None,
                    "is_positive": None,
                    "data_status": DataStatus.UNAVAILABLE,
                    "presentation_status": DataStatus.UNAVAILABLE,
                    "price_classification": "UNAVAILABLE",
                    "data_source": "NONE",
                    "source": "NONE",
                    "source_timestamp": None,
                    "receipt_timestamp": None,
                    "market_session_status": market_session_status or "UNKNOWN",
                    "freshness_status": "UNAVAILABLE",
                    "age_seconds": None,
                    "is_live": False,
                    "volume": None,
                    "volume_status": "NOT_APPLICABLE_FOR_SPOT_INDEX",
                    "last_updated_at": now_iso,
                }

            ltp = float(q["ltp"])
            close_raw = q.get("close")
            prev_close = float(close_raw) if close_raw is not None and float(close_raw) > 0 else None
            if prev_close is not None:
                pts: Optional[float] = round(ltp - prev_close, 2)
                pct: Optional[float] = round(((ltp - prev_close) / prev_close) * 100.0, 2)
            elif q.get("percentChange") is not None:
                pct = float(q["percentChange"])
                pts = None
            else:
                pts = None
                pct = None

            raw_source = q.get("data_source") or "REST_SNAPSHOT"
            if market_data_status == DataStatus.LIVE and raw_source == "WEBSOCKET_V2":
                pres_status = DataStatus.LIVE
                classification = "LIVE"
            elif market_data_status == "LAST_CLOSE":
                pres_status = "LAST_CLOSE"
                classification = "LAST_KNOWN_SNAPSHOT"
            elif market_data_status in ("LAST_RECEIVED", "OUTSIDE_TRADING_HOURS", "REST_SNAPSHOT"):
                pres_status = "LAST_RECEIVED"
                classification = "LAST_KNOWN_SNAPSHOT"
            elif market_data_status == "STALE":
                pres_status = "STALE"
                classification = "LAST_KNOWN_SNAPSHOT"
            elif raw_source == "WEBSOCKET_V2" and market_data_status is None:
                pres_status = "LAST_RECEIVED"
                classification = "LAST_KNOWN_SNAPSHOT"
            else:
                pres_status = market_data_status or "LAST_RECEIVED"
                classification = "LAST_KNOWN_SNAPSHOT" if pres_status != DataStatus.LIVE else "LIVE"

            source_ts = q.get("exchange_timestamp_utc") or q.get("rest_timestamp_utc")
            receipt_ts = q.get("received_at_utc")
            res: Dict[str, Any] = {
                "symbol": key,
                "value": ltp,
                "previous_close": prev_close,
                "change_pts": pts,
                "change_pct": pct,
                "is_positive": (pct >= 0) if pct is not None else None,
                "data_status": pres_status,
                "presentation_status": pres_status,
                "price_classification": classification,
                "data_source": raw_source,
                "source": raw_source,
                "source_timestamp": source_ts,
                "receipt_timestamp": receipt_ts,
                "exchange_timestamp_utc": q.get("exchange_timestamp_utc"),
                "received_at_utc": receipt_ts,
                "market_session_status": market_session_status or "UNKNOWN",
                "freshness_status": freshness_status or ("FRESH" if pres_status == DataStatus.LIVE else "UNAVAILABLE"),
                "age_seconds": age_seconds,
                "is_live": pres_status == DataStatus.LIVE,
                "volume": None,
                "volume_status": "NOT_APPLICABLE_FOR_SPOT_INDEX",
                "last_updated_at": now_iso,
            }
            if is_vix:
                res["status"] = "Normal Volatility" if ltp < 18 else "Elevated Volatility"
            return res

        return [
            _build_idx("NIFTY 50"),
            _build_idx("BANKNIFTY"),
            _build_idx("FINNIFTY"),
            _build_idx("MIDCPNIFTY"),
            _build_idx("INDIA VIX", is_vix=True),
        ]

    def _seal_returned_stock_records(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        sealed_out: List[Dict[str, Any]] = []
        for rec in records:
            item = dict(rec)
            item["_provenance_seal"] = issue_provenance_seal(
                self, "BROKER_QUOTE", symbol=item["symbol"], record=item
            )
            sealed_out.append(item)
        return sealed_out

    def get_all_stocks(self, _allow_reconnect: bool = True) -> List[Dict[str, Any]]:
        """
        Returns stock records populated with genuine broker quote data from Angel One.
        Uses single-flight coalescing and a bounded TTL cache so concurrent callers do
        not issue duplicate sequential candle-fetch storms.
        Does NOT fabricate synthetic candles, RSI, PCR, or option recommendations.
        """
        waiter: Optional[_InflightUniverseFetch] = None
        leader: Optional[_InflightUniverseFetch] = None

        with self._universe_lock:
            now_mono = time.monotonic()
            with self._quotes_lock:
                has_quotes = bool(self.cached_quotes)
            if (
                self._universe_cache is not None
                and self.is_authenticated
                and has_quotes
                and (now_mono - self._universe_cache_at) < self._universe_cache_ttl_sec
            ):
                return self._seal_returned_stock_records(self._universe_cache)
            if self._universe_inflight is not None:
                waiter = self._universe_inflight
            else:
                leader = _InflightUniverseFetch()
                self._universe_inflight = leader

        if waiter is not None:
            finished = waiter.event.wait(timeout=30.0)
            if not finished or not self.is_authenticated:
                return []
            return self._seal_returned_stock_records(waiter.result)

        assert leader is not None
        stocks_result: List[Dict[str, Any]] = []
        try:
            self.fetch_live_quotes(_allow_reconnect=_allow_reconnect)
            if not self.is_authenticated:
                return []

            with self._quotes_lock:
                quotes_snapshot = dict(self.cached_quotes)
            if not quotes_snapshot:
                return []

            now_iso = datetime.now().isoformat()

            # Pre-warm missing ONE_DAY historical candles with bounded concurrency and a 20s deadline
            # so cold-start universe fetches do not exceed the 30s single-flight waiter timeout.
            now_mono_c = time.monotonic()
            uncached_tokens: List[str] = []
            for sym, meta in TOKEN_MAP.items():
                if meta.get("is_index"):
                    continue
                live_q = quotes_snapshot.get(sym) or quotes_snapshot.get(sym + "-EQ")
                if not live_q or not live_q.get("ltp"):
                    continue
                tok = meta.get("token")
                if not tok:
                    continue
                cached_entry = self._daily_candle_cache.get(str(tok))
                if not (cached_entry and (now_mono_c - cached_entry[0]) < self._daily_candle_ttl_sec):
                    uncached_tokens.append(str(tok))

            if uncached_tokens:
                from concurrent.futures import ThreadPoolExecutor, as_completed
                deadline = time.monotonic() + 20.0

                def _fetch_one(tok_str: str) -> Tuple[str, List[Dict[str, Any]]]:
                    if not self.is_authenticated or time.monotonic() >= deadline:
                        return tok_str, []
                    err_cat = (self.last_rest_error or {}).get("category")
                    if err_cat in ("REST_FORBIDDEN", "RATE_LIMITED"):
                        return tok_str, []
                    return tok_str, self.fetch_historical_candles(
                        token=tok_str,
                        exchange="NSE",
                        interval="ONE_DAY",
                        _allow_reconnect=_allow_reconnect,
                    )

                with ThreadPoolExecutor(max_workers=3) as pool:
                    futures = [pool.submit(_fetch_one, t) for t in uncached_tokens]
                    for fut in as_completed(futures):
                        try:
                            tok_str, fetched_candles = fut.result(timeout=max(0.1, deadline - time.monotonic()))
                            if fetched_candles:
                                self._daily_candle_cache[tok_str] = (
                                    time.monotonic(),
                                    [dict(c) for c in fetched_candles],
                                )
                        except Exception:
                            pass

            for sym, meta in TOKEN_MAP.items():
                if not self.is_authenticated:
                    break
                if meta.get("is_index"):
                    continue

                live_q = quotes_snapshot.get(sym) or quotes_snapshot.get(sym + "-EQ")
                if not live_q or not live_q.get("ltp"):
                    continue

                live_ltp = float(live_q["ltp"])
                live_vol = int(live_q.get("tradeVolume") or 0)
                live_pct = float(live_q.get("percentChange") or 0.0)
                lot_size = meta.get("lot_size", 250)

                stock_record: Dict[str, Any] = {}
                stock_record["symbol"] = sym
                stock_record["name"] = meta.get("name", sym)
                stock_record["category"] = meta.get("category", "F&O / LargeCap")
                stock_record["provider_name"] = "ANGEL_ONE"
                stock_record["_provenance_seal"] = issue_provenance_seal(
                    self, "BROKER_QUOTE", symbol=sym, record=stock_record
                )
                stock_record["lot_size"] = lot_size
                stock_record["cmp"] = live_ltp
                stock_record["live_change_pct"] = live_pct
                stock_record["volume"] = live_vol
                stock_record["volume_status"] = DataStatus.LIVE
                stock_record["data_status"] = DataStatus.LIVE
                stock_record["last_updated_at"] = now_iso
                stock_record["days_to_earnings"] = None
                stock_record["days_to_expiry"] = None

                # Genuine historical candles fetched/cached if available
                token = meta.get("token")
                real_candles = []
                if token:
                    now_mono_c = time.monotonic()
                    cached_entry = self._daily_candle_cache.get(str(token))
                    if cached_entry and (now_mono_c - cached_entry[0]) < self._daily_candle_ttl_sec:
                        real_candles = [dict(c) for c in cached_entry[1]]
                    else:
                        fetched_candles = self.fetch_historical_candles(
                            token=token,
                            exchange="NSE",
                            interval="ONE_DAY",
                            _allow_reconnect=_allow_reconnect,
                        )
                        if fetched_candles:
                            self._daily_candle_cache[str(token)] = (
                                now_mono_c,
                                [dict(c) for c in fetched_candles],
                            )
                            real_candles = fetched_candles
                if real_candles:
                    real_candles.append({
                        "timestamp": now_iso,
                        "open": float(live_q.get("open") or live_ltp),
                        "high": float(live_q.get("high") or live_ltp),
                        "low": float(live_q.get("low") or live_ltp),
                        "close": live_ltp,
                        "volume": live_vol,
                        "candle_status": "INCOMPLETE_LIVE_BAR"
                    })
                    stock_record["candles"] = real_candles
                    stock_record["candle_status"] = DataStatus.HISTORICAL
                else:
                    # If historical candles are not yet loaded from broker, leave empty with UNAVAILABLE status
                    # NEVER fabricate synthetic candles!
                    stock_record["candles"] = []
                    stock_record["candle_status"] = DataStatus.UNAVAILABLE

                # Quantitative fields must be calculated by the deterministic technicals engine, NOT fabricated
                stock_record["rvol"] = None
                stock_record["pcr"] = None
                stock_record["rsi"] = None
                stock_record["strategy_name"] = None
                stock_record["timeframe"] = "INTRADAY"
                stock_record["option_recommendation"] = None
                stock_record["option_chain"] = None
                stock_record["option_chain_status"] = DataStatus.UNAVAILABLE
                stock_record["option_chain_provenance"] = DataStatus.UNAVAILABLE
                stock_record["fundamentals"] = {
                    "symbol": sym,
                    "is_banking": "Bank" in stock_record["category"],
                    "status": DataStatus.UNAVAILABLE,
                    "data_status": DataStatus.UNAVAILABLE,
                    "source": "ANGEL_ONE_UNAVAILABLE",
                    "is_available": False,
                    "reason": "Broker API does not provide verified fundamental financial statements.",
                }
                stock_record["fundamentals_status"] = DataStatus.UNAVAILABLE

                stocks_result.append(stock_record)

            if not self.is_authenticated:
                stocks_result = []
            return stocks_result
        finally:
            leader.result = [dict(item) for item in stocks_result] if self.is_authenticated else []
            with self._universe_lock:
                with self._quotes_lock:
                    has_quotes_after = bool(self.cached_quotes)
                if stocks_result and self.is_authenticated and has_quotes_after:
                    self._universe_cache = [dict(item) for item in stocks_result]
                    self._universe_cache_at = time.monotonic()
                else:
                    self._universe_cache = None
                    self._universe_cache_at = 0.0
                if self._universe_inflight is leader:
                    self._universe_inflight = None
            leader.event.set()

    def get_quote(self, symbol: str, _allow_reconnect: bool = True) -> Dict[str, Any]:
        self.fetch_live_quotes(_allow_reconnect=_allow_reconnect)
        q = self.cached_quotes.get(symbol)
        now_iso = datetime.now().isoformat()
        is_idx = any(meta.get("is_index") for s, meta in TOKEN_MAP.items() if s == symbol)
        if q and q.get("ltp"):
            return {
                "symbol": symbol,
                "ltp": float(q.get("ltp")),
                "open": float(q.get("open") or q.get("ltp")),
                "high": float(q.get("high") or q.get("ltp")),
                "low": float(q.get("low") or q.get("ltp")),
                "volume": None if is_idx else int(q.get("tradeVolume") or 0),
                "volume_status": "NOT_APPLICABLE_FOR_SPOT_INDEX" if is_idx else DataStatus.LIVE,
                "change_pct": float(q.get("percentChange") or 0.0),
                "data_status": DataStatus.LIVE,
                "last_updated_at": now_iso
            }
        return {
            "symbol": symbol,
            "data_status": DataStatus.UNAVAILABLE,
            "last_updated_at": now_iso
        }

    def get_candles(self, symbol: str, interval: str = "ONE_DAY", limit: int = 60) -> List[Dict[str, Any]]:
        meta = TOKEN_MAP.get(symbol)
        if meta and meta.get("token"):
            return self.fetch_historical_candles(token=meta["token"], exchange="NSE", interval=interval)[-limit:]
        return []

    def get_fundamentals(self, symbol: str) -> Dict[str, Any]:
        """Return explicit unavailable fundamental state in live Angel One mode."""
        return {
            "symbol": symbol,
            "status": DataStatus.UNAVAILABLE,
            "data_status": DataStatus.UNAVAILABLE,
            "source": "ANGEL_ONE_UNAVAILABLE",
            "is_available": False,
            "reason": "Angel One SmartAPI does not provide verified fundamental financial statements.",
        }

    def get_option_chain(self, symbol: str, expiry: Optional[str] = None) -> Optional[Dict[float, Dict[str, Any]]]:
        """Return None when live broker option chain data is unavailable (never substitute sample fixtures)."""
        return None

    def get_live_positions(self, _allow_reconnect: bool = True) -> Dict[str, Any]:
        """Fetches the user's real live positions and today's PnL from Angel One with bounded single reconnect."""
        empty_positions = {
            "positions": [],
            "total_pnl": 0.0,
            "realised_pnl": 0.0,
            "unrealised_pnl": 0.0,
            "has_live_positions": False,
        }
        reconnected = False
        if not self.is_authenticated or not self.jwt_token:
            if not _allow_reconnect or not self._reconnect_without_prefetch():
                return empty_positions
            reconnected = True

        res = None
        max_attempts = 2 if (_allow_reconnect and not reconnected) else 1
        for attempt in range(max_attempts):
            try:
                url = f"{self.BASE_URL}/rest/secure/angelbroking/order/v1/getPosition"
                req = urllib.request.Request(url, headers=self._headers(authenticated=True))
                with urllib.request.urlopen(req, timeout=10) as response:
                    res = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as he:
                body_snippet = self._read_http_error_body(he)
                if he.code == 401:
                    print("[!] Angel One HTTP 401 on getPosition.")
                    self._record_auth_error(
                        operation="get_live_positions",
                        http_status=401,
                        error_code="HTTP_401",
                        message=body_snippet or "Angel One HTTP 401 on getPosition.",
                    )
                    self._retire_session_secrets()
                    self.is_authenticated = False
                    self.jwt_token = None
                    if attempt == 0 and _allow_reconnect and not reconnected and self._reconnect_without_prefetch():
                        reconnected = True
                        continue
                elif he.code == 403:
                    self._record_rest_error(
                        operation="get_live_positions",
                        category="REST_FORBIDDEN",
                        endpoint="/rest/secure/angelbroking/order/v1/getPosition",
                        http_status=403,
                        error_code="HTTP_403",
                        message=body_snippet or "Angel One HTTP 403 Forbidden on getPosition.",
                    )
                return empty_positions
            except Exception as e:
                print(f"[!] Error fetching live positions from Angel One: {self._redact(e)}")
                return empty_positions

        if not isinstance(res, dict):
            return empty_positions

        try:
            if res.get("status") and res.get("data"):
                raw_positions = res.get("data") or []
                parsed_positions = []
                total_realised = 0.0
                total_unrealised = 0.0

                for item in raw_positions:
                    net_qty = int(item.get("netqty", 0))
                    realised = float(item.get("realised", 0.0) or item.get("netvalue", 0.0))
                    unrealised = float(item.get("unrealised", 0.0))
                    pnl = float(item.get("pnl", 0.0) or realised)
                    buy_avg = float(item.get("buyavgprice", 0.0) or item.get("totalbuyavgprice", 0.0))
                    sell_avg = float(item.get("sellavgprice", 0.0) or item.get("totalsellavgprice", 0.0))
                    ltp = float(item.get("ltp", 0.0))
                    lotsize = int(item.get("lotsize", 1))

                    total_realised += realised
                    total_unrealised += unrealised

                    is_open = (net_qty != 0)
                    status_text = "OPEN HOLD" if is_open else "CLOSED (All Targets Hit)"
                    
                    parsed_positions.append({
                        "symbol": item.get("symbolname", item.get("tradingsymbol")),
                        "tradingsymbol": item.get("tradingsymbol"),
                        "instrument": item.get("instrumenttype", "EQ"),
                        "product": item.get("producttype", "INTRADAY"),
                        "exchange": item.get("exchange", "NSE"),
                        "lotsize": lotsize,
                        "net_qty": net_qty,
                        "is_open": is_open,
                        "buy_price": buy_avg,
                        "sell_price": sell_avg,
                        "ltp": ltp,
                        "pnl": pnl,
                        "realised": realised,
                        "unrealised": unrealised,
                        "status": status_text,
                        "strike": item.get("strikeprice"),
                        "option_type": item.get("optiontype"),
                        "advice": "Trade successfully executed and closed. Target profit locked." if not is_open else "Active holding. Trail stop loss at cost."
                    })

                return {
                    "positions": parsed_positions,
                    "total_pnl": round(total_realised + total_unrealised, 2),
                    "realised_pnl": round(total_realised, 2),
                    "unrealised_pnl": round(total_unrealised, 2),
                    "has_live_positions": True
                }
            return empty_positions
        except Exception as e:
            print(f"[!] Error parsing live positions from Angel One: {self._redact(e)}")
            return empty_positions
