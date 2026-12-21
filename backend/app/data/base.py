"""
TradeLens AI - Abstract Market Data Provider Interface
Ensures zero vendor lock-in. Switch seamlessly between yfinance, NSE Bhavcopy, Angel One, or Zerodha Kite.
Explicitly defines data statuses (LIVE, HISTORICAL, SIMULATED, UNAVAILABLE) to guarantee data integrity.
"""
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional


class DataStatus:
    LIVE = "LIVE"                       # Verified real-time streaming tick/quote from broker
    HISTORICAL = "HISTORICAL"           # Verified historical candle records from broker API
    SIMULATED = "SIMULATED"             # Explicitly identified benchmark / offline sample data
    UNAVAILABLE = "UNAVAILABLE"         # Data could not be retrieved from provider


_TRUST_SEAL_MARKER = object()

# Explicit allowlist mapping (module_name, class_name) -> permitted option/quote provenances.
# Official exchange provenance requires a separately approved exchange adapter and is intentionally excluded here.
_APPROVED_PROVIDER_ALLOWLIST: Dict[tuple[str, str], frozenset[str]] = {
    ("app.data.angel_one", "AngelOneSmartAPIProvider"): frozenset({"BROKER_QUOTE"}),
    ("backend.app.data.angel_one", "AngelOneSmartAPIProvider"): frozenset({"BROKER_QUOTE"}),
    ("app.data.sample_universe", "SampleUniverseProvider"): frozenset({"SIMULATED"}),
    ("backend.app.data.sample_universe", "SampleUniverseProvider"): frozenset({"SIMULATED"}),
    ("app.data.yfinance_provider", "YahooFinanceProvider"): frozenset({"HISTORICAL", "SIMULATED"}),
    ("backend.app.data.yfinance_provider", "YahooFinanceProvider"): frozenset({"HISTORICAL", "SIMULATED"}),
}


class TrustedProvenanceSeal:
    """In-process identity-sentinel provenance binding issued only by approved provider adapters."""

    __slots__ = ("_marker", "provider_class", "provider_module", "provenance", "symbol", "_record_id")

    def __init__(
        self,
        marker: object,
        provider_class: str,
        provider_module: str,
        provenance: str,
        symbol: str,
        record_id: int,
    ) -> None:
        if marker is not _TRUST_SEAL_MARKER:
            raise PermissionError("TrustedProvenanceSeal cannot be instantiated outside approved provider adapters.")
        self._marker = marker
        self.provider_class = provider_class
        self.provider_module = provider_module
        self.provenance = provenance
        self.symbol = symbol
        self._record_id = record_id

    @property
    def provider_name(self) -> str:
        return self.provider_class

    @property
    def is_valid(self) -> bool:
        return self._marker is _TRUST_SEAL_MARKER


def is_approved_provider_instance(provider: Any) -> bool:
    if not isinstance(provider, MarketDataProvider):
        return False
    cls = type(provider)
    return (cls.__module__, cls.__name__) in _APPROVED_PROVIDER_ALLOWLIST


def issue_provenance_seal(
    provider: Any,
    provenance: str,
    *,
    symbol: str,
    record: Dict[str, Any],
) -> TrustedProvenanceSeal:
    if not isinstance(provider, MarketDataProvider):
        raise PermissionError("Provenance seals may only be issued by approved MarketDataProvider instances.")
    cls = type(provider)
    key = (cls.__module__, cls.__name__)
    permitted = _APPROVED_PROVIDER_ALLOWLIST.get(key)
    if not permitted:
        raise PermissionError(f"Unapproved provider adapter for provenance seal: {cls.__module__}.{cls.__name__}")

    norm_prov = str(provenance or "").strip().upper()
    if norm_prov not in permitted:
        raise PermissionError(
            f"Provider {cls.__name__} is not permitted to issue provenance '{norm_prov}'."
        )
    if cls.__name__ == "YahooFinanceProvider" and norm_prov == "SIMULATED":
        if not bool(getattr(provider, "allow_sample_fallback", False)):
            raise PermissionError("YahooFinanceProvider cannot issue SIMULATED provenance when allow_sample_fallback is False.")

    norm_sym = str(symbol or "").strip().upper()
    if not norm_sym:
        raise ValueError("Provenance seal requires a non-empty canonical symbol.")
    if not isinstance(record, dict):
        raise TypeError("Provenance seal must be bound to an originating dict record.")

    return TrustedProvenanceSeal(
        _TRUST_SEAL_MARKER,
        cls.__name__,
        cls.__module__,
        norm_prov,
        norm_sym,
        id(record),
    )


def verify_provenance_seal(
    seal: Any,
    *,
    expected_provider: Any = None,
    expected_provenance: Optional[str] = None,
    expected_symbol: Optional[str] = None,
    expected_record: Any = None,
) -> Optional[str]:
    if not (isinstance(seal, TrustedProvenanceSeal) and seal.is_valid):
        return None
    if (seal.provider_module, seal.provider_class) not in _APPROVED_PROVIDER_ALLOWLIST:
        return None

    if expected_provider is not None:
        if isinstance(expected_provider, MarketDataProvider):
            exp_cls = type(expected_provider)
            if seal.provider_class != exp_cls.__name__ or seal.provider_module != exp_cls.__module__:
                return None
        else:
            return None

    if expected_provenance is not None:
        if seal.provenance != str(expected_provenance).strip().upper():
            return None

    if expected_symbol is not None:
        norm_expected_sym = str(expected_symbol).strip().upper()
        if not norm_expected_sym or seal.symbol != norm_expected_sym:
            return None

    if expected_record is not None:
        if id(expected_record) != seal._record_id:
            return None

    return seal.provenance


class MarketDataProvider(ABC):
    @abstractmethod
    def get_quote(self, symbol: str) -> Dict[str, Any]:
        """
        Fetch latest LTP, OHLC, Volume, data_status, and last_updated_at.
        Returns schema:
        {
            "symbol": str,
            "ltp": float,
            "open": float,
            "high": float,
            "low": float,
            "close": float,
            "volume": Optional[int],
            "volume_status": str,  # 'LIVE', 'NOT_APPLICABLE_FOR_SPOT_INDEX', 'UNAVAILABLE'
            "data_status": str,    # DataStatus.LIVE | SIMULATED | UNAVAILABLE
            "last_updated_at": str # ISO 8601 timestamp
        }
        """
        pass

    @abstractmethod
    def get_candles(self, symbol: str, interval: str = "1d", limit: int = 100) -> List[Dict[str, Any]]:
        """
        Fetch genuine historical OHLCV candle records.
        Must NOT fabricate synthetic candles if broker data is unavailable.
        Returns list of candle dicts with 'timestamp', 'open', 'high', 'low', 'close', 'volume', 'candle_status'.
        """
        pass

    @abstractmethod
    def get_fundamentals(self, symbol: str) -> Dict[str, Any]:
        """Fetch balance sheet, P&L, valuation, and governance ratios."""
        pass

    @abstractmethod
    def get_option_chain(self, symbol: str, expiry: Optional[str] = None) -> Optional[Dict[float, Dict[str, Any]]]:
        """Fetch strike-level option chain (LTP, OI, Volume, IV)."""
        pass


