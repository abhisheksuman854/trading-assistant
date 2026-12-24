"""Broker capability declarations grounded in verified implementation evidence."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Mapping

from backend.app.brokers.contracts import ConnectionState, ProviderId


class CapabilityState(str, Enum):
    """Explicit capability support status. Unknown capabilities must never be marked SUPPORTED."""

    SUPPORTED = "SUPPORTED"
    UNSUPPORTED = "UNSUPPORTED"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    NOT_VERIFIED = "NOT_VERIFIED"
    UNAVAILABLE = "UNAVAILABLE"


class BrokerCapability(str, Enum):
    """Standardized read-only capabilities and explicit execution-disabled boundary."""

    AUTHENTICATION = "authentication"
    LIVE_QUOTES = "live_quotes"
    WEBSOCKET_TICKS = "websocket_ticks"
    HISTORICAL_CANDLES = "historical_candles"
    INDEX_QUOTES = "index_quotes"
    PORTFOLIO_HOLDINGS = "portfolio_holdings"
    OPEN_POSITIONS = "open_positions"
    OPTION_CHAIN = "option_chain"
    FUNDAMENTALS = "fundamentals"
    PERSONAL_WATCHLIST_SYNC = "personal_watchlist_sync"
    ORDER_EXECUTION = "order_execution"


@dataclass(frozen=True)
class BrokerProviderDescriptor:
    """Immutable descriptor of a registered broker provider and its declared capabilities."""

    provider_id: ProviderId
    display_name: str
    connection_state: ConnectionState
    capabilities: Mapping[BrokerCapability, CapabilityState]
    adapter_boundary: str
    read_only: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "capabilities", MappingProxyType(dict(self.capabilities)))


ANGEL_ONE_DESCRIPTOR = BrokerProviderDescriptor(
    provider_id=ProviderId.ANGEL_ONE,
    display_name="Angel One SmartAPI",
    connection_state=ConnectionState.AUTH_REQUIRED,
    capabilities={
        BrokerCapability.AUTHENTICATION: CapabilityState.SUPPORTED,
        BrokerCapability.LIVE_QUOTES: CapabilityState.SUPPORTED,
        BrokerCapability.WEBSOCKET_TICKS: CapabilityState.SUPPORTED,
        BrokerCapability.HISTORICAL_CANDLES: CapabilityState.SUPPORTED,
        BrokerCapability.INDEX_QUOTES: CapabilityState.SUPPORTED,
        BrokerCapability.PORTFOLIO_HOLDINGS: CapabilityState.UNSUPPORTED,
        BrokerCapability.OPEN_POSITIONS: CapabilityState.SUPPORTED,
        BrokerCapability.OPTION_CHAIN: CapabilityState.UNSUPPORTED,
        BrokerCapability.FUNDAMENTALS: CapabilityState.UNSUPPORTED,
        BrokerCapability.PERSONAL_WATCHLIST_SYNC: CapabilityState.UNSUPPORTED,
        BrokerCapability.ORDER_EXECUTION: CapabilityState.UNSUPPORTED,
    },
    adapter_boundary="backend/app/data/angel_one.py (AngelOneSmartAPIProvider) + angel_one_ws.py",
    read_only=True,
)

GROWW_DESCRIPTOR = BrokerProviderDescriptor(
    provider_id=ProviderId.GROWW,
    display_name="Groww",
    connection_state=ConnectionState.NOT_CONFIGURED,
    capabilities={
        BrokerCapability.AUTHENTICATION: CapabilityState.SUPPORTED,
        BrokerCapability.LIVE_QUOTES: CapabilityState.NOT_CONFIGURED,
        BrokerCapability.WEBSOCKET_TICKS: CapabilityState.NOT_VERIFIED,
        BrokerCapability.HISTORICAL_CANDLES: CapabilityState.NOT_VERIFIED,
        BrokerCapability.INDEX_QUOTES: CapabilityState.NOT_VERIFIED,
        BrokerCapability.PORTFOLIO_HOLDINGS: CapabilityState.NOT_VERIFIED,
        BrokerCapability.OPEN_POSITIONS: CapabilityState.NOT_VERIFIED,
        BrokerCapability.OPTION_CHAIN: CapabilityState.NOT_VERIFIED,
        BrokerCapability.FUNDAMENTALS: CapabilityState.NOT_VERIFIED,
        BrokerCapability.PERSONAL_WATCHLIST_SYNC: CapabilityState.NOT_VERIFIED,
        BrokerCapability.ORDER_EXECUTION: CapabilityState.UNSUPPORTED,
    },
    adapter_boundary="backend/app/brokers/adapters/groww_adapter.py (GrowwBrokerAdapter)",
    read_only=True,
)

ZERODHA_DESCRIPTOR = BrokerProviderDescriptor(
    provider_id=ProviderId.ZERODHA,
    display_name="Zerodha Kite",
    connection_state=ConnectionState.NOT_CONFIGURED,
    capabilities={
        BrokerCapability.AUTHENTICATION: CapabilityState.NOT_CONFIGURED,
        BrokerCapability.LIVE_QUOTES: CapabilityState.NOT_CONFIGURED,
        BrokerCapability.WEBSOCKET_TICKS: CapabilityState.NOT_CONFIGURED,
        BrokerCapability.HISTORICAL_CANDLES: CapabilityState.NOT_CONFIGURED,
        BrokerCapability.INDEX_QUOTES: CapabilityState.NOT_VERIFIED,
        BrokerCapability.PORTFOLIO_HOLDINGS: CapabilityState.SUPPORTED,
        BrokerCapability.OPEN_POSITIONS: CapabilityState.SUPPORTED,
        BrokerCapability.OPTION_CHAIN: CapabilityState.NOT_CONFIGURED,
        BrokerCapability.FUNDAMENTALS: CapabilityState.NOT_VERIFIED,
        BrokerCapability.PERSONAL_WATCHLIST_SYNC: CapabilityState.NOT_VERIFIED,
        BrokerCapability.ORDER_EXECUTION: CapabilityState.UNSUPPORTED,
    },
    adapter_boundary="backend/app/brokers/adapters/zerodha_adapter.py (ZerodhaBrokerAdapter)",
    read_only=True,
)
