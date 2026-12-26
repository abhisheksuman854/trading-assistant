"""Read-only Zerodha Kite Personal API adapter (portfolio holdings & positions, ₹0 tier)."""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from backend.app.brokers.capabilities import ZERODHA_DESCRIPTOR, CapabilityState
from backend.app.brokers.contracts import (
    ConnectionState,
    DataProvenance,
    InstrumentIdentity,
    MarketQuote,
    OhlcvCandle,
    OpenPosition,
    PortfolioHolding,
    ProviderId,
)

HttpRequester = Callable[[str, str, Dict[str, str], Optional[bytes]], Tuple[int, bytes]]


def _default_http_requester(
    method: str,
    url: str,
    headers: Dict[str, str],
    body: Optional[bytes] = None,
) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as err:
        return int(err.code), err.read() if err.fp else b""


def _opt_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return float(value)


def _opt_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return int(value)


def _parse_iso_datetime(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def _parse_iso_date(value: Any) -> Optional[date]:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


class ZerodhaBrokerAdapter:
    """
    Read-only Zerodha Kite Connect v3 adapter scoped to free Personal API portfolio endpoints.
    Construction and status inspection perform zero network calls or automatic authentication.
    """

    BASE_URL = "https://api.kite.trade"
    LOGIN_URL = "https://kite.zerodha.com/connect/login"
    CALLBACK_PATH = "/api/brokers/zerodha/callback"
    DEFAULT_REDIRECT_URL = "http://127.0.0.1:8000/api/brokers/zerodha/callback"
    provider_id: ProviderId = ProviderId.ZERODHA

    def __init__(
        self,
        client: Any = None,
        environ: Optional[Mapping[str, str]] = None,
        http_requester: Optional[HttpRequester] = None,
        access_token: Optional[str] = None,
    ) -> None:
        self._client = client
        self._environ = environ if environ is not None else os.environ
        self._http_requester = http_requester or _default_http_requester
        self._api_key = str(
            self._environ.get("KITE_API_KEY") or self._environ.get("ZERODHA_API_KEY") or ""
        ).strip()
        self._api_secret = str(
            self._environ.get("KITE_API_SECRET") or self._environ.get("ZERODHA_API_SECRET") or ""
        ).strip()
        env_token = str(
            self._environ.get("KITE_ACCESS_TOKEN") or self._environ.get("ZERODHA_ACCESS_TOKEN") or ""
        ).strip()
        self._access_token: Optional[str] = (access_token or env_token) or None
        self._auth_expired = False
        self._pending_login_state: Optional[str] = None
        self._pending_login_expires_at: float = 0.0
        self._last_authenticated_at: Optional[str] = None

    def active_secrets(self) -> List[str]:
        """Return active in-memory secrets for redaction without exposing them."""
        return [s for s in (self._api_secret, self._access_token) if s]

    def resolve_redirect_url(self) -> Tuple[bool, Optional[str], str]:
        """Validate explicit backend-configured Zerodha redirect URL (never derived from request headers)."""
        raw = str(
            self._environ.get("KITE_REDIRECT_URL")
            or self._environ.get("ZERODHA_REDIRECT_URL")
            or self.DEFAULT_REDIRECT_URL
        ).strip()
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
            return False, None, "Invalid Zerodha redirect URL: scheme and host are required."
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            return False, None, "Invalid Zerodha redirect URL: credentials, query, and fragments are forbidden."
        if parsed.path != self.CALLBACK_PATH:
            return False, None, f"Invalid Zerodha redirect URL: path must be '{self.CALLBACK_PATH}'."
        host_low = parsed.hostname.lower()
        if parsed.scheme == "http" and host_low not in {"127.0.0.1", "localhost", "::1"}:
            return False, None, "Invalid Zerodha redirect URL: http scheme is restricted to loopback hosts."
        return True, raw, "OK"

    def _auth_headers(self) -> Dict[str, str]:
        return {
            "X-Kite-Version": "3",
            "Authorization": f"token {self._api_key}:{self._access_token}",
        }

    def build_login_url(self, *, include_state: bool = False) -> str:
        """Return the official Kite Connect v3 login URL only when api_key is configured."""
        if not self._api_key:
            raise ValueError("KITE_API_KEY is not configured.")
        url = f"{self.LOGIN_URL}?v=3&api_key={urllib.parse.quote(self._api_key, safe='')}"
        if include_state:
            state = secrets.token_urlsafe(24)
            self._pending_login_state = state
            self._pending_login_expires_at = time.monotonic() + 600.0
            redirect_params = urllib.parse.urlencode({"state": state})
            url += f"&redirect_params={urllib.parse.quote(redirect_params, safe='')}"
        return url

    def initiate_login(self) -> Dict[str, Any]:
        """Generate a CSRF-bound login URL when both api_key and api_secret are configured."""
        if not self._api_key or not self._api_secret:
            return {
                "status": ConnectionState.NOT_CONFIGURED.value,
                "login_url": None,
                "redirect_url": None,
                "reason": "Zerodha KITE_API_KEY and KITE_API_SECRET must both be configured on the backend.",
            }
        redir_ok, redir_url, redir_err = self.resolve_redirect_url()
        if not redir_ok or not redir_url:
            return {
                "status": "INVALID_CONFIG",
                "login_url": None,
                "redirect_url": None,
                "reason": redir_err,
            }
        login_url = self.build_login_url(include_state=True)
        return {
            "status": "READY",
            "login_url": login_url,
            "redirect_url": redir_url,
            "state_issued": True,
            "reason": "Explicit user login required in browser; callback will validate single-use state.",
        }

    def handle_callback(
        self,
        *,
        request_token: Optional[str],
        state: Optional[str],
        status: Optional[str] = "success",
        action: Optional[str] = "login",
    ) -> Dict[str, Any]:
        """Validate Kite Connect callback parameters and CSRF state before exchanging request_token."""
        clean_status = str(status or "").strip().lower()
        if clean_status != "success":
            self._pending_login_state = None
            self._pending_login_expires_at = 0.0
            return {
                "status": ConnectionState.AUTH_REQUIRED.value,
                "authenticated": False,
                "reason": f"Zerodha login did not succeed (status={clean_status or 'missing'}).",
            }

        clean_action = str(action or "").strip().lower()
        if clean_action != "login":
            self._pending_login_state = None
            self._pending_login_expires_at = 0.0
            return {
                "status": "INVALID_REQUEST",
                "authenticated": False,
                "reason": f"Invalid or missing Zerodha callback action (action={clean_action or 'missing'}).",
            }

        clean_state = str(state or "").strip()
        expected_state = self._pending_login_state
        expires_at = self._pending_login_expires_at
        # Single-use state: consume immediately so replays are always rejected
        self._pending_login_state = None
        self._pending_login_expires_at = 0.0

        if not expected_state or not clean_state or time.monotonic() > expires_at:
            return {
                "status": "FORBIDDEN",
                "authenticated": False,
                "reason": "Unsolicited or expired Zerodha login callback rejected.",
            }
        if not hmac.compare_digest(clean_state, expected_state):
            return {
                "status": "FORBIDDEN",
                "authenticated": False,
                "reason": "Invalid Zerodha login callback state rejected.",
            }

        clean_req = str(request_token or "").strip()
        if not clean_req or len(clean_req) > 256 or any(ch.isspace() for ch in clean_req):
            return {
                "status": "INVALID_REQUEST",
                "authenticated": False,
                "reason": "Missing or invalid Zerodha request_token.",
            }
        return self.exchange_request_token(clean_req)

    def logout(self, *, revoke_broker_session: bool = False) -> Dict[str, Any]:
        """
        Clear the local in-memory Zerodha session token and pending login state.
        If revoke_broker_session=True is explicitly requested and credentials+token exist,
        also call Kite Connect DELETE /session/token to revoke the broker-side token.
        """
        token_to_revoke = self._access_token
        self._access_token = None
        self._pending_login_state = None
        self._pending_login_expires_at = 0.0
        self._auth_expired = False

        if not revoke_broker_session:
            return {
                "provider_id": self.provider_id.value,
                "status": "LOGGED_OUT",
                "session_scope": "LOCAL_ONLY",
                "broker_session_revoked": False,
                "authenticated": False,
                "data_connected": False,
                "reason": "Local in-memory TradeLens Zerodha session cleared. Broker-side Kite session was not revoked.",
            }

        if not self._api_key or not token_to_revoke:
            return {
                "provider_id": self.provider_id.value,
                "status": "LOGGED_OUT",
                "session_scope": "LOCAL_ONLY",
                "broker_session_revoked": False,
                "authenticated": False,
                "data_connected": False,
                "reason": "Local in-memory Zerodha session cleared; no active broker token was available to revoke.",
            }

        qs = urllib.parse.urlencode({"api_key": self._api_key, "access_token": token_to_revoke})
        try:
            status_code, raw_bytes = self._http_requester(
                "DELETE",
                f"{self.BASE_URL}/session/token?{qs}",
                {"X-Kite-Version": "3"},
                None,
            )
            payload = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
        except Exception:
            return {
                "provider_id": self.provider_id.value,
                "status": "LOGGED_OUT_LOCAL_ONLY",
                "session_scope": "LOCAL_ONLY",
                "broker_session_revoked": False,
                "authenticated": False,
                "data_connected": False,
                "reason": "Local in-memory Zerodha session cleared, but broker-side token revocation failed.",
            }

        revoked = status_code == 200 and isinstance(payload, dict) and payload.get("status") == "success"
        return {
            "provider_id": self.provider_id.value,
            "status": "LOGGED_OUT" if revoked else "LOGGED_OUT_LOCAL_ONLY",
            "session_scope": "BROKER_AND_LOCAL" if revoked else "LOCAL_ONLY",
            "broker_session_revoked": revoked,
            "authenticated": False,
            "data_connected": False,
            "reason": (
                "Local in-memory session cleared and broker-side Kite access token revoked."
                if revoked
                else f"Local in-memory session cleared, but broker-side revocation failed (HTTP {status_code})."
            ),
        }

    def exchange_request_token(self, request_token: str) -> Dict[str, Any]:
        """Explicitly exchange a one-time request_token for a daily access_token (never auto-invoked)."""
        clean_req = str(request_token or "").strip()
        if not clean_req or not self._api_key or not self._api_secret:
            return {
                "status": ConnectionState.NOT_CONFIGURED.value,
                "authenticated": False,
                "reason": "Zerodha api_key, api_secret, and request_token are required.",
            }
        checksum = hashlib.sha256(f"{self._api_key}{clean_req}{self._api_secret}".encode("utf-8")).hexdigest()
        body = urllib.parse.urlencode(
            {"api_key": self._api_key, "request_token": clean_req, "checksum": checksum}
        ).encode("utf-8")
        try:
            status_code, raw_bytes = self._http_requester(
                "POST",
                f"{self.BASE_URL}/session/token",
                {"X-Kite-Version": "3", "Content-Type": "application/x-www-form-urlencoded"},
                body,
            )
            payload = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return {"status": "ERROR", "authenticated": False, "reason": "Zerodha token exchange failed."}

        if status_code in (401, 403):
            self._access_token = None
            self._auth_expired = True
            return {"status": ConnectionState.AUTH_REQUIRED.value, "authenticated": False, "reason": "Zerodha request_token rejected."}
        if status_code != 200 or not isinstance(payload, dict) or payload.get("status") != "success":
            return {"status": "ERROR", "authenticated": False, "reason": f"Zerodha token exchange failed (HTTP {status_code})."}
        data = payload.get("data")
        if not isinstance(data, dict) or not data.get("access_token"):
            return {"status": "ERROR", "authenticated": False, "reason": "Malformed Zerodha session response."}

        self._access_token = str(data["access_token"])
        self._auth_expired = False
        self._last_authenticated_at = datetime.now(timezone.utc).isoformat()
        return {
            "status": "SUCCESS",
            "authenticated": True,
            "login_time": data.get("login_time"),
        }

    def inspect_status(self) -> Dict[str, Any]:
        """Return sanitized Zerodha status without creating sessions or calling external APIs."""
        has_api_key = bool(self._api_key)
        has_token = bool(self._access_token)
        client_auth = bool(getattr(self._client, "is_authenticated", False)) if self._client is not None else False

        if self._auth_expired:
            conn_state = ConnectionState.AUTH_REQUIRED
            reason = "Zerodha session token expired or rejected; explicit user login required."
        elif (has_api_key and has_token) or client_auth:
            # Personal free plan excludes live quotes/WebSocket; authenticated != data_connected.
            conn_state = ConnectionState.AUTHENTICATED
            reason = "Authenticated Zerodha Personal session (portfolio read-only; live market feed excluded)."
        elif has_api_key:
            conn_state = ConnectionState.AUTH_REQUIRED
            reason = "Zerodha api_key configured; explicit user login required to obtain access_token."
        else:
            conn_state = ConnectionState.NOT_CONFIGURED
            reason = "Zerodha Kite broker adapter is not configured."

        redir_ok, redir_url, _ = self.resolve_redirect_url()
        return {
            "provider_id": self.provider_id.value,
            "display_name": ZERODHA_DESCRIPTOR.display_name,
            "connection_state": conn_state.value,
            "authenticated": conn_state.is_authenticated,
            "data_connected": False,
            "read_only": True,
            "capabilities": {cap.value: state.value for cap, state in ZERODHA_DESCRIPTOR.capabilities.items()},
            "last_authenticated_at": self._last_authenticated_at,
            "last_known_data_timestamp": None,
            "diagnostics": {
                "client_attached": self._client is not None,
                "credentials_present": has_api_key,
                "auth_expired": self._auth_expired,
                "redirect_url": redir_url,
                "redirect_url_valid": redir_ok,
                "freshness_status": "UNAVAILABLE",
            },
            "reason": reason,
        }

    def normalize_quote(
        self,
        raw_quote: Mapping[str, Any],
        *,
        exchange: str = "NSE",
        segment: str = "CM",
        token: Optional[str] = None,
    ) -> MarketQuote:
        """Normalize a Zerodha-shaped quote fixture while keeping missing values as None."""
        symbol = str(raw_quote.get("trading_symbol") or raw_quote.get("tradingsymbol") or raw_quote.get("symbol") or "UNKNOWN").strip().upper()
        exch = str(raw_quote.get("exchange") or exchange).strip().upper()
        seg = str(raw_quote.get("segment") or segment).strip().upper()
        tok = str(token or raw_quote.get("instrument_token") or raw_quote.get("token") or symbol)
        avail = str(raw_quote.get("availability_status") or "UNAVAILABLE").strip().upper()
        fresh = str(raw_quote.get("freshness_status") or "UNAVAILABLE").strip().upper()

        instrument = InstrumentIdentity(
            provider_id=self.provider_id,
            exchange=exch,
            trading_symbol=symbol,
            segment=seg,
            provider_instrument_token=tok,
            isin=str(raw_quote["isin"]).strip().upper() if raw_quote.get("isin") else None,
        )
        provenance = DataProvenance(
            provider_id=self.provider_id,
            source=str(raw_quote.get("source") or "ZERODHA_UNVERIFIED"),
            availability_status=avail,
            freshness_status=fresh,
            exchange_timestamp=_parse_iso_datetime(raw_quote.get("exchange_timestamp")),
            received_timestamp=_parse_iso_datetime(raw_quote.get("received_timestamp")),
            session_date=_parse_iso_date(raw_quote.get("session_date")),
        )
        return MarketQuote(
            instrument=instrument,
            provenance=provenance,
            last_price=_opt_float(raw_quote.get("last_price")),
            open_price=_opt_float(raw_quote.get("open_price")),
            high_price=_opt_float(raw_quote.get("high_price")),
            low_price=_opt_float(raw_quote.get("low_price")),
            prev_close=_opt_float(raw_quote.get("prev_close")),
            volume=_opt_int(raw_quote.get("volume")),
            open_interest=_opt_int(raw_quote.get("open_interest")),
        )

    def normalize_candle(
        self,
        raw_candle: Mapping[str, Any],
        *,
        instrument: InstrumentIdentity,
        interval: str = "1D",
    ) -> OhlcvCandle:
        """Normalize an OHLCV candle fixture while preserving missing values as None."""
        provenance = DataProvenance(
            provider_id=self.provider_id,
            source=str(raw_candle.get("source") or "ZERODHA_UNVERIFIED"),
            availability_status=str(raw_candle.get("availability_status") or "UNAVAILABLE").upper(),
            freshness_status=str(raw_candle.get("freshness_status") or "UNAVAILABLE").upper(),
            session_date=_parse_iso_date(raw_candle.get("session_date")),
        )
        return OhlcvCandle(
            instrument=instrument,
            interval=interval,
            session_date=_parse_iso_date(raw_candle.get("session_date")),
            timestamp=_parse_iso_datetime(raw_candle.get("timestamp")),
            provenance=provenance,
            open=_opt_float(raw_candle.get("open")),
            high=_opt_float(raw_candle.get("high")),
            low=_opt_float(raw_candle.get("low")),
            close=_opt_float(raw_candle.get("close")),
            volume=_opt_int(raw_candle.get("volume")),
            open_interest=_opt_int(raw_candle.get("open_interest")),
        )

    def normalize_holding(
        self,
        raw_holding: Mapping[str, Any],
        *,
        received_timestamp: Optional[datetime] = None,
    ) -> PortfolioHolding:
        """Normalize a Kite Connect GET /portfolio/holdings item into PortfolioHolding."""
        symbol = str(
            raw_holding.get("tradingsymbol") or raw_holding.get("trading_symbol") or raw_holding.get("symbol") or "UNKNOWN"
        ).strip().upper()
        instrument = InstrumentIdentity(
            provider_id=self.provider_id,
            exchange=str(raw_holding.get("exchange") or "NSE").upper(),
            trading_symbol=symbol,
            segment=str(raw_holding.get("segment") or "CM").upper(),
            provider_instrument_token=str(raw_holding.get("instrument_token") or symbol),
            isin=str(raw_holding["isin"]).strip().upper() if raw_holding.get("isin") else None,
        )
        provenance = DataProvenance(
            provider_id=self.provider_id,
            source=str(raw_holding.get("source") or "ZERODHA_KITE_HOLDINGS"),
            availability_status=str(raw_holding.get("availability_status") or "AVAILABLE").upper(),
            freshness_status=str(raw_holding.get("freshness_status") or "UNAVAILABLE").upper(),
            received_timestamp=received_timestamp,
        )
        return PortfolioHolding(
            instrument=instrument,
            provenance=provenance,
            quantity=_opt_int(raw_holding.get("quantity")),
            average_price=_opt_float(raw_holding.get("average_price")),
            last_price=_opt_float(raw_holding.get("last_price")),
            pnl=_opt_float(raw_holding.get("pnl")),
        )

    def normalize_position(
        self,
        raw_pos: Mapping[str, Any],
        *,
        received_timestamp: Optional[datetime] = None,
    ) -> OpenPosition:
        """Normalize a Kite Connect GET /portfolio/positions item into OpenPosition."""
        symbol = str(
            raw_pos.get("tradingsymbol") or raw_pos.get("trading_symbol") or raw_pos.get("symbol") or "UNKNOWN"
        ).strip().upper()
        opt_type = raw_pos.get("derivative_type") or raw_pos.get("option_type")
        strike = _opt_float(raw_pos.get("strike"))
        exchange = str(raw_pos.get("exchange") or "NSE").upper()
        is_fo = bool(opt_type or strike is not None or exchange in {"NFO", "BFO", "MCX", "CDS"})
        seg = str(raw_pos.get("segment") or ("FO" if is_fo else "CM")).upper()
        instrument = InstrumentIdentity(
            provider_id=self.provider_id,
            exchange=exchange,
            trading_symbol=symbol,
            segment=seg,
            provider_instrument_token=str(raw_pos.get("instrument_token") or symbol),
            expiry=_parse_iso_date(raw_pos.get("expiry")),
            strike=strike,
            derivative_type=str(opt_type).upper() if opt_type else None,
            quantity_unit="CONTRACTS" if seg == "FO" else "SHARES",
        )
        provenance = DataProvenance(
            provider_id=self.provider_id,
            source=str(raw_pos.get("source") or "ZERODHA_KITE_POSITIONS"),
            availability_status=str(raw_pos.get("availability_status") or "AVAILABLE").upper(),
            freshness_status=str(raw_pos.get("freshness_status") or "UNAVAILABLE").upper(),
            received_timestamp=received_timestamp,
        )
        net_qty = _opt_int(raw_pos.get("net_quantity") if "net_quantity" in raw_pos else raw_pos.get("quantity"))
        buy_avg = _opt_float(raw_pos.get("buy_average_price") if "buy_average_price" in raw_pos else raw_pos.get("buy_price"))
        sell_avg = _opt_float(raw_pos.get("sell_average_price") if "sell_average_price" in raw_pos else raw_pos.get("sell_price"))
        total_pnl = _opt_float(raw_pos.get("total_pnl") if "total_pnl" in raw_pos else raw_pos.get("pnl"))
        realised = _opt_float(raw_pos.get("realised_pnl") if "realised_pnl" in raw_pos else raw_pos.get("realised"))
        unrealised = _opt_float(raw_pos.get("unrealised_pnl") if "unrealised_pnl" in raw_pos else raw_pos.get("unrealised"))
        product = raw_pos.get("product_type") or raw_pos.get("product")
        return OpenPosition(
            instrument=instrument,
            provenance=provenance,
            net_quantity=net_qty,
            buy_quantity=_opt_int(raw_pos.get("buy_quantity")),
            sell_quantity=_opt_int(raw_pos.get("sell_quantity")),
            buy_average_price=buy_avg,
            sell_average_price=sell_avg,
            last_price=_opt_float(raw_pos.get("last_price")),
            realised_pnl=realised,
            unrealised_pnl=unrealised,
            total_pnl=total_pnl,
            product_type=str(product) if product else None,
        )

    def _fetch_kite_json(self, endpoint_path: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Perform an authenticated GET request to Kite Connect v3 without auto-login or secret leakage."""
        status_info = self.inspect_status()
        if not status_info["authenticated"] or not self._api_key or not self._access_token:
            return None, {
                "status": status_info["connection_state"],
                "reason": status_info["reason"],
            }
        try:
            code, raw = self._http_requester("GET", f"{self.BASE_URL}{endpoint_path}", self._auth_headers(), None)
        except Exception:
            return None, {"status": "ERROR", "reason": "Network error contacting Zerodha Kite API."}

        if code in (401, 403):
            self._access_token = None
            self._auth_expired = True
            return None, {
                "status": ConnectionState.AUTH_REQUIRED.value,
                "reason": f"Zerodha Kite session rejected (HTTP {code}); explicit re-login required.",
            }
        if code == 429:
            return None, {
                "status": CapabilityState.UNAVAILABLE.value,
                "reason": "Zerodha Kite API rate limit exceeded (HTTP 429).",
            }
        if code >= 500 or code != 200:
            return None, {
                "status": "ERROR",
                "reason": f"Zerodha Kite API returned HTTP {code}.",
            }
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            return None, {"status": "ERROR", "reason": "Malformed JSON response from Zerodha Kite API."}

        if not isinstance(parsed, dict) or parsed.get("status") != "success" or "data" not in parsed:
            return None, {"status": "ERROR", "reason": "Unexpected response schema from Zerodha Kite API."}
        return parsed, None

    def get_quote(self, symbol: str) -> Dict[str, Any]:
        return {
            "provider_id": self.provider_id.value,
            "symbol": str(symbol or "").strip().upper(),
            "status": CapabilityState.NOT_CONFIGURED.value,
            "reason": "Zerodha Personal (free) plan excludes live market quotes.",
        }

    def get_holdings(self) -> Dict[str, Any]:
        parsed, err = self._fetch_kite_json("/portfolio/holdings")
        if err is not None:
            return {"provider_id": self.provider_id.value, "holdings": [], **err}
        data = parsed.get("data")
        if not isinstance(data, list):
            return {
                "provider_id": self.provider_id.value,
                "status": "ERROR",
                "holdings": [],
                "reason": "Unexpected holdings payload type from Zerodha Kite API.",
            }
        now_utc = datetime.now(timezone.utc)
        holdings: List[PortfolioHolding] = [
            self.normalize_holding(item, received_timestamp=now_utc)
            for item in data
            if isinstance(item, Mapping)
        ]
        return {
            "provider_id": self.provider_id.value,
            "status": "SUCCESS",
            "holdings": holdings,
            "received_timestamp": now_utc.isoformat(),
            "reason": "Zerodha Kite portfolio holdings retrieved.",
        }

    def get_positions(self) -> Dict[str, Any]:
        parsed, err = self._fetch_kite_json("/portfolio/positions")
        if err is not None:
            return {"provider_id": self.provider_id.value, "positions": [], **err}
        data = parsed.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("net"), list):
            return {
                "provider_id": self.provider_id.value,
                "status": "ERROR",
                "positions": [],
                "reason": "Unexpected positions payload schema from Zerodha Kite API.",
            }
        now_utc = datetime.now(timezone.utc)
        positions: List[OpenPosition] = [
            self.normalize_position(item, received_timestamp=now_utc)
            for item in data["net"]
            if isinstance(item, Mapping)
        ]
        return {
            "provider_id": self.provider_id.value,
            "status": "SUCCESS",
            "positions": positions,
            "received_timestamp": now_utc.isoformat(),
            "reason": "Zerodha Kite open positions retrieved.",
        }
