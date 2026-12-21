"""
TradeLens AI - Yahoo Finance Data Provider
Pulls live & delayed OHLCV candles for NSE tickers (e.g. RELIANCE.NS, NESTLEIND.NS).
Live/default mode never silently substitutes SampleUniverseProvider fixtures;
synthetic fallback requires explicit `allow_sample_fallback=True`.
"""
from datetime import datetime, timezone
import importlib
from typing import List, Dict, Any, Optional
from .base import DataStatus, MarketDataProvider, issue_provenance_seal


class YahooFinanceProvider(MarketDataProvider):
    def __init__(
        self,
        *,
        allow_sample_fallback: bool = False,
        yfinance_module: Any = None,
    ) -> None:
        self.allow_sample_fallback = bool(allow_sample_fallback)
        self._yfinance_module = yfinance_module
        self.last_error: Optional[str] = None
        self.last_status: str = DataStatus.UNAVAILABLE

    def get_candles(self, symbol: str, interval: str = "1d", limit: int = 60) -> List[Dict[str, Any]]:
        ticker_sym = f"{symbol}.NS" if not symbol.endswith(".NS") else symbol
        self.last_error = None
        try:
            yf = self._yfinance_module if self._yfinance_module is not None else importlib.import_module("yfinance")
            ticker = yf.Ticker(ticker_sym)
            df = ticker.history(period="3mo", interval=interval)

            candles: List[Dict[str, Any]] = []
            if df is not None:
                for idx, row in df.iterrows():
                    ts_str = idx.isoformat() if hasattr(idx, "isoformat") else str(idx)
                    candles.append({
                        "timestamp": ts_str,
                        "open": round(float(row["Open"]), 2),
                        "high": round(float(row["High"]), 2),
                        "low": round(float(row["Low"]), 2),
                        "close": round(float(row["Close"]), 2),
                        "volume": int(row["Volume"]),
                        "candle_status": DataStatus.HISTORICAL,
                    })
            if candles:
                self.last_status = DataStatus.HISTORICAL
                return candles[-limit:]
            self.last_status = DataStatus.UNAVAILABLE
            self.last_error = f"Empty Yahoo Finance candle history for {ticker_sym}."
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
            print(f"[!] Error fetching from Yahoo Finance for {symbol}: {e}")

        if self.allow_sample_fallback:
            from .sample_universe import SampleUniverseProvider
            self.last_status = DataStatus.SIMULATED
            return SampleUniverseProvider().get_candles(symbol, limit=limit)

        self.last_status = DataStatus.UNAVAILABLE
        return []

    def get_quote(self, symbol: str) -> Dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        candles = self.get_candles(symbol, limit=1)
        if candles:
            last = candles[-1]
            status = str(last.get("candle_status") or self.last_status or DataStatus.HISTORICAL)
            seal_prov = DataStatus.SIMULATED if status == DataStatus.SIMULATED else DataStatus.HISTORICAL
            quote_payload: Dict[str, Any] = {
                "symbol": symbol,
                "provider": "SAMPLE_UNIVERSE" if status == DataStatus.SIMULATED else "YAHOO_FINANCE",
                "ltp": last["close"],
                "open": last["open"],
                "high": last["high"],
                "low": last["low"],
                "volume": last["volume"],
                "volume_status": DataStatus.HISTORICAL if status != DataStatus.SIMULATED else DataStatus.SIMULATED,
                "data_status": status,
                "last_updated_at": now_iso,
            }
            quote_payload["_provenance_seal"] = issue_provenance_seal(
                self, seal_prov, symbol=symbol, record=quote_payload
            )
            return quote_payload
        return {
            "symbol": symbol,
            "provider": "YAHOO_FINANCE",
            "status": DataStatus.UNAVAILABLE,
            "data_status": DataStatus.UNAVAILABLE,
            "error": self.last_error or "Yahoo Finance quote unavailable.",
            "last_updated_at": now_iso,
        }

    def get_fundamentals(self, symbol: str) -> Dict[str, Any]:
        if self.allow_sample_fallback:
            from .sample_universe import SampleUniverseProvider
            return SampleUniverseProvider().get_fundamentals(symbol)
        return {
            "symbol": symbol,
            "status": DataStatus.UNAVAILABLE,
            "data_status": DataStatus.UNAVAILABLE,
            "source": "YAHOO_FINANCE_UNAVAILABLE",
            "is_available": False,
            "reason": "Verified fundamental financial statements are unavailable unless explicitly in simulated mode.",
        }

    def get_option_chain(self, symbol: str, expiry: Optional[str] = None) -> Optional[Dict[float, Dict[str, Any]]]:
        if self.allow_sample_fallback:
            from .sample_universe import SampleUniverseProvider
            return SampleUniverseProvider().get_option_chain(symbol, expiry)
        return None

