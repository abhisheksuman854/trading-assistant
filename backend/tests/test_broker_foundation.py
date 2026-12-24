"""Focused unit tests for the Lesson 11.6.1 multi-broker contracts and provider registry."""

from __future__ import annotations

from datetime import date, datetime, timezone
import math
import unittest
from unittest.mock import patch

from backend.app.brokers import (
    ANGEL_ONE_DESCRIPTOR,
    BrokerCapability,
    BrokerProviderRegistry,
    CapabilityState,
    ConnectionState,
    DataProvenance,
    DuplicateProviderError,
    GROWW_DESCRIPTOR,
    HistoricalDataResponse,
    InstrumentIdentity,
    MarketQuote,
    OhlcvCandle,
    OpenPosition,
    PortfolioHolding,
    ProviderId,
    UnknownProviderError,
    ZERODHA_DESCRIPTOR,
    build_default_broker_registry,
)
from backend.app.data.angel_one import AngelOneSmartAPIProvider


class TestMultiBrokerFoundation(unittest.TestCase):
    def test_01_stable_provider_ids_and_default_registry_lookup(self) -> None:
        self.assertEqual(ProviderId.ANGEL_ONE.value, "angel_one")
        self.assertEqual(ProviderId.GROWW.value, "groww")
        self.assertEqual(ProviderId.ZERODHA.value, "zerodha")

        reg = build_default_broker_registry()
        providers = reg.list_providers()
        self.assertEqual([p.provider_id for p in providers], [ProviderId.ANGEL_ONE, ProviderId.GROWW, ProviderId.ZERODHA])
        self.assertEqual(reg.get("angel_one"), ANGEL_ONE_DESCRIPTOR)
        self.assertEqual(reg.get(ProviderId.GROWW), GROWW_DESCRIPTOR)
        self.assertEqual(reg.get("zerodha"), ZERODHA_DESCRIPTOR)

    def test_02_duplicate_and_unknown_provider_handling(self) -> None:
        reg = BrokerProviderRegistry()
        reg.register(ANGEL_ONE_DESCRIPTOR)
        with self.assertRaises(DuplicateProviderError):
            reg.register(ANGEL_ONE_DESCRIPTOR)

        with self.assertRaises(UnknownProviderError):
            reg.get("groww")
        with self.assertRaises(UnknownProviderError):
            reg.get("unknown_broker")

    def test_03_capability_states_and_planned_providers(self) -> None:
        reg = build_default_broker_registry()

        # Angel One reflects verified SmartAPI implementation only
        self.assertEqual(reg.get_capability_state("angel_one", BrokerCapability.LIVE_QUOTES), CapabilityState.SUPPORTED)
        self.assertEqual(reg.get_capability_state("angel_one", BrokerCapability.WEBSOCKET_TICKS), CapabilityState.SUPPORTED)
        self.assertEqual(reg.get_capability_state("angel_one", BrokerCapability.OPEN_POSITIONS), CapabilityState.SUPPORTED)
        self.assertEqual(reg.get_capability_state("angel_one", BrokerCapability.PORTFOLIO_HOLDINGS), CapabilityState.UNSUPPORTED)
        self.assertEqual(reg.get_capability_state("angel_one", BrokerCapability.OPTION_CHAIN), CapabilityState.UNSUPPORTED)
        self.assertEqual(reg.get_capability_state("angel_one", BrokerCapability.ORDER_EXECUTION), CapabilityState.UNSUPPORTED)

        # Groww supports implemented authentication only; other capabilities remain NOT_CONFIGURED / NOT_VERIFIED / UNSUPPORTED
        groww_desc = reg.get(ProviderId.GROWW)
        self.assertEqual(groww_desc.connection_state, ConnectionState.NOT_CONFIGURED)
        self.assertTrue(groww_desc.read_only)
        self.assertEqual(groww_desc.capabilities[BrokerCapability.AUTHENTICATION], CapabilityState.SUPPORTED)
        self.assertEqual(groww_desc.capabilities[BrokerCapability.ORDER_EXECUTION], CapabilityState.UNSUPPORTED)
        for cap, state in groww_desc.capabilities.items():
            if cap is not BrokerCapability.AUTHENTICATION:
                self.assertNotEqual(state, CapabilityState.SUPPORTED, f"groww.{cap.value} must not be SUPPORTED")

        z_desc = reg.get(ProviderId.ZERODHA)
        self.assertEqual(z_desc.connection_state, ConnectionState.NOT_CONFIGURED)
        self.assertTrue(z_desc.read_only)
        self.assertEqual(reg.get_capability_state(ProviderId.ZERODHA, BrokerCapability.PORTFOLIO_HOLDINGS), CapabilityState.SUPPORTED)
        self.assertEqual(reg.get_capability_state(ProviderId.ZERODHA, BrokerCapability.OPEN_POSITIONS), CapabilityState.SUPPORTED)
        self.assertEqual(reg.get_capability_state(ProviderId.ZERODHA, BrokerCapability.LIVE_QUOTES), CapabilityState.NOT_CONFIGURED)
        self.assertEqual(reg.get_capability_state(ProviderId.ZERODHA, BrokerCapability.ORDER_EXECUTION), CapabilityState.UNSUPPORTED)

    def test_04_authentication_vs_connection_distinction(self) -> None:
        self.assertFalse(ConnectionState.AUTH_REQUIRED.is_authenticated)
        self.assertFalse(ConnectionState.AUTH_REQUIRED.is_data_connected)
        self.assertTrue(ConnectionState.AUTHENTICATED.is_authenticated)
        self.assertFalse(ConnectionState.AUTHENTICATED.is_data_connected)
        self.assertTrue(ConnectionState.CONNECTED.is_authenticated)
        self.assertTrue(ConnectionState.CONNECTED.is_data_connected)
        self.assertFalse(ConnectionState.DISCONNECTED.is_data_connected)

    def test_05_quote_and_candle_validation_and_missing_values_stay_none(self) -> None:
        inst = InstrumentIdentity(
            provider_id=ProviderId.ANGEL_ONE,
            exchange="NSE",
            trading_symbol="RELIANCE",
            segment="CM",
            provider_instrument_token="2885",
        )
        prov = DataProvenance(
            provider_id=ProviderId.ANGEL_ONE,
            source="BROKER_QUOTE",
            availability_status="UNAVAILABLE",
            freshness_status="UNAVAILABLE",
            session_date=date(2026, 12, 21),
        )
        quote = MarketQuote(instrument=inst, provenance=prov, last_price=None, volume=None)
        self.assertIsNone(quote.last_price)
        self.assertIsNone(quote.open_price)
        self.assertIsNone(quote.volume)
        self.assertIsNone(quote.open_interest)

        candle = OhlcvCandle(
            instrument=inst,
            interval="1D",
            session_date=date(2026, 12, 21),
            timestamp=None,
            provenance=prov,
            open=1241.1,
            close=1244.0,
        )
        self.assertIsNone(candle.high)
        self.assertIsNone(candle.low)
        self.assertIsNone(candle.volume)

        hist = HistoricalDataResponse(instrument=inst, interval="1D", candles=(candle,), provenance=prov)
        self.assertEqual(hist.provenance.source, "BROKER_QUOTE")
        self.assertEqual(len(hist.candles), 1)

        with self.assertRaises(ValueError):
            MarketQuote(instrument=inst, provenance=prov, last_price=math.nan)
        with self.assertRaises(ValueError):
            OhlcvCandle(instrument=inst, interval="1D", session_date=None, timestamp=None, provenance=prov, close=True)

    def test_06_exchange_derivative_identity_and_holdings_vs_positions(self) -> None:
        nse_eq = InstrumentIdentity(
            provider_id=ProviderId.ZERODHA,
            exchange="NSE",
            trading_symbol="NIFTY",
            segment="CM",
            provider_instrument_token="256265",
        )
        bse_eq = InstrumentIdentity(
            provider_id=ProviderId.ZERODHA,
            exchange="BSE",
            trading_symbol="NIFTY",
            segment="CM",
            provider_instrument_token="999001",
        )
        nse_opt = InstrumentIdentity(
            provider_id=ProviderId.ZERODHA,
            exchange="NFO",
            trading_symbol="NIFTY26DEC25000CE",
            segment="FO",
            provider_instrument_token="555001",
            expiry=date(2026, 12, 31),
            strike=25000.0,
            derivative_type="CE",
            quantity_unit="CONTRACTS",
        )
        self.assertNotEqual(nse_eq, bse_eq)
        self.assertNotEqual(nse_eq, nse_opt)
        self.assertEqual(nse_opt.strike, 25000.0)
        self.assertEqual(nse_opt.derivative_type, "CE")

        prov = DataProvenance(
            provider_id=ProviderId.ANGEL_ONE,
            source="BROKER_REST",
            availability_status="AVAILABLE",
            freshness_status="FRESH",
            received_timestamp=datetime(2026, 12, 24, 5, 0, tzinfo=timezone.utc),
        )
        holding = PortfolioHolding(instrument=nse_eq, provenance=prov, quantity=10, average_price=100.0)
        position = OpenPosition(instrument=nse_opt, provenance=prov, net_quantity=75, product_type="NRML")
        self.assertIsNot(type(holding), type(position))
        self.assertEqual(holding.quantity, 10)
        self.assertIsNone(holding.pnl)
        self.assertEqual(position.net_quantity, 75)
        self.assertIsNone(position.total_pnl)

    def test_07_registry_makes_zero_network_calls_and_preserves_angel_one(self) -> None:
        with patch("urllib.request.urlopen", side_effect=AssertionError("Network call forbidden")), patch(
            "socket.create_connection", side_effect=AssertionError("Socket connection forbidden")
        ):
            reg = build_default_broker_registry()
            _ = reg.list_providers()
            _ = reg.get_capabilities("angel_one")
            provider = AngelOneSmartAPIProvider(api_key="", client_code="", password="", totp_secret="")
            self.assertFalse(provider.is_authenticated)


if __name__ == "__main__":
    unittest.main()
