"""Provider-neutral multi-broker contracts, capability descriptors, and registry."""

from backend.app.brokers.capabilities import (
    ANGEL_ONE_DESCRIPTOR,
    GROWW_DESCRIPTOR,
    ZERODHA_DESCRIPTOR,
    BrokerCapability,
    BrokerProviderDescriptor,
    CapabilityState,
)
from backend.app.brokers.contracts import (
    ConnectionState,
    DataProvenance,
    HistoricalDataResponse,
    InstrumentIdentity,
    MarketQuote,
    OhlcvCandle,
    OpenPosition,
    PortfolioHolding,
    ProviderId,
)
from backend.app.brokers.data_service import UnifiedBrokerDataService
from backend.app.brokers.registry import (
    BrokerProviderRegistry,
    DuplicateProviderError,
    UnknownProviderError,
    build_default_broker_registry,
)

__all__ = [
    "ANGEL_ONE_DESCRIPTOR",
    "BrokerCapability",
    "BrokerProviderDescriptor",
    "BrokerProviderRegistry",
    "CapabilityState",
    "ConnectionState",
    "DataProvenance",
    "DuplicateProviderError",
    "GROWW_DESCRIPTOR",
    "HistoricalDataResponse",
    "InstrumentIdentity",
    "MarketQuote",
    "OhlcvCandle",
    "OpenPosition",
    "PortfolioHolding",
    "ProviderId",
    "UnifiedBrokerDataService",
    "UnknownProviderError",
    "ZERODHA_DESCRIPTOR",
    "build_default_broker_registry",
]
