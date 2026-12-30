"""Broker-Agnostic Market Data Router & Unified Adapter Contract.

Isolates broker-specific integrations behind a common read-only interface and
routes live vs completed-session vs historical NSE EOD data deterministically
without silent cross-broker substitution or stale-as-live presentation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timezone
from enum import Enum
from typing import Any, Dict, Mapping, Optional, Protocol, Sequence
from zoneinfo import ZoneInfo

from backend.app.core.data_freshness import classify_price_freshness
from backend.app.data.session_clock import IndianMarketSessionClock

IST = ZoneInfo("Asia/Kolkata")
_DEFAULT_SESSION_CLOCK = IndianMarketSessionClock()


class RouterCapabilityState(str, Enum):
    """Explicit capability states for broker-agnostic routing."""

    AVAILABLE = "AVAILABLE"
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    NOT_ENTITLED = "NOT_ENTITLED"
    RATE_LIMITED = "RATE_LIMITED"
    TEMPORARILY_UNAVAILABLE = "TEMPORARILY_UNAVAILABLE"
    UNVERIFIED = "UNVERIFIED"


class LiveDataReadiness(str, Enum):
    """Unified, centrally computed live-data readiness state (Lesson 11.6.68)."""

    NO_BROKER_SELECTED = "NO_BROKER_SELECTED"
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
    WAITING_FOR_MARKET_SESSION = "WAITING_FOR_MARKET_SESSION"
    WAITING_FOR_LIVE_FEED = "WAITING_FOR_LIVE_FEED"
    LIVE_DATA_READY = "LIVE_DATA_READY"
    LIVE_DATA_STALE = "LIVE_DATA_STALE"
    LIVE_DATA_UNAVAILABLE = "LIVE_DATA_UNAVAILABLE"
    HISTORICAL_ONLY = "HISTORICAL_ONLY"


def compute_live_data_readiness(
    *,
    selected_broker: Optional[str],
    broker_display: Optional[str],
    authenticated: bool,
    live_cap: str,
    market_session: str,
    freshness_status: str,
    eod_latest_session: Optional[str],
    observation_timestamp: Optional[str] = None,
    has_symbol_observation: Optional[bool] = None,
    symbol: Optional[str] = None,
) -> Dict[str, Any]:
    """Derive a plain-English, fail-closed LiveDataReadiness state."""
    disp = broker_display or selected_broker or "Selected broker"
    fresh = str(freshness_status or "UNAVAILABLE").upper()
    cap = str(live_cap or RouterCapabilityState.NOT_SUPPORTED.value).upper()
    hist_suffix = (
        f" Historical NSE EOD research remains available through {eod_latest_session}."
        if eod_latest_session
        else " Historical NSE EOD archive is currently unavailable."
    )

    if not selected_broker:
        state = LiveDataReadiness.NO_BROKER_SELECTED
        msg = f"No broker selected. Choose a broker to configure your market-data source.{hist_suffix}"
    elif not authenticated:
        state = LiveDataReadiness.AUTHENTICATION_REQUIRED
        msg = f"{disp} selected, but authentication is required.{hist_suffix}"
    elif cap in (
        RouterCapabilityState.NOT_SUPPORTED.value,
        RouterCapabilityState.NOT_ENTITLED.value,
        RouterCapabilityState.UNVERIFIED.value,
    ):
        state = LiveDataReadiness.CAPABILITY_UNAVAILABLE if market_session == "REGULAR_MARKET_HOURS" else LiveDataReadiness.HISTORICAL_ONLY
        msg = (
            f"{disp} is authenticated, but live quote capability is {cap}.{hist_suffix}"
            if state is LiveDataReadiness.CAPABILITY_UNAVAILABLE
            else f"{disp} does not support live quotes ({cap}).{hist_suffix}"
        )
    elif market_session != "REGULAR_MARKET_HOURS":
        state = LiveDataReadiness.WAITING_FOR_MARKET_SESSION if eod_latest_session is None else LiveDataReadiness.HISTORICAL_ONLY
        msg = f"NSE regular market session is inactive ({market_session}).{hist_suffix}"
    elif fresh == "STALE":
        state = LiveDataReadiness.LIVE_DATA_STALE
        msg = f"{disp} quote is stale and cannot be treated as live.{hist_suffix}"
    elif has_symbol_observation is False:
        state = LiveDataReadiness.LIVE_DATA_UNAVAILABLE
        sym_lbl = f" for {symbol}" if symbol else ""
        msg = f"Broker authenticated, but fresh equity quotes are unavailable{sym_lbl}.{hist_suffix}"
    elif cap == RouterCapabilityState.AVAILABLE.value and (
        (has_symbol_observation is True and fresh == "LIVE")
        or (has_symbol_observation is None and fresh in ("FRESH", "LIVE") and bool(observation_timestamp))
    ):
        state = LiveDataReadiness.LIVE_DATA_READY
        sym_lbl = f" for {symbol}" if symbol else ""
        msg = f"Live market data is ready{sym_lbl} via {disp}."
    elif cap == RouterCapabilityState.TEMPORARILY_UNAVAILABLE.value:
        state = LiveDataReadiness.WAITING_FOR_LIVE_FEED
        msg = f"{disp} is authenticated, waiting for live WebSocket feed ticks.{hist_suffix}"
    else:
        state = LiveDataReadiness.LIVE_DATA_UNAVAILABLE
        msg = f"Live data unavailable via {disp} ({cap}).{hist_suffix}"

    return {
        "state": state.value,
        "plain_english": msg,
        "live_ready": state is LiveDataReadiness.LIVE_DATA_READY,
        "is_historical_fallback": state in (
            LiveDataReadiness.HISTORICAL_ONLY,
            LiveDataReadiness.WAITING_FOR_MARKET_SESSION,
            LiveDataReadiness.NO_BROKER_SELECTED,
            LiveDataReadiness.AUTHENTICATION_REQUIRED,
            LiveDataReadiness.CAPABILITY_UNAVAILABLE,
            LiveDataReadiness.LIVE_DATA_STALE,
            LiveDataReadiness.LIVE_DATA_UNAVAILABLE,
            LiveDataReadiness.WAITING_FOR_LIVE_FEED,
        ) and bool(eod_latest_session),
        "cross_broker_fallback_used": False,
        "auto_broker_auth": False,
        "order_execution_enabled": False,
    }


@dataclass(frozen=True)
class NormalizedMarketObservation:
    """Common market observation returned by any broker adapter."""

    symbol: str
    exchange: str
    price: Optional[float]
    ohlcv: Optional[Dict[str, Optional[float]]]
    broker_id: str
    source_type: str
    exchange_timestamp: Optional[str]
    observation_timestamp: Optional[str]
    exchange_session_date: Optional[str]
    candle_interval: Optional[str]
    is_completed: bool
    freshness: str
    error_reason: Optional[str] = None
    order_execution_enabled: bool = False


class UnifiedMarketDataAdapter(Protocol):
    """Common read-only contract every broker adapter implements."""

    provider_id: str

    def get_connection_status(self) -> Dict[str, Any]: ...
    def get_capabilities(self) -> Dict[str, RouterCapabilityState]: ...
    def get_quote(self, symbol: str) -> NormalizedMarketObservation: ...
    def get_historical_candles(
        self, symbol: str, interval: str, from_date: str, to_date: str
    ) -> Dict[str, Any]: ...
    def subscribe_quotes(self, symbols: Sequence[str]) -> Dict[str, Any]: ...
    def unsubscribe_quotes(self, symbols: Sequence[str]) -> Dict[str, Any]: ...
    def get_last_completed_session(self, symbol: str) -> NormalizedMarketObservation: ...


def classify_nse_market_session(now_ist: Optional[datetime] = None) -> str:
    """Classify NSE market session in Asia/Kolkata without mixing wall-clock assumptions."""
    dt = now_ist.astimezone(IST) if now_ist else datetime.now(IST)
    if not _DEFAULT_SESSION_CLOCK.is_trading_day(dt):
        return "MARKET_CLOSED"
    t = dt.time()
    if time(9, 15) <= t <= time(15, 30):
        return "REGULAR_MARKET_HOURS"
    if t > time(15, 30):
        return "POST_MARKET_PRE_EOD"
    return "PRE_MARKET"


def build_broker_capability_matrix(
    providers_status: Sequence[Mapping[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Translate raw /api/brokers/status provider payloads into explicit router capability states."""
    matrix: Dict[str, Dict[str, Any]] = {}
    for p in providers_status:
        pid = str(p.get("provider_id") or "").lower()
        conn = str(p.get("connection_state") or "NOT_CONFIGURED")
        authed = bool(p.get("authenticated"))
        data_conn = bool(p.get("data_connected"))
        caps = p.get("capabilities") or {}
        diag = p.get("diagnostics") or {}
        last_err = diag.get("last_rest_error") or {}
        err_cat = str(last_err.get("category") or "")

        def _map_cap(raw_cap: str, *, requires_ws: bool = False, rest_checked: bool = False) -> str:
            if raw_cap in ("UNSUPPORTED", "NOT_CONFIGURED"):
                return RouterCapabilityState.NOT_SUPPORTED.value
            if raw_cap == "NOT_VERIFIED":
                return RouterCapabilityState.UNVERIFIED.value
            if raw_cap != "SUPPORTED":
                return RouterCapabilityState.UNVERIFIED.value
            if not authed:
                return RouterCapabilityState.AUTHENTICATION_REQUIRED.value
            if rest_checked and err_cat == "RATE_LIMITED":
                return RouterCapabilityState.RATE_LIMITED.value
            if rest_checked and err_cat == "REST_FORBIDDEN":
                return RouterCapabilityState.NOT_ENTITLED.value
            if requires_ws and not data_conn:
                return RouterCapabilityState.TEMPORARILY_UNAVAILABLE.value
            return RouterCapabilityState.AVAILABLE.value

        if pid == "angel_one":
            matrix[pid] = {
                "provider_id": pid,
                "display_name": p.get("display_name") or "Angel One SmartAPI",
                "authenticated": authed,
                "connection_state": conn,
                "capabilities": {
                    "authentication": RouterCapabilityState.AVAILABLE.value if caps.get("authentication") == "SUPPORTED" else RouterCapabilityState.NOT_SUPPORTED.value,
                    "live_quote": _map_cap(str(caps.get("live_quotes") or ""), requires_ws=True),
                    "websocket_streaming": _map_cap(str(caps.get("websocket_ticks") or ""), requires_ws=True),
                    "historical_daily_candles": _map_cap(str(caps.get("historical_candles") or ""), rest_checked=True),
                    "intraday_candles": _map_cap(str(caps.get("websocket_ticks") or ""), requires_ws=True),
                    "arbitrary_nse_quote": RouterCapabilityState.NOT_SUPPORTED.value,
                    "last_completed_session": RouterCapabilityState.AVAILABLE.value if authed else RouterCapabilityState.AUTHENTICATION_REQUIRED.value,
                },
                "subscribed_instruments_count": int(diag.get("subscribed_instrument_count") or 0),
                "last_observation_timestamp": p.get("last_known_data_timestamp"),
                "freshness_status": diag.get("freshness_status") or ("FRESH" if data_conn else "UNAVAILABLE"),
                "order_execution_enabled": False,
            }
        elif pid == "groww":
            matrix[pid] = {
                "provider_id": pid,
                "display_name": p.get("display_name") or "Groww",
                "authenticated": authed,
                "connection_state": conn,
                "capabilities": {
                    "authentication": RouterCapabilityState.AVAILABLE.value if caps.get("authentication") == "SUPPORTED" else RouterCapabilityState.NOT_SUPPORTED.value,
                    "live_quote": RouterCapabilityState.NOT_SUPPORTED.value,
                    "websocket_streaming": RouterCapabilityState.UNVERIFIED.value,
                    "historical_daily_candles": RouterCapabilityState.UNVERIFIED.value,
                    "intraday_candles": RouterCapabilityState.UNVERIFIED.value,
                    "arbitrary_nse_quote": RouterCapabilityState.NOT_SUPPORTED.value,
                    "last_completed_session": RouterCapabilityState.UNVERIFIED.value,
                },
                "subscribed_instruments_count": 0,
                "last_observation_timestamp": p.get("last_known_data_timestamp"),
                "freshness_status": "UNAVAILABLE",
                "order_execution_enabled": False,
            }
        elif pid == "zerodha":
            matrix[pid] = {
                "provider_id": pid,
                "display_name": p.get("display_name") or "Zerodha Kite",
                "authenticated": authed,
                "connection_state": conn,
                "capabilities": {
                    "authentication": RouterCapabilityState.AUTHENTICATION_REQUIRED.value if caps.get("authentication") == "SUPPORTED" else RouterCapabilityState.NOT_SUPPORTED.value,
                    "live_quote": RouterCapabilityState.NOT_SUPPORTED.value,
                    "websocket_streaming": RouterCapabilityState.NOT_ENTITLED.value,
                    "historical_daily_candles": RouterCapabilityState.NOT_ENTITLED.value,
                    "intraday_candles": RouterCapabilityState.NOT_ENTITLED.value,
                    "arbitrary_nse_quote": RouterCapabilityState.NOT_SUPPORTED.value,
                    "last_completed_session": RouterCapabilityState.NOT_ENTITLED.value,
                },
                "subscribed_instruments_count": 0,
                "last_observation_timestamp": p.get("last_known_data_timestamp"),
                "freshness_status": "UNAVAILABLE",
                "order_execution_enabled": False,
            }
    return matrix


