"""Read-only Groww broker adapter foundation (Office Mac / local-first, zero network I/O)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from backend.app.brokers.capabilities import GROWW_DESCRIPTOR, CapabilityState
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
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        return datetime.fromisoformat(raw)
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


class GrowwBrokerAdapter:
    """
    Provider-neutral read-only foundation for Groww.
    Construction and status inspection perform zero network calls or authentication.
    """

    BASE_URL = "https://api.groww.in/v1"
    API_VERSION = "1.0"
    provider_id: ProviderId = ProviderId.GROWW

    def __init__(
        self,
        client: Any = None,
        environ: Optional[Mapping[str, str]] = None,
        http_requester: Optional[HttpRequester] = None,
        access_token: Optional[str] = None,
        time_provider: Optional[Callable[[], float]] = None,
    ) -> None:
        self._client = client
        self._environ = environ if environ is not None else os.environ
        self._http_requester = http_requester or _default_http_requester
        self._time_provider = time_provider or time.time
        self._api_key = str(self._environ.get("GROWW_API_KEY", "") or "").strip()
        self._api_secret = str(self._environ.get("GROWW_API_SECRET", "") or "").strip()
        self._access_token: Optional[str] = str(access_token).strip() if access_token and str(access_token).strip() else None
        self._token_expiry: Optional[str] = None
        self._token_expiry_dt: Optional[datetime] = None
        self._token_ref_id: Optional[str] = None
        self._session_name: Optional[str] = None
        self._auth_expired = False
        self._last_authenticated_at: Optional[str] = None

    def active_secrets(self) -> List[str]:
        """Return active in-memory secrets for redaction without exposing them."""
        env_tok = str(self._environ.get("GROWW_ACCESS_TOKEN", "") or "").strip()
        return [s for s in (self._api_key, self._api_secret, self._access_token, env_tok) if s]

    def _auth_headers(self) -> Dict[str, str]:
        return {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._access_token}",
            "X-API-VERSION": self.API_VERSION,
        }

    def _is_token_expired(self) -> bool:
        if not self._access_token or self._token_expiry_dt is None:
            return False
        exp_dt = self._token_expiry_dt
        if exp_dt.tzinfo is None:
            # Groww expiry timestamps without offset are IST (+05:30)
            ist = timezone(timedelta(hours=5, minutes=30))
            exp_dt = exp_dt.replace(tzinfo=ist)
        now_dt = datetime.fromtimestamp(self._time_provider(), tz=timezone.utc)
        return now_dt >= exp_dt

    def _expire_if_needed(self) -> None:
        if self._access_token and self._is_token_expired():
            self._access_token = None
            self._auth_expired = True

    @staticmethod
    def build_approval_checksum(api_secret: str, timestamp: str) -> str:
        """Compute Groww API-key approval checksum: SHA-256(API_SECRET + timestamp)."""
        return hashlib.sha256(f"{api_secret}{timestamp}".encode("utf-8")).hexdigest()

    def authenticate(self, *, timestamp: Optional[str] = None) -> Dict[str, Any]:
        """
        Explicitly authenticate using Groww API key + secret approval flow:
        POST https://api.groww.in/v1/token/api/access
        Never invoked automatically during startup or status inspection.
        """
        if not self._api_key or not self._api_secret:
            return {
                "provider_id": self.provider_id.value,
                "status": ConnectionState.NOT_CONFIGURED.value,
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww GROWW_API_KEY and GROWW_API_SECRET must both be configured on the backend.",
            }

        now_epoch = int(self._time_provider())
        ts_str = str(timestamp).strip() if timestamp is not None else str(now_epoch)
        if not ts_str.isdigit() or len(ts_str) < 10:
            return {
                "provider_id": self.provider_id.value,
                "status": "INVALID_REQUEST",
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww authentication timestamp must be a valid epoch seconds string.",
            }
        if abs(now_epoch - int(ts_str)) > 600:
            return {
                "provider_id": self.provider_id.value,
                "status": "INVALID_REQUEST",
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww authentication timestamp is outside the 10-minute validity window.",
            }

        checksum = self.build_approval_checksum(self._api_secret, ts_str)
        body = json.dumps(
            {"key_type": "approval", "checksum": checksum, "timestamp": ts_str}
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            status_code, raw_bytes = self._http_requester(
                "POST",
                f"{self.BASE_URL}/token/api/access",
                headers,
                body,
            )
        except Exception:
            return {
                "provider_id": self.provider_id.value,
                "status": "UNAVAILABLE",
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww token authentication request failed.",
            }

        if status_code in (401, 403):
            self._access_token = None
            self._auth_expired = True
            return {
                "provider_id": self.provider_id.value,
                "status": ConnectionState.AUTH_REQUIRED.value,
                "authenticated": False,
                "data_connected": False,
                "reason": f"Groww authentication rejected (HTTP {status_code}); verify API key and daily approval on Groww Cloud.",
            }
        if status_code == 429:
            return {
                "provider_id": self.provider_id.value,
                "status": "RATE_LIMITED",
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww authentication rate limit exceeded (HTTP 429); do not retry immediately.",
            }
        if status_code >= 500:
            return {
                "provider_id": self.provider_id.value,
                "status": "UNAVAILABLE",
                "authenticated": False,
                "data_connected": False,
                "reason": f"Groww authentication upstream error (HTTP {status_code}).",
            }
        if status_code != 200:
            return {
                "provider_id": self.provider_id.value,
                "status": "INVALID_REQUEST" if status_code == 400 else "ERROR",
                "authenticated": False,
                "data_connected": False,
                "reason": f"Groww authentication failed (HTTP {status_code}).",
            }

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return {
                "provider_id": self.provider_id.value,
                "status": "ERROR",
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww authentication returned malformed JSON.",
            }

        if not isinstance(payload, dict):
            return {
                "provider_id": self.provider_id.value,
                "status": "ERROR",
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww authentication returned unexpected payload type.",
            }
        if payload.get("isActive") is False:
            return {
                "provider_id": self.provider_id.value,
                "status": ConnectionState.AUTH_REQUIRED.value,
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww token response reported isActive=false; daily approval required.",
            }

        token = str(payload.get("token") or "").strip()
        if not token:
            return {
                "provider_id": self.provider_id.value,
                "status": "ERROR",
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww authentication response missing access token.",
            }

        raw_expiry = payload.get("expiry")
        parsed_expiry = _parse_iso_datetime(raw_expiry) if raw_expiry is not None else None
        if raw_expiry is not None and parsed_expiry is None:
            return {
                "provider_id": self.provider_id.value,
                "status": "ERROR",
                "authenticated": False,
                "data_connected": False,
                "reason": "Groww authentication response contained invalid expiry format.",
            }

        self._access_token = token
        self._token_expiry = str(raw_expiry) if raw_expiry else None
        self._token_expiry_dt = parsed_expiry
        self._token_ref_id = str(payload.get("tokenRefId") or payload.get("refId") or "") or None
        self._session_name = str(payload.get("sessionName") or "") or None
        self._auth_expired = False
        self._last_authenticated_at = datetime.fromtimestamp(self._time_provider(), tz=timezone.utc).isoformat()

        return {
            "provider_id": self.provider_id.value,
            "status": ConnectionState.AUTHENTICATED.value,
            "authenticated": True,
            "data_connected": False,
            "expiry": self._token_expiry,
            "token_ref_id": self._token_ref_id,
            "session_name": self._session_name,
            "reason": "Groww portfolio session authenticated in memory (read-only; live market data excluded on ₹0 tier).",
        }

    def set_access_token(self, access_token: Optional[str], *, expiry: Optional[str] = None) -> Dict[str, Any]:
        """Explicitly attach a user-supplied daily Groww access token in memory (no disk persistence)."""
        clean = str(access_token or "").strip()
        if not clean or any(ch.isspace() for ch in clean):
            return {
                "provider_id": self.provider_id.value,
                "status": "INVALID_REQUEST",
                "authenticated": False,
                "reason": "A valid non-empty Groww access token is required.",
            }
        self._access_token = clean
        self._token_expiry = str(expiry) if expiry else None
        self._token_expiry_dt = _parse_iso_datetime(expiry) if expiry else None
        self._auth_expired = False
        self._last_authenticated_at = datetime.fromtimestamp(self._time_provider(), tz=timezone.utc).isoformat()
        return {
            "provider_id": self.provider_id.value,
            "status": "AUTHENTICATED",
            "authenticated": True,
            "data_connected": False,
            "expiry": self._token_expiry,
            "reason": "Groww access token stored in memory only.",
        }

    def logout(self) -> Dict[str, Any]:
        """Explicitly clear the local in-memory Groww session token."""
        self._access_token = None
        self._token_expiry = None
        self._token_expiry_dt = None
        self._token_ref_id = None
        self._session_name = None
        self._auth_expired = False
        return {
            "provider_id": self.provider_id.value,
            "status": "LOGGED_OUT",
            "session_scope": "LOCAL_ONLY",
            "broker_session_revoked": False,
            "authenticated": False,
            "data_connected": False,
            "reason": "Local in-memory TradeLens Groww session cleared.",
        }

    def inspect_status(self) -> Dict[str, Any]:
        """Return sanitized Groww status without creating sessions or calling external APIs."""
        self._expire_if_needed()
        has_key = bool(self._api_key)
        has_secret = bool(self._api_secret)
        has_creds = bool(has_key or str(self._environ.get("GROWW_ACCESS_TOKEN", "") or "").strip())
        ready_for_auth = bool(has_key and has_secret)
        client_auth = bool(getattr(self._client, "is_authenticated", False)) if self._client is not None else False
        client_conn = bool(getattr(self._client, "is_connected", False)) if self._client is not None else False

        if self._auth_expired:
            conn_state = ConnectionState.AUTH_REQUIRED
            reason = "Groww session token expired or rejected; explicit user re-authentication required."
        elif client_auth and client_conn:
            conn_state = ConnectionState.CONNECTED
            reason = "Injected Groww client reports an active authenticated connection."
        elif client_auth or self._access_token:
            conn_state = ConnectionState.AUTHENTICATED
            reason = "Authenticated Groww portfolio session (read-only; live market data excluded on ₹0 tier)."
        elif ready_for_auth:
            conn_state = ConnectionState.AUTH_REQUIRED
            reason = "Groww API key and secret configured; explicit user authentication required."
        elif has_creds:
            conn_state = ConnectionState.AUTH_REQUIRED
            reason = "Partial Groww credentials detected; both GROWW_API_KEY and GROWW_API_SECRET are required for API-key auth."
        else:
            conn_state = ConnectionState.NOT_CONFIGURED
            reason = "Groww broker adapter is not configured."

        return {
            "provider_id": self.provider_id.value,
            "display_name": GROWW_DESCRIPTOR.display_name,
            "connection_state": conn_state.value,
            "authenticated": conn_state.is_authenticated,
            "data_connected": conn_state.is_data_connected,
            "read_only": True,
            "capabilities": {cap.value: state.value for cap, state in GROWW_DESCRIPTOR.capabilities.items()},
            "last_authenticated_at": self._last_authenticated_at,
            "last_known_data_timestamp": None,
            "diagnostics": {
                "client_attached": self._client is not None,
                "credentials_present": has_creds,
                "ready_for_authentication": ready_for_auth and not conn_state.is_authenticated and not self._auth_expired,
                "auth_expired": self._auth_expired,
                "token_expiry": self._token_expiry,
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
        """Normalize a Groww-shaped quote fixture/payload while keeping missing values as None."""
        symbol = str(raw_quote.get("trading_symbol") or raw_quote.get("symbol") or "UNKNOWN").strip().upper()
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
            source=str(raw_quote.get("source") or "GROWW_UNVERIFIED"),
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
        """Normalize an OHLCV candle fixture/payload while preserving missing values as None."""
        provenance = DataProvenance(
            provider_id=self.provider_id,
            source=str(raw_candle.get("source") or "GROWW_UNVERIFIED"),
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

    def normalize_holding(self, raw_holding: Mapping[str, Any]) -> PortfolioHolding:
        """Normalize a delivery holding payload into PortfolioHolding (distinct from OpenPosition)."""
        symbol = str(raw_holding.get("trading_symbol") or raw_holding.get("symbol") or "UNKNOWN").strip().upper()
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
            source=str(raw_holding.get("source") or "GROWW_UNVERIFIED"),
            availability_status=str(raw_holding.get("availability_status") or "UNAVAILABLE").upper(),
            freshness_status=str(raw_holding.get("freshness_status") or "UNAVAILABLE").upper(),
        )
        return PortfolioHolding(
            instrument=instrument,
            provenance=provenance,
            quantity=_opt_int(raw_holding.get("quantity")),
            average_price=_opt_float(raw_holding.get("average_price")),
            last_price=_opt_float(raw_holding.get("last_price")),
            pnl=_opt_float(raw_holding.get("pnl")),
        )

    def normalize_position(self, raw_pos: Mapping[str, Any]) -> OpenPosition:
        """Normalize an intraday/derivative position into OpenPosition (distinct from PortfolioHolding)."""
        symbol = str(raw_pos.get("trading_symbol") or raw_pos.get("symbol") or "UNKNOWN").strip().upper()
        opt_type = raw_pos.get("derivative_type") or raw_pos.get("option_type")
        strike = _opt_float(raw_pos.get("strike") if raw_pos.get("strike") is not None else raw_pos.get("strike_price"))
        raw_seg = str(raw_pos.get("segment") or "").strip().upper()
        if raw_seg in {"FNO", "FO", "NFO"}:
            seg = "FO"
        elif raw_seg in {"CASH", "CM", "EQ"}:
            seg = "CM"
        else:
            seg = "FO" if (opt_type or strike is not None) else "CM"
        instrument = InstrumentIdentity(
            provider_id=self.provider_id,
            exchange=str(raw_pos.get("exchange") or ("NFO" if seg == "FO" else "NSE")).upper(),
            trading_symbol=symbol,
            segment=seg,
            provider_instrument_token=str(raw_pos.get("instrument_token") or raw_pos.get("isin") or symbol),
            isin=str(raw_pos["isin"]).strip().upper() if raw_pos.get("isin") else None,
            expiry=_parse_iso_date(raw_pos.get("expiry") or raw_pos.get("expiry_date")),
            strike=strike,
            derivative_type=str(opt_type).upper() if opt_type else None,
            quantity_unit="CONTRACTS" if seg == "FO" else "SHARES",
        )
        provenance = DataProvenance(
            provider_id=self.provider_id,
            source=str(raw_pos.get("source") or "GROWW_UNVERIFIED"),
            availability_status=str(raw_pos.get("availability_status") or "UNAVAILABLE").upper(),
            freshness_status=str(raw_pos.get("freshness_status") or "UNAVAILABLE").upper(),
        )
        net_qty = _opt_int(raw_pos.get("net_quantity") if raw_pos.get("net_quantity") is not None else raw_pos.get("quantity"))
        buy_qty = _opt_int(raw_pos.get("buy_quantity") if raw_pos.get("buy_quantity") is not None else raw_pos.get("credit_quantity"))
        sell_qty = _opt_int(raw_pos.get("sell_quantity") if raw_pos.get("sell_quantity") is not None else raw_pos.get("debit_quantity"))
        buy_avg = _opt_float(raw_pos.get("buy_average_price") if raw_pos.get("buy_average_price") is not None else raw_pos.get("credit_price"))
        sell_avg = _opt_float(raw_pos.get("sell_average_price") if raw_pos.get("sell_average_price") is not None else raw_pos.get("debit_price"))
        return OpenPosition(
            instrument=instrument,
            provenance=provenance,
            net_quantity=net_qty,
            buy_quantity=buy_qty,
            sell_quantity=sell_qty,
            buy_average_price=buy_avg,
            sell_average_price=sell_avg,
            last_price=_opt_float(raw_pos.get("last_price") if raw_pos.get("last_price") is not None else raw_pos.get("net_price")),
            realised_pnl=_opt_float(raw_pos.get("realised_pnl")),
            unrealised_pnl=_opt_float(raw_pos.get("unrealised_pnl")),
            total_pnl=_opt_float(raw_pos.get("total_pnl")),
            product_type=str(raw_pos.get("product_type") or raw_pos.get("product") or "") or None,
        )

    def _portfolio_get(self, endpoint_path: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Execute an authenticated read-only GET request against Groww Trade API v1."""
        try:
            status_code, raw_bytes = self._http_requester(
                "GET",
                f"{self.BASE_URL}{endpoint_path}",
                self._auth_headers(),
                None,
            )
        except Exception:
            return None, {"status": "UNAVAILABLE", "reason": "Groww API network request failed."}

        if status_code in (401, 403):
            self._access_token = None
            self._auth_expired = True
            return None, {
                "status": ConnectionState.AUTH_REQUIRED.value,
                "reason": f"Groww authentication rejected or expired (HTTP {status_code}).",
            }
        if status_code == 429:
            return None, {"status": "RATE_LIMITED", "reason": "Groww API rate limit exceeded (HTTP 429)."}
        if status_code >= 500:
            return None, {"status": "UNAVAILABLE", "reason": f"Groww API upstream error (HTTP {status_code})."}
        if status_code != 200:
            return None, {"status": "ERROR", "reason": f"Groww API returned HTTP {status_code}."}

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return None, {"status": "ERROR", "reason": "Groww API returned malformed JSON."}

        if not isinstance(payload, dict):
            return None, {"status": "ERROR", "reason": "Groww API returned unexpected payload type."}
        if str(payload.get("status", "SUCCESS")).upper() == "FAILURE":
            return None, {"status": "ERROR", "reason": "Groww API reported request failure."}
        return payload, None

    def get_quote(self, symbol: str) -> Dict[str, Any]:
        return {
            "provider_id": self.provider_id.value,
            "symbol": str(symbol or "").strip().upper(),
            "status": CapabilityState.NOT_CONFIGURED.value,
            "reason": "Groww live quote integration is excluded from the ₹0 tier and not configured.",
        }

    def get_holdings(self) -> Dict[str, Any]:
        self._expire_if_needed()
        if not self._access_token:
            return {
                "provider_id": self.provider_id.value,
                "status": ConnectionState.AUTH_REQUIRED.value if self._auth_expired else CapabilityState.NOT_VERIFIED.value,
                "holdings": [],
                "reason": "Groww portfolio authentication required or expired.",
            }
        payload, err = self._portfolio_get("/holdings/user")
        if err is not None:
            return {"provider_id": self.provider_id.value, "holdings": [], **err}

        now_iso = datetime.now(timezone.utc).isoformat()
        raw_list = payload.get("holdings")
        if raw_list is None and isinstance(payload.get("payload"), dict):
            raw_list = payload["payload"].get("holdings")
        if raw_list is None and isinstance(payload.get("data"), list):
            raw_list = payload.get("data")
        if not isinstance(raw_list, list):
            return {"provider_id": self.provider_id.value, "status": "ERROR", "holdings": [], "reason": "Malformed holdings list."}

        items = []
        for row in raw_list:
            if not isinstance(row, Mapping):
                continue
            enriched = dict(row)
            enriched.setdefault("source", "GROWW_HOLDINGS")
            enriched.setdefault("availability_status", "AVAILABLE")
            enriched.setdefault("freshness_status", "AVAILABLE")
            items.append(self.normalize_holding(enriched))
        return {
            "provider_id": self.provider_id.value,
            "status": "SUCCESS",
            "holdings": items,
            "received_timestamp": now_iso,
            "reason": f"Fetched {len(items)} Groww holding(s).",
        }

    def get_positions(self, segment: Optional[str] = None) -> Dict[str, Any]:
        self._expire_if_needed()
        if not self._access_token:
            return {
                "provider_id": self.provider_id.value,
                "status": ConnectionState.AUTH_REQUIRED.value if self._auth_expired else CapabilityState.NOT_VERIFIED.value,
                "positions": [],
                "reason": "Groww portfolio authentication required or expired.",
            }
        path = "/positions/user"
        if segment:
            path = f"{path}?{urllib.parse.urlencode({'segment': str(segment).strip().upper()})}"
        payload, err = self._portfolio_get(path)
        if err is not None:
            return {"provider_id": self.provider_id.value, "positions": [], **err}

        now_iso = datetime.now(timezone.utc).isoformat()
        raw_list = payload.get("positions")
        if raw_list is None and isinstance(payload.get("payload"), dict):
            raw_list = payload["payload"].get("positions")
        if raw_list is None and isinstance(payload.get("data"), list):
            raw_list = payload.get("data")
        if not isinstance(raw_list, list):
            return {"provider_id": self.provider_id.value, "status": "ERROR", "positions": [], "reason": "Malformed positions list."}

        items = []
        for row in raw_list:
            if not isinstance(row, Mapping):
                continue
            enriched = dict(row)
            if segment and not enriched.get("segment"):
                enriched["segment"] = str(segment).strip().upper()
            enriched.setdefault("source", "GROWW_POSITIONS")
            enriched.setdefault("availability_status", "AVAILABLE")
            enriched.setdefault("freshness_status", "AVAILABLE")
            items.append(self.normalize_position(enriched))
        return {
            "provider_id": self.provider_id.value,
            "status": "SUCCESS",
            "positions": items,
            "received_timestamp": now_iso,
            "reason": f"Fetched {len(items)} Groww position(s).",
        }
