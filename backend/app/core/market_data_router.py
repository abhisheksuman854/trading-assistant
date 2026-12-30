"""Broker-Agnostic Market Data Router & Unified Adapter Contract.

Isolates broker-specific integrations behind a common read-only interface and
routes live vs completed-session vs historical NSE EOD data deterministically
without silent cross-broker substitution or stale-as-live presentation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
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
            return {
                "selected_broker": self.selected_broker,
                "selected_broker_display": "None selected",
                "authenticated": False,
                "live_data_capability": RouterCapabilityState.AUTHENTICATION_REQUIRED.value,
                "market_session": self.market_session,
                "active_live_source": None,
                "live_available": False,
                "freshness_state": "UNAVAILABLE",
                "latest_observation_timestamp": None,
                "exchange_session_date": self.eod_latest_session,
                "unavailable_reason": "No market-data broker selected. Using separately labelled Historical NSE EOD research.",
                "historical_fallback": hist_fallback,
                "cross_broker_fallback_used": False,
                "order_execution_enabled": False,
            }

        info = self.capability_matrix[self.selected_broker]
        caps = info.get("capabilities") or {}
        authed = bool(info.get("authenticated"))
        live_cap = str(caps.get("live_quote") or RouterCapabilityState.NOT_SUPPORTED.value)
        obs_ts = info.get("last_observation_timestamp")

        if self.market_session == "REGULAR_MARKET_HOURS":
            if authed and live_cap == RouterCapabilityState.AVAILABLE.value:
                active_src = f"{self.selected_broker.upper()}_LIVE"
                live_ok = True
                freshness = "LIVE"
                reason = None
            else:
                active_src = None
                live_ok = False
                freshness = "UNAVAILABLE"
                reason = (
                    f"{info.get('display_name')} is not authenticated for live data."
                    if not authed
                    else f"{info.get('display_name')} live quote capability is {live_cap}."
                )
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
                reason = (
                    f"Market closed and today's NSE EOD is not synced yet; {info.get('display_name')} completed session is {last_sess_cap}."
                )
        else:
            active_src = None
            live_ok = False
            freshness = "HISTORICAL_EOD" if self.eod_latest_session else "UNAVAILABLE"
            reason = (
                f"NSE regular session is inactive ({self.market_session}); historical research uses {self.eod_archive_source} ({self.eod_latest_session or '--'})."
            )

        return {
            "selected_broker": self.selected_broker,
            "selected_broker_display": info.get("display_name"),
            "authenticated": authed,
            "live_data_capability": live_cap,
            "market_session": self.market_session,
            "active_live_source": active_src,
            "live_available": live_ok,
            "freshness_state": freshness,
            "latest_observation_timestamp": obs_ts,
            "exchange_session_date": today_str if live_ok else self.eod_latest_session,
            "unavailable_reason": reason,
            "historical_fallback": hist_fallback,
            "cross_broker_fallback_used": False,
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
                if obs.price is not None and obs.freshness == "LIVE":
                    return {
                        "symbol": sym,
                        "price_provenance": classify_price_freshness(
                            price=obs.price,
                            source=obs.source_type,
                            session_date=obs.exchange_session_date,
                            observation_timestamp=obs.observation_timestamp,
                            declared_freshness="LIVE",
                        ),
                        "live_data_unavailable_reason": None,
                        "historical_fallback_used": False,
                        "order_execution_enabled": False,
                    }
                return {
                    "symbol": sym,
                    "price_provenance": classify_price_freshness(
                        price=None,
                        source=f"{self.selected_broker.upper()}_UNAVAILABLE",
                        session_date=None,
                        observation_timestamp=None,
                        declared_freshness="UNAVAILABLE",
                    ),
                    "live_data_unavailable_reason": obs.error_reason or "LIVE_DATA_UNAVAILABLE_FOR_SYMBOL",
                    "historical_fallback_price": eod_price,
                    "historical_fallback_session": self.eod_latest_session,
                    "historical_fallback_used": False,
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
            "live_data_unavailable_reason": global_st["unavailable_reason"],
            "historical_fallback_used": eod_price is not None,
            "order_execution_enabled": False,
        }