class MarketDataSourceRouter:
    """Central broker-agnostic source router respecting user selection and market session."""

    def __init__(
        self,
        *,
        selected_broker: Optional[str],
        capability_matrix: Mapping[str, Mapping[str, Any]],
        eod_archive_source: str = "candidate_34",
        eod_latest_session: Optional[str] = None,
        now_ist: Optional[datetime] = None,
    ) -> None:
        self.selected_broker = str(selected_broker or "").strip().lower() or None
        self.capability_matrix = capability_matrix
        self.eod_archive_source = eod_archive_source
        self.eod_latest_session = eod_latest_session
        self.now_ist = now_ist.astimezone(IST) if now_ist else datetime.now(IST)
        self.market_session = classify_nse_market_session(self.now_ist)

    def resolve_global_status(self) -> Dict[str, Any]:
        """Determine the active data source, live capability, and historical fallback without cross-broker switching."""
        today_str = self.now_ist.date().isoformat()
        eod_synced_today = bool(self.eod_latest_session and self.eod_latest_session == today_str)

        hist_fallback = {
            "source": "PUBLIC_NSE_EOD",
            "archive_source": self.eod_archive_source,
            "exchange_session_date": self.eod_latest_session,
            "data_freshness": "HISTORICAL_EOD" if self.eod_latest_session else "UNAVAILABLE",
            "synced_for_today": eod_synced_today,
        }

        if not self.selected_broker or self.selected_broker not in self.capability_matrix:
            readiness = compute_live_data_readiness(
                selected_broker=None,
                broker_display=None,
                authenticated=False,
                live_cap=RouterCapabilityState.AUTHENTICATION_REQUIRED.value,
                market_session=self.market_session,
                freshness_status="UNAVAILABLE",
                eod_latest_session=self.eod_latest_session,
            )
            return {
                "selected_broker": self.selected_broker,
                "selected_broker_display": "None selected",
                "authenticated": False,
                "live_data_capability": RouterCapabilityState.AUTHENTICATION_REQUIRED.value,
                "live_data_readiness": readiness["state"],
                "live_data_readiness_detail": readiness,
                "market_session": self.market_session,
                "active_live_source": None,
                "live_available": False,
                "freshness_state": "UNAVAILABLE",
                "latest_observation_timestamp": None,
                "exchange_session_date": self.eod_latest_session,
                "unavailable_reason": readiness["plain_english"],
                "historical_fallback": hist_fallback,
                "cross_broker_fallback_used": False,
                "auto_broker_auth": False,
                "order_execution_enabled": False,
            }

        info = self.capability_matrix[self.selected_broker]
        caps = info.get("capabilities") or {}
        authed = bool(info.get("authenticated"))
        live_cap = str(caps.get("live_quote") or RouterCapabilityState.NOT_SUPPORTED.value)
        obs_ts = info.get("last_observation_timestamp")
        info_fresh = str(info.get("freshness_status") or "UNAVAILABLE").upper()

        readiness = compute_live_data_readiness(
            selected_broker=self.selected_broker,
            broker_display=info.get("display_name"),
            authenticated=authed,
            live_cap=live_cap,
            market_session=self.market_session,
            freshness_status=info_fresh,
            eod_latest_session=self.eod_latest_session,
            observation_timestamp=obs_ts,
        )

        if self.market_session == "REGULAR_MARKET_HOURS":
            if readiness["live_ready"]:
                active_src = f"{self.selected_broker.upper()}_LIVE"
                live_ok = True
                freshness = "LIVE"
                reason = None
            else:
                active_src = None
                live_ok = False
                freshness = "STALE" if readiness["state"] == LiveDataReadiness.LIVE_DATA_STALE.value else "UNAVAILABLE"
                reason = readiness["plain_english"]
        elif self.market_session == "POST_MARKET_PRE_EOD" and not eod_synced_today:
            last_sess_cap = str(caps.get("last_completed_session") or RouterCapabilityState.NOT_SUPPORTED.value)
            if authed and last_sess_cap == RouterCapabilityState.AVAILABLE.value:
                active_src = f"{self.selected_broker.upper()}_COMPLETED_SESSION"
                live_ok = False
                freshness = "HISTORICAL_EOD"
                reason = (
                    "Market closed; using selected broker's completed session data while awaiting today's NSE EOD sync."
                )
            else:
                active_src = None
                live_ok = False
                freshness = "UNAVAILABLE"
                reason = readiness["plain_english"]
        else:
            active_src = None
            live_ok = False
            freshness = "HISTORICAL_EOD" if self.eod_latest_session else "UNAVAILABLE"
            reason = readiness["plain_english"]

        return {
            "selected_broker": self.selected_broker,
            "selected_broker_display": info.get("display_name"),
            "authenticated": authed,
            "live_data_capability": live_cap,
            "live_data_readiness": readiness["state"],
            "live_data_readiness_detail": readiness,
            "market_session": self.market_session,
            "active_live_source": active_src,
            "live_available": live_ok,
            "freshness_state": freshness,
            "latest_observation_timestamp": obs_ts,
            "exchange_session_date": today_str if live_ok else self.eod_latest_session,
            "unavailable_reason": reason,
            "historical_fallback": hist_fallback,
            "cross_broker_fallback_used": False,
            "auto_broker_auth": False,
            "order_execution_enabled": False,
        }

    def route_symbol_observation(
        self,
        *,
        symbol: str,
        adapter: Optional[UnifiedMarketDataAdapter] = None,
        eod_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Route a single symbol observation without cross-broker switching or stale-as-live mixing."""
        sym = str(symbol or "").strip().upper()
        global_st = self.resolve_global_status()

        if self.market_session == "REGULAR_MARKET_HOURS" and global_st["live_available"] and adapter is not None:
            if adapter.provider_id == self.selected_broker:
                obs = adapter.get_quote(sym)
                if obs.price is not None and obs.freshness == "LIVE" and obs.observation_timestamp:
                    sym_ready = compute_live_data_readiness(
                        selected_broker=self.selected_broker,
                        broker_display=global_st.get("selected_broker_display"),
                        authenticated=True,
                        live_cap=global_st.get("live_data_capability") or RouterCapabilityState.AVAILABLE.value,
                        market_session=self.market_session,
                        freshness_status="LIVE",
                        eod_latest_session=self.eod_latest_session,
                        observation_timestamp=obs.observation_timestamp,
                        has_symbol_observation=True,
                        symbol=sym,
                    )
                    return {
                        "symbol": sym,
                        "price_provenance": classify_price_freshness(
                            price=obs.price,
                            source=obs.source_type,
                            session_date=obs.exchange_session_date,
                            observation_timestamp=obs.observation_timestamp,
                            declared_freshness="LIVE",
                        ),
                        "live_data_readiness": sym_ready["state"],
                        "live_data_unavailable_reason": None,
                        "historical_fallback_used": False,
                        "cross_broker_fallback_used": False,
                        "order_execution_enabled": False,
                    }
                sym_fresh = "STALE" if obs.freshness == "STALE" else "UNAVAILABLE"
                sym_ready = compute_live_data_readiness(
                    selected_broker=self.selected_broker,
                    broker_display=global_st.get("selected_broker_display"),
                    authenticated=True,
                    live_cap=global_st.get("live_data_capability") or RouterCapabilityState.AVAILABLE.value,
                    market_session=self.market_session,
                    freshness_status=sym_fresh,
                    eod_latest_session=self.eod_latest_session,
                    observation_timestamp=obs.observation_timestamp,
                    has_symbol_observation=False,
                    symbol=sym,
                )
                return {
                    "symbol": sym,
                    "price_provenance": classify_price_freshness(
                        price=None,
                        source=f"{self.selected_broker.upper()}_UNAVAILABLE",
                        session_date=None,
                        observation_timestamp=None,
                        declared_freshness=sym_fresh,
                    ),
                    "live_data_readiness": sym_ready["state"],
                    "live_data_unavailable_reason": obs.error_reason or sym_ready["plain_english"],
                    "historical_fallback_price": eod_price,
                    "historical_fallback_session": self.eod_latest_session,
                    "historical_fallback_used": False,
                    "cross_broker_fallback_used": False,
                    "order_execution_enabled": False,
                }

        prov = classify_price_freshness(
            price=eod_price,
            source="PUBLIC_NSE_EOD",
            session_date=self.eod_latest_session,
            observation_timestamp=None,
            declared_freshness="HISTORICAL_EOD" if eod_price is not None else "UNAVAILABLE",
            reference_date=self.now_ist.date(),
        )
        return {
            "symbol": sym,
            "price_provenance": prov,
            "live_data_readiness": global_st["live_data_readiness"],
            "live_data_unavailable_reason": global_st["unavailable_reason"],
            "historical_fallback_used": eod_price is not None,
            "cross_broker_fallback_used": False,
            "order_execution_enabled": False,
        }


class SymbolCoverageState(str, Enum):
    """Deterministic per-symbol live quote coverage states (Lesson 11.6.69)."""

    SYMBOL_SUPPORTED = "SYMBOL_SUPPORTED"
    SYMBOL_NOT_SUPPORTED = "SYMBOL_NOT_SUPPORTED"
    SYMBOL_NOT_SUBSCRIBED = "SYMBOL_NOT_SUBSCRIBED"
    WAITING_FOR_FIRST_TICK = "WAITING_FOR_FIRST_TICK"
    LIVE_DATA_READY = "LIVE_DATA_READY"
    LIVE_DATA_STALE = "LIVE_DATA_STALE"
    LIVE_DATA_UNAVAILABLE = "LIVE_DATA_UNAVAILABLE"
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    INSUFFICIENT_MARKET_DATA = "INSUFFICIENT_MARKET_DATA"


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def evaluate_symbol_live_coverage(
    *,
    symbol: str,
    exchange: str = "NSE",
    selected_broker: Optional[str],
    authenticated: bool,
    broker_capability: str,
    ws_connected: bool,
    subscribed: bool,
    token_mapping_valid: bool = True,
    observation: Optional[Mapping[str, Any]] = None,
    market_session: str = "MARKET_CLOSED",
    freshness_ttl_seconds: float = 15.0,
    now_utc: Optional[datetime] = None,
    eod_latest_session: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate live quote readiness for a single symbol without fabricating timestamps or switching brokers."""
    sym = str(symbol or "").strip().upper()
    exch = str(exchange or "NSE").strip().upper() or "NSE"
    broker = str(selected_broker or "").strip().lower() or None
    cap = str(broker_capability or "UNVERIFIED").strip().upper()
    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

    obs_ts_raw = (observation or {}).get("observation_timestamp") if observation else None
    exch_ts_raw = (observation or {}).get("exchange_timestamp") if observation else None
    price_raw = (observation or {}).get("price") if observation else None
    src_raw = (observation or {}).get("source") if observation else None
    is_duplicate = bool((observation or {}).get("is_duplicate", False))
    is_out_of_order = bool((observation or {}).get("is_out_of_order", False))

    obs_dt = _parse_iso_utc(obs_ts_raw)
    exch_dt = _parse_iso_utc(exch_ts_raw)
    effective_dt = exch_dt or obs_dt
    age_sec: Optional[float] = None
    if effective_dt is not None:
        age_sec = round(max(0.0, (ref_now - effective_dt).total_seconds()), 2)

    valid_price = False
    if price_raw is not None and not isinstance(price_raw, bool):
        try:
            pf = float(price_raw)
            valid_price = pf == pf and pf > 0
        except (TypeError, ValueError):
            valid_price = False

    sub_status = "SUBSCRIBED" if subscribed else "NOT_SUBSCRIBED"
    obs_freshness = "UNAVAILABLE"
    reason: Optional[str] = None
    state: SymbolCoverageState

    if not broker:
        state = SymbolCoverageState.LIVE_DATA_UNAVAILABLE
        reason = "NO_BROKER_SELECTED"
    elif not authenticated:
        state = SymbolCoverageState.AUTHENTICATION_REQUIRED
        reason = "SELECTED_BROKER_UNAUTHENTICATED"
    elif cap in ("NOT_SUPPORTED", "UNSUPPORTED", "NOT_ENTITLED", "UNVERIFIED", "NOT_CONFIGURED"):
        state = SymbolCoverageState.SYMBOL_NOT_SUPPORTED
        reason = f"BROKER_CAPABILITY_{cap}"
    elif not token_mapping_valid:
        state = SymbolCoverageState.LIVE_DATA_UNAVAILABLE
        reason = "INVALID_SYMBOL_TOKEN_MAPPING"
    elif not ws_connected:
        state = SymbolCoverageState.LIVE_DATA_UNAVAILABLE
        reason = "WEBSOCKET_DISCONNECTED"
    elif not subscribed:
        state = SymbolCoverageState.SYMBOL_NOT_SUBSCRIBED
        reason = "SYMBOL_NOT_SUBSCRIBED"
    elif not observation:
        state = SymbolCoverageState.WAITING_FOR_FIRST_TICK
        reason = "NO_FIRST_TICK_RECEIVED"
    elif is_out_of_order:
        state = SymbolCoverageState.LIVE_DATA_STALE
        obs_freshness = "STALE"
        reason = "OUT_OF_ORDER_TICK_REJECTED"
    elif is_duplicate:
        state = SymbolCoverageState.LIVE_DATA_STALE
        obs_freshness = "STALE"
        reason = "DUPLICATE_TICK_IGNORED"
    elif not valid_price or effective_dt is None:
        state = SymbolCoverageState.INSUFFICIENT_MARKET_DATA
        obs_freshness = "INSUFFICIENT_HISTORY"
        reason = "MISSING_PRICE_OR_TIMESTAMP"
    elif market_session != "REGULAR_MARKET_HOURS":
        state = SymbolCoverageState.LIVE_DATA_STALE
        obs_freshness = "STALE"
        reason = f"OUTSIDE_TRADING_HOURS ({market_session})"
    elif age_sec is not None and age_sec > freshness_ttl_seconds:
        state = SymbolCoverageState.LIVE_DATA_STALE
        obs_freshness = "STALE"
        reason = f"TICK_STALE ({age_sec}s > {freshness_ttl_seconds}s TTL)"
    else:
        state = SymbolCoverageState.LIVE_DATA_READY
        obs_freshness = "LIVE"
        reason = None

    return {
        "symbol": sym,
        "exchange": exch,
        "selected_broker": broker,
        "coverage_state": state.value,
        "broker_capability": cap,
        "subscription_status": sub_status,
        "token_mapping_valid": bool(token_mapping_valid),
        "last_observation_timestamp": str(obs_ts_raw) if obs_ts_raw else None,
        "exchange_timestamp": str(exch_ts_raw) if exch_ts_raw else None,
        "observation_freshness": obs_freshness,
        "age_seconds": age_sec,
        "data_source": str(src_raw) if src_raw else (f"{broker.upper()}_WS" if (broker and state is SymbolCoverageState.LIVE_DATA_READY) else "UNAVAILABLE"),
        "live_ready": state is SymbolCoverageState.LIVE_DATA_READY,
        "historical_eod_session": eod_latest_session,
        "unavailable_reason": reason,
        "cross_broker_fallback_used": False,
        "order_execution_enabled": False,
    }


def build_symbol_coverage_summary(records: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
    """Summarize per-symbol live quote coverage counts cleanly."""
    live_ready = 0
    waiting = 0
    unsupported = 0
    auth_req = 0
    stale_or_unavail = 0
    for rec in records:
        st = str(rec.get("coverage_state") or "")
        if st == SymbolCoverageState.LIVE_DATA_READY.value:
            live_ready += 1
        elif st in (
            SymbolCoverageState.SYMBOL_NOT_SUBSCRIBED.value,
            SymbolCoverageState.WAITING_FOR_FIRST_TICK.value,
            SymbolCoverageState.SYMBOL_SUPPORTED.value,
        ):
            waiting += 1
        elif st == SymbolCoverageState.SYMBOL_NOT_SUPPORTED.value:
            unsupported += 1
        elif st == SymbolCoverageState.AUTHENTICATION_REQUIRED.value:
            auth_req += 1
        else:
            stale_or_unavail += 1
    return {
        "total": len(records),
        "live_ready": live_ready,
        "waiting": waiting,
        "unsupported": unsupported,
        "auth_required": auth_req,
        "stale_or_unavailable": stale_or_unavail,
    }
