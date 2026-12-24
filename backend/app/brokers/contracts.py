"""Provider-neutral broker contracts for TradeLens AI (read-only foundation)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
import math
from typing import Optional, Tuple


class ProviderId(str, Enum):
    """Stable identifiers for supported and planned Indian broker integrations."""

    ANGEL_ONE = "angel_one"
    GROWW = "groww"
    ZERODHA = "zerodha"


class ConnectionState(str, Enum):
    """Explicit broker lifecycle states. Authentication never implies an active data feed."""

    NOT_CONFIGURED = "NOT_CONFIGURED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    AUTHENTICATED = "AUTHENTICATED"
    CONNECTED = "CONNECTED"
    DISCONNECTED = "DISCONNECTED"
    ERROR = "ERROR"

    @property
    def is_authenticated(self) -> bool:
        return self in {ConnectionState.AUTHENTICATED, ConnectionState.CONNECTED}

    @property
    def is_data_connected(self) -> bool:
        return self is ConnectionState.CONNECTED


def _require_non_empty(value: str, field_name: str) -> str:
    clean = str(value or "").strip()
    if not clean:
        raise ValueError(f"{field_name} must be a non-empty string.")
    return clean


def _validate_optional_finite_float(value: Optional[float], field_name: str) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be numeric or None, not bool.")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be finite, got {value!r}.")
    return num


def _validate_optional_int(value: Optional[int], field_name: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer or None, not bool.")
    return int(value)


@dataclass(frozen=True)
class DataProvenance:
    """Origin, availability, and freshness metadata for any broker-supplied record."""

    provider_id: ProviderId
    source: str
    availability_status: str
    freshness_status: str
    exchange_timestamp: Optional[datetime] = None
    received_timestamp: Optional[datetime] = None
    session_date: Optional[date] = None
    note: Optional[str] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "source", _require_non_empty(self.source, "source"))
        object.__setattr__(
            self,
            "availability_status",
            _require_non_empty(self.availability_status, "availability_status"),
        )
        object.__setattr__(
            self,
            "freshness_status",
            _require_non_empty(self.freshness_status, "freshness_status"),
        )


@dataclass(frozen=True)
class InstrumentIdentity:
    """
    Canonical provider-aware instrument identity.
    Exchange, segment, expiry, strike, and derivative_type remain distinct so symbols never merge blindly.
    """

    provider_id: ProviderId
    exchange: str
    trading_symbol: str
    segment: str
    provider_instrument_token: str
    isin: Optional[str] = None
    expiry: Optional[date] = None
    strike: Optional[float] = None
    derivative_type: Optional[str] = None
    currency: str = "INR"
    quantity_unit: str = "SHARES"

    def __post_init__(self) -> None:
        object.__setattr__(self, "exchange", _require_non_empty(self.exchange, "exchange").upper())
        object.__setattr__(
            self,
            "trading_symbol",
            _require_non_empty(self.trading_symbol, "trading_symbol").upper(),
        )
        object.__setattr__(self, "segment", _require_non_empty(self.segment, "segment").upper())
        object.__setattr__(
            self,
            "provider_instrument_token",
            _require_non_empty(self.provider_instrument_token, "provider_instrument_token"),
        )
        object.__setattr__(self, "strike", _validate_optional_finite_float(self.strike, "strike"))
        object.__setattr__(self, "currency", _require_non_empty(self.currency, "currency").upper())
        object.__setattr__(
            self,
            "quantity_unit",
            _require_non_empty(self.quantity_unit, "quantity_unit").upper(),
        )


@dataclass(frozen=True)
class MarketQuote:
    """Provider-neutral quote snapshot; missing values remain None and never default to 0."""

    instrument: InstrumentIdentity
    provenance: DataProvenance
    last_price: Optional[float] = None
    open_price: Optional[float] = None
    high_price: Optional[float] = None
    low_price: Optional[float] = None
    prev_close: Optional[float] = None
    volume: Optional[int] = None
    open_interest: Optional[int] = None
    bid_price: Optional[float] = None
    ask_price: Optional[float] = None

    def __post_init__(self) -> None:
        for attr in ("last_price", "open_price", "high_price", "low_price", "prev_close", "bid_price", "ask_price"):
            object.__setattr__(self, attr, _validate_optional_finite_float(getattr(self, attr), attr))
        for attr in ("volume", "open_interest"):
            object.__setattr__(self, attr, _validate_optional_int(getattr(self, attr), attr))


@dataclass(frozen=True)
class OhlcvCandle:
    """Provider-neutral OHLCV bar; missing prices or volume remain None."""

    instrument: InstrumentIdentity
    interval: str
    session_date: Optional[date]
    timestamp: Optional[datetime]
    provenance: DataProvenance
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    close: Optional[float] = None
    volume: Optional[int] = None
    open_interest: Optional[int] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "interval", _require_non_empty(self.interval, "interval").upper())
        for attr in ("open", "high", "low", "close"):
            object.__setattr__(self, attr, _validate_optional_finite_float(getattr(self, attr), attr))
        for attr in ("volume", "open_interest"):
            object.__setattr__(self, attr, _validate_optional_int(getattr(self, attr), attr))


@dataclass(frozen=True)
class HistoricalDataResponse:
    """Historical candle series response with explicit interval and provenance."""

    instrument: InstrumentIdentity
    interval: str
    candles: Tuple[OhlcvCandle, ...]
    provenance: DataProvenance

    def __post_init__(self) -> None:
        object.__setattr__(self, "interval", _require_non_empty(self.interval, "interval").upper())
        object.__setattr__(self, "candles", tuple(self.candles))


@dataclass(frozen=True)
class PortfolioHolding:
    """Demat / delivery holding contract (kept distinct from intraday/derivative OpenPosition)."""

    instrument: InstrumentIdentity
    provenance: DataProvenance
    quantity: Optional[int] = None
    average_price: Optional[float] = None
    last_price: Optional[float] = None
    pnl: Optional[float] = None
    currency: str = "INR"

    def __post_init__(self) -> None:
        object.__setattr__(self, "quantity", _validate_optional_int(self.quantity, "quantity"))
        for attr in ("average_price", "last_price", "pnl"):
            object.__setattr__(self, attr, _validate_optional_finite_float(getattr(self, attr), attr))
        object.__setattr__(self, "currency", _require_non_empty(self.currency, "currency").upper())


@dataclass(frozen=True)
class OpenPosition:
    """Open trading position contract (kept distinct from PortfolioHolding)."""

    instrument: InstrumentIdentity
    provenance: DataProvenance
    net_quantity: Optional[int] = None
    buy_quantity: Optional[int] = None
    sell_quantity: Optional[int] = None
    buy_average_price: Optional[float] = None
    sell_average_price: Optional[float] = None
    last_price: Optional[float] = None
    realised_pnl: Optional[float] = None
    unrealised_pnl: Optional[float] = None
    total_pnl: Optional[float] = None
    product_type: Optional[str] = None
    currency: str = "INR"

    def __post_init__(self) -> None:
        for attr in ("net_quantity", "buy_quantity", "sell_quantity"):
            object.__setattr__(self, attr, _validate_optional_int(getattr(self, attr), attr))
        for attr in (
            "buy_average_price",
            "sell_average_price",
            "last_price",
            "realised_pnl",
            "unrealised_pnl",
            "total_pnl",
        ):
            object.__setattr__(self, attr, _validate_optional_finite_float(getattr(self, attr), attr))
        object.__setattr__(self, "currency", _require_non_empty(self.currency, "currency").upper())
