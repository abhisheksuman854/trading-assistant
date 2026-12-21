import json
import shutil
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.core.options_analytics import (
    evaluate_option_chain_for_underlying,
    verify_option_contract_tradability,
)
from app.core.shortlist_engine import evaluate_single_stock_full_profile, scan_and_shortlist_universe
from app.core.suitability import determine_instrument_suitability
from app.data.angel_one import AngelOneSmartAPIProvider
from app.data.base import DataStatus, MarketDataProvider, TrustedProvenanceSeal, issue_provenance_seal, verify_provenance_seal
from app.data.sample_universe import SampleUniverseProvider, generate_candle_series
from app.data.yfinance_provider import YahooFinanceProvider
from app.main import TradeLensAppRuntime


class _FakeTimestamp:
    def __init__(self, iso_text: str):
        self._iso_text = iso_text

    def isoformat(self) -> str:
        return self._iso_text


class _FakeDataFrame:
    def __init__(self, rows):
        self._rows = rows
        self.empty = len(rows) == 0

    def iterrows(self):
        for idx, row in self._rows:
            yield idx, row


class TestYahooFinanceProviderIsolation(unittest.TestCase):
    def test_default_mode_returns_unavailable_on_empty_or_error_without_sample_fallback(self):
        class _EmptyTicker:
            def history(self, period="3mo", interval="1d"):
                return _FakeDataFrame([])

        class _FailingTicker:
            def history(self, period="3mo", interval="1d"):
                raise RuntimeError("network timeout")

        provider_empty = YahooFinanceProvider(yfinance_module=SimpleNamespace(Ticker=lambda _: _EmptyTicker()))
        candles_empty = provider_empty.get_candles("RELIANCE", interval="1d", limit=10)
        self.assertEqual(candles_empty, [])
        self.assertEqual(provider_empty.last_status, DataStatus.UNAVAILABLE)
        quote_empty = provider_empty.get_quote("RELIANCE")
        self.assertEqual(quote_empty["status"], DataStatus.UNAVAILABLE)
        self.assertEqual(quote_empty["data_status"], DataStatus.UNAVAILABLE)

        provider_fail = YahooFinanceProvider(yfinance_module=SimpleNamespace(Ticker=lambda _: _FailingTicker()))
        with patch("app.data.sample_universe.SampleUniverseProvider.get_candles") as sample_mock:
            candles_fail = provider_fail.get_candles("RELIANCE", interval="1d", limit=10)
        sample_mock.assert_not_called()
        self.assertEqual(candles_fail, [])
        self.assertEqual(provider_fail.last_status, DataStatus.UNAVAILABLE)
        self.assertIn("network timeout", provider_fail.last_error or "")

    def test_explicit_sample_fallback_opt_in_returns_simulated_candles_fundamentals_and_options(self):
        class _EmptyTicker:
            def history(self, period="3mo", interval="1d"):
                return _FakeDataFrame([])

        sample_sym = SampleUniverseProvider().stocks[0]["symbol"]

        provider = YahooFinanceProvider(
            allow_sample_fallback=True,
            yfinance_module=SimpleNamespace(Ticker=lambda _: _EmptyTicker()),
        )
        candles = provider.get_candles(sample_sym, interval="1d", limit=10)
        self.assertGreater(len(candles), 0)
        self.assertEqual(provider.last_status, DataStatus.SIMULATED)
        self.assertEqual(candles[-1]["candle_status"], DataStatus.SIMULATED)
        fundamentals = provider.get_fundamentals(sample_sym)
        self.assertGreater(len(fundamentals), 0)
        with patch("app.data.sample_universe.SampleUniverseProvider.get_option_chain", return_value={100.0: {"ce_ltp": 5.0}}) as opt_mock:
            option_chain = provider.get_option_chain(sample_sym)
        opt_mock.assert_called_once_with(sample_sym, None)
        self.assertIsNotNone(option_chain)

    def test_default_mode_fundamentals_and_option_chain_are_explicitly_unavailable(self):
        sample_sym = SampleUniverseProvider().stocks[0]["symbol"]

        provider = YahooFinanceProvider()
        with (
            patch("app.data.sample_universe.SampleUniverseProvider.get_fundamentals") as fund_mock,
            patch("app.data.sample_universe.SampleUniverseProvider.get_option_chain") as opt_mock,
        ):
            fundamentals = provider.get_fundamentals(sample_sym)
            option_chain = provider.get_option_chain(sample_sym)

        fund_mock.assert_not_called()
        opt_mock.assert_not_called()
        self.assertEqual(fundamentals["status"], DataStatus.UNAVAILABLE)
        self.assertEqual(fundamentals["data_status"], DataStatus.UNAVAILABLE)
        self.assertEqual(fundamentals["source"], "YAHOO_FINANCE_UNAVAILABLE")
        self.assertFalse(fundamentals["is_available"])
        self.assertIsNone(option_chain)

    def test_genuine_yahoo_candles_and_quote_are_preserved(self):
        rows = [
            (
                _FakeTimestamp("2026-12-14T09:15:00+05:30"),
                {"Open": 1280.0, "High": 1295.0, "Low": 1275.0, "Close": 1290.0, "Volume": 100000},
            ),
            (
                _FakeTimestamp("2026-12-15T09:15:00+05:30"),
                {"Open": 1291.0, "High": 1310.0, "Low": 1288.0, "Close": 1305.5, "Volume": 250000},
            ),
        ]

        class _ValidTicker:
            def history(self, period="3mo", interval="1d"):
                return _FakeDataFrame(rows)

        provider = YahooFinanceProvider(yfinance_module=SimpleNamespace(Ticker=lambda _: _ValidTicker()))
        candles = provider.get_candles("RELIANCE", interval="1d", limit=10)
        self.assertEqual(len(candles), 2)
        self.assertEqual(candles[-1]["close"], 1305.5)
        self.assertEqual(candles[-1]["candle_status"], DataStatus.HISTORICAL)

        quote = provider.get_quote("RELIANCE")
        self.assertEqual(quote["ltp"], 1305.5)
        self.assertEqual(quote["volume"], 250000)
        self.assertEqual(quote["data_status"], DataStatus.HISTORICAL)
        self.assertEqual(quote["volume_status"], DataStatus.HISTORICAL)


class TestTheoreticalOptionsIntegrity(unittest.TestCase):
    def test_unavailable_option_chain_never_exposes_theoretical_values_as_quoted_ltp_or_strike(self):
        res = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            expected_direction="BULLISH",
            chain_data=None,
            symbol="NIFTY",
        )
        self.assertEqual(res["option_chain_status"], "UNAVAILABLE")
        self.assertIsNone(res["recommended_strike"])
        self.assertEqual(res["theoretical_strike_estimate"], 24850.0)
        self.assertEqual(res["atm_strike"], 24850.0)
        self.assertEqual(res["provenance"], "UNAVAILABLE")
        self.assertEqual(res["theoretical_provenance"], "CALCULATED")
        self.assertEqual(res["price_source"], "THEORETICAL_BLACK_SCHOLES_MODEL")
        self.assertTrue(res["is_theoretical_only"])
        self.assertFalse(res["has_observed_ltp"])
        self.assertIsNone(res["pcr"])
        self.assertEqual(res["pcr_sentiment"], "UNAVAILABLE")
        self.assertGreater(len(res["strike_matrix"]), 0)

        for row in res["strike_matrix"]:
            self.assertIsNone(row["ltp"])
            self.assertIsNone(row["capital_required"])
            self.assertIsNone(row["break_even"])
            self.assertIsNone(row["max_risk"])
            self.assertFalse(row["is_tradable"])
            self.assertEqual(row["data_status"], "UNAVAILABLE")
            self.assertEqual(row["provenance"], "UNAVAILABLE")
            self.assertEqual(row["theoretical_provenance"], "CALCULATED")
            self.assertTrue(row["is_theoretical_only"])
            self.assertEqual(row["quote_model_status"], "THEORETICAL_MODEL_ESTIMATE_ONLY")
            self.assertIsInstance(row["theoretical_price"], float)
            self.assertGreater(row["theoretical_price"], 0.0)
            self.assertIsInstance(row["theoretical_capital_estimate"], float)
            self.assertGreater(row["theoretical_capital_estimate"], 0.0)
            self.assertIsInstance(row["theoretical_break_even_estimate"], float)

    def test_observed_option_chain_preserves_live_quoted_fields(self):
        chain_data = {
            24850.0: {
                "ce_ltp": 142.5,
                "ce_bid": 142.0,
                "ce_ask": 143.0,
                "ce_oi": 1500000,
                "ce_vol": 250000,
                "ce_oi_chg_pct": 12.4,
                "pe_ltp": 130.0,
                "pe_oi": 1800000,
                "pe_vol": 220000,
            }
        }
        res = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            expected_direction="BULLISH",
            chain_data=chain_data,
            symbol="NIFTY",
            chain_provenance="BROKER_QUOTE",
        )
        self.assertEqual(res["option_chain_status"], "LIVE")
        self.assertEqual(res["recommended_strike"], 24850.0)
        self.assertEqual(res["price_source"], "BROKER_OPTION_QUOTE")
        self.assertEqual(res["provenance"], "BROKER_QUOTE")
        self.assertFalse(res["is_theoretical_only"])
        atm_row = next(r for r in res["strike_matrix"] if r["strike"] == 24850.0)
        self.assertEqual(atm_row["ltp"], 142.5)
        self.assertEqual(atm_row["capital_required"], round(142.5 * 75, 2))
        self.assertEqual(atm_row["break_even"], round(24850.0 + 142.5, 2))
        self.assertEqual(atm_row["max_risk"], round(142.5 * 75, 2))
        self.assertEqual(atm_row["data_status"], "LIVE")
        self.assertEqual(atm_row["provenance"], "BROKER_QUOTE")
        self.assertFalse(atm_row["is_theoretical_only"])
        self.assertEqual(atm_row["quote_model_status"], "OBSERVED_MARKET_QUOTE")
        self.assertTrue(atm_row["is_tradable"])

    def test_shortlist_excludes_unavailable_option_chains_from_top_options_setups(self):
        candles = []
        for idx in range(60):
            base = 1200.0 + idx * 1.5
            candles.append({
                "timestamp": f"2026-12-15T09:{15 + idx:02d}:00+05:30" if idx < 45 else f"2026-12-15T10:{idx - 45:02d}:00+05:30",
                "open": base - 0.5,
                "high": base + 2.0,
                "low": base - 1.5,
                "close": base + 1.0,
                "volume": 50000 + idx * 500,
            })

        result = scan_and_shortlist_universe(stocks=[
            {
                "symbol": "RELIANCE",
                "name": "Reliance Industries",
                "sector": "Energy",
                "is_fno": True,
                "lot_size": 250,
                "candles": candles,
                "fundamentals": {"status": "UNAVAILABLE", "data_status": "UNAVAILABLE", "is_available": False},
                "option_chain": None,
            }
        ])
        self.assertEqual(result["top_options_setups"], [])

    def test_frontend_render_options_handles_unavailable_vs_observed_chains(self):
        node_bin = shutil.which("node") or "/Users/abhisheksuman/.nvm/versions/node/v22.22.0/bin/node"
        if not Path(node_bin).exists():
            self.skipTest("node runtime not found for frontend renderOptions verification")

        index_html = Path(__file__).resolve().parents[2] / "frontend" / "index.html"
        script = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[1], 'utf8');
function extractBetween(startMarker, endMarker) {
  const s = html.indexOf(startMarker);
  const e = html.indexOf(endMarker, s);
  if (s < 0 || e < 0) throw new Error('Marker missing: ' + startMarker);
  return html.slice(s, e);
}
function escapeHtml(v) {
  return String(v ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
const helpersCode = extractBetween('function safeNum(', '// Theme Management');
const renderCode = extractBetween('function renderOptions(data)', '// Render Watchlist Table');

const container = {
  children: [],
  innerHTML: '',
  appendChild(node) { this.children.push(node); }
};
const document = {
  getElementById(id) { return id === 'optionsContainer' ? container : null; },
  createElement() { return { className: '', innerHTML: '' }; }
};
const factory = new Function('document', 'escapeHtml', `${helpersCode}\n${renderCode}\nreturn { renderOptions };`);
const { renderOptions } = factory(document, escapeHtml);

renderOptions({
  top_options_setups: [
    {
      symbol: 'NIFTY',
      cmp: 24840,
      options: {
        is_fno: true,
        option_chain_status: 'UNAVAILABLE',
        recommended_strike: null,
        theoretical_strike_estimate: 24850,
        option_type: 'CE',
        pcr: null,
        pcr_sentiment: 'UNAVAILABLE',
        is_theoretical_only: true,
        strike_matrix: [
          {
            role: 'ATM',
            strike: 24850,
            type: 'CE',
            ltp: null,
            capital_required: null,
            theoretical_price: 141.25,
            theoretical_capital_estimate: 10593.75,
            delta: 0.51,
            theta_daily: -12.4,
            iv: 14.5,
            oi: null,
            is_tradable: false,
            is_theoretical_only: true,
            tradable_reason: 'UNAVAILABLE (LIVE_OR_BROKER_OPTION_CHAIN_REQUIRED)'
          }
        ]
      }
    },
    {
      symbol: 'RELIANCE',
      cmp: 1302,
      options: {
        is_fno: true,
        option_chain_status: 'LIVE',
        recommended_strike: 1300,
        option_type: 'CE',
        pcr: 1.15,
        pcr_sentiment: 'BULLISH',
        is_theoretical_only: false,
        strike_matrix: [
          {
            role: 'ATM',
            strike: 1300,
            type: 'CE',
            ltp: 42.5,
            capital_required: 10625,
            delta: 0.54,
            theta_daily: -4.2,
            iv: 18.2,
            oi: 540000,
            is_tradable: true,
            is_theoretical_only: false,
            tradable_reason: 'OBSERVED_MARKET_QUOTE'
          }
        ]
      }
    }
  ]
});

const unavailHtml = container.children[0].innerHTML;
const liveHtml = container.children[1].innerHTML;
if (!unavailHtml.includes('UNAVAILABLE')) throw new Error('Expected UNAVAILABLE in unavailable card');
if (/(^|[^0-9])0 CE/.test(unavailHtml)) throw new Error('Fabricated 0 CE must not appear');
if (!unavailHtml.includes('Theoretical Strike Est: 24850')) throw new Error('Missing theoretical strike disclaimer');
if (!unavailHtml.includes('Model Est: ₹141.25')) throw new Error('Missing model est LTP label');
if (unavailHtml.includes('bg-emerald-500/20')) {
  throw new Error('Unavailable theoretical strike must not use recommended emerald highlight');
}
if (!liveHtml.includes('1300 CE')) throw new Error('Expected live strike 1300 CE');
if (!liveHtml.includes('₹42.5')) throw new Error('Expected live LTP ₹42.5');
if (!liveHtml.includes('₹10,625')) throw new Error('Expected live capital ₹10,625');
if (!liveHtml.includes('bg-emerald-500/20')) throw new Error('Expected recommended highlight on observed strike');
console.log('FRONTEND_RENDER_OPTIONS_OK');
"""
        proc = subprocess.run(
            [node_bin, "-e", script, str(index_html)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr} stdout={proc.stdout}")
        self.assertIn("FRONTEND_RENDER_OPTIONS_OK", proc.stdout)


class TestOptionQuoteProvenanceAndLtpValidation(unittest.TestCase):
    @staticmethod
    def _sample_candles():
        candles = []
        for idx in range(60):
            base = 1200.0 + idx * 1.5
            candles.append({
                "timestamp": f"2026-12-15T09:{15 + idx:02d}:00+05:30" if idx < 45 else f"2026-12-15T10:{idx - 45:02d}:00+05:30",
                "open": base - 0.5,
                "high": base + 2.0,
                "low": base - 1.5,
                "close": base + 1.0,
                "volume": 50000 + idx * 500,
            })
        return candles

    def test_01_broker_provided_valid_quote_labeled_broker_quote(self):
        res = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            chain_data={24850.0: {"ce_ltp": 140.0, "ce_bid": 139.5, "ce_ask": 140.5, "ce_oi": 900000, "ce_vol": 150000}},
            symbol="NIFTY",
            chain_provenance="BROKER_QUOTE",
        )
        self.assertEqual(res["provenance"], "BROKER_QUOTE")
        self.assertEqual(res["option_chain_status"], "LIVE")
        self.assertEqual(res["price_source"], "BROKER_OPTION_QUOTE")
        self.assertEqual(res["recommended_strike"], 24850.0)
        atm_row = next(r for r in res["strike_matrix"] if r["strike"] == 24850.0)
        self.assertEqual(atm_row["provenance"], "BROKER_QUOTE")

    def test_02_explicit_official_exchange_input_labeled_exchange_observed(self):
        res = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            chain_data={24850.0: {"ce_ltp": 141.0, "ce_bid": 140.5, "ce_ask": 141.5, "ce_oi": 900000, "ce_vol": 150000}},
            symbol="NIFTY",
            chain_provenance="EXCHANGE_OBSERVED",
        )
        self.assertEqual(res["provenance"], "EXCHANGE_OBSERVED")
        self.assertEqual(res["option_chain_status"], "LIVE")
        self.assertEqual(res["price_source"], "OFFICIAL_EXCHANGE_QUOTE")
        atm_row = next(r for r in res["strike_matrix"] if r["strike"] == 24850.0)
        self.assertEqual(atm_row["provenance"], "EXCHANGE_OBSERVED")

    def test_03_simulated_quote_labeled_simulated(self):
        res = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            chain_data={24850.0: {"ce_ltp": 135.0, "ce_bid": 134.5, "ce_ask": 135.5, "ce_oi": 500000, "ce_vol": 100000}},
            symbol="NIFTY",
            chain_provenance="SIMULATED",
        )
        self.assertEqual(res["provenance"], DataStatus.SIMULATED)
        self.assertEqual(res["option_chain_status"], DataStatus.SIMULATED)
        self.assertEqual(res["price_source"], "SIMULATED_OPTION_CHAIN")
        atm_row = next(r for r in res["strike_matrix"] if r["strike"] == 24850.0)
        self.assertEqual(atm_row["provenance"], DataStatus.SIMULATED)
        self.assertEqual(atm_row["data_status"], DataStatus.SIMULATED)
        self.assertEqual(atm_row["quote_model_status"], "SIMULATED_QUOTE")

        profile = evaluate_single_stock_full_profile(
            {
                "symbol": "RELIANCE",
                "name": "Reliance",
                "lot_size": 250,
                "candles": self._sample_candles(),
                "data_status": DataStatus.SIMULATED,
                "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
                "option_chain": {1300.0: {"ce_ltp": 42.5, "ce_oi": 500000, "ce_vol": 50000}},
            }
        )
        self.assertEqual(profile["options"]["provenance"], DataStatus.SIMULATED)

    def test_04_oi_only_dictionary_returns_unavailable_quote_while_preserving_oi(self):
        res = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            chain_data={
                24850.0: {"ce_oi": 1500000, "ce_oi_chg_pct": 42.0, "ce_vol": 250000, "pe_oi": 1800000}
            },
            symbol="NIFTY",
            chain_provenance="BROKER_QUOTE",
        )
        self.assertEqual(res["option_chain_status"], "UNAVAILABLE")
        self.assertIsNone(res["recommended_strike"])
        self.assertTrue(res["is_theoretical_only"])
        self.assertFalse(res["has_observed_ltp"])
        self.assertEqual(res["provenance"], "UNAVAILABLE")
        self.assertEqual(res["theoretical_provenance"], "CALCULATED")
        self.assertEqual(res["oi_provenance"], "BROKER_QUOTE")
        self.assertEqual(res["pcr"], 1.2)

        atm_row = next(r for r in res["strike_matrix"] if r["strike"] == 24850.0)
        self.assertIsNone(atm_row["ltp"])
        self.assertIsNone(atm_row["capital_required"])
        self.assertFalse(atm_row["is_tradable"])
        self.assertEqual(atm_row["provenance"], "UNAVAILABLE")
        self.assertEqual(atm_row["oi"], 1500000)
        self.assertEqual(atm_row["oi_provenance"], "BROKER_QUOTE")

    def test_05_missing_zero_negative_nan_inf_and_boolean_ltp_rejected(self):
        invalid_ltps = [
            None,
            "",
            0,
            0.0,
            -12.5,
            float("nan"),
            float("inf"),
            float("-inf"),
            "nan",
            "inf",
            True,
            False,
        ]
        for bad_ltp in invalid_ltps:
            with self.subTest(bad_ltp=bad_ltp):
                res = evaluate_option_chain_for_underlying(
                    spot_price=24840.0,
                    lot_size=75,
                    chain_data={24850.0: {"ce_ltp": bad_ltp, "ce_oi": 100000, "ce_vol": 20000}},
                    symbol="NIFTY",
                )
                self.assertEqual(res["option_chain_status"], "UNAVAILABLE")
                self.assertIsNone(res["recommended_strike"])
                self.assertTrue(res["is_theoretical_only"])
                self.assertEqual(res["provenance"], "UNAVAILABLE")
                for row in res["strike_matrix"]:
                    self.assertIsNone(row["ltp"])
                    self.assertIsNone(row["capital_required"])
                    self.assertFalse(row["is_tradable"])
                    self.assertTrue(row["is_theoretical_only"])

                trad = verify_option_contract_tradability({"ltp": bad_ltp, "bid": 10.0, "ask": 10.5})
                self.assertFalse(trad["is_tradable"])
                self.assertEqual(trad["tradability_status"], "UNAVAILABLE")

    def test_06_partial_chain_only_validated_rows_observed_and_no_rec_strike_without_atm_quote(self):
        # Case A: ITM strike (24800) has valid quote, ATM strike (24850) has OI only (no LTP)
        res_no_atm = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            chain_data={
                24800.0: {"ce_ltp": 210.5, "ce_bid": 210.0, "ce_ask": 211.0, "ce_oi": 800000, "ce_vol": 120000},
                24850.0: {"ce_oi": 1500000, "ce_vol": 200000},
            },
            symbol="NIFTY",
            chain_provenance="BROKER_QUOTE",
        )
        self.assertEqual(res_no_atm["option_chain_status"], "PARTIAL")
        self.assertIsNone(res_no_atm["recommended_strike"])
        self.assertTrue(res_no_atm["is_theoretical_only"])
        self.assertTrue(res_no_atm["has_observed_ltp"])

        itm_row = next(r for r in res_no_atm["strike_matrix"] if r["strike"] == 24800.0)
        atm_row = next(r for r in res_no_atm["strike_matrix"] if r["strike"] == 24850.0)
        otm_row = next(r for r in res_no_atm["strike_matrix"] if r["strike"] == 24900.0)

        self.assertEqual(itm_row["ltp"], 210.5)
        self.assertFalse(itm_row["is_theoretical_only"])
        self.assertEqual(itm_row["provenance"], "BROKER_QUOTE")

        self.assertIsNone(atm_row["ltp"])
        self.assertFalse(atm_row["is_tradable"])
        self.assertTrue(atm_row["is_theoretical_only"])
        self.assertEqual(atm_row["provenance"], "UNAVAILABLE")

        self.assertIsNone(otm_row["ltp"])
        self.assertFalse(otm_row["is_tradable"])
        self.assertTrue(otm_row["is_theoretical_only"])
        self.assertEqual(otm_row["provenance"], "UNAVAILABLE")

        suit = determine_instrument_suitability(
            fundamental_res={"status": "UNAVAILABLE", "score": None},
            technical_res={"score": 80, "cmp": 24840.0, "ema": {"ema20": 24700.0, "ema50": 24500.0}, "rsi": 58.0, "rvol": 1.6},
            options_res=res_no_atm,
        )
        self.assertEqual(suit["options"]["status"], "UNAVAILABLE")

        scan = scan_and_shortlist_universe(stocks=[
            {
                "symbol": "RELIANCE",
                "name": "Reliance Industries",
                "sector": "Energy",
                "is_fno": True,
                "lot_size": 250,
                "candles": self._sample_candles(),
                "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
                "option_chain": {1260.0: {"ce_ltp": 65.0, "ce_oi": 500000, "ce_vol": 60000}, 1280.0: {"ce_oi": 900000}},
            }
        ])
        self.assertEqual(scan["top_options_setups"], [])

        # Case B: ATM strike (24850) has valid quote while ITM/OTM lack quotes
        res_atm_only = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            chain_data={
                24850.0: {"ce_ltp": 142.5, "ce_bid": 142.0, "ce_ask": 143.0, "ce_oi": 1500000, "ce_vol": 250000},
            },
            symbol="NIFTY",
            chain_provenance="BROKER_QUOTE",
        )
        self.assertEqual(res_atm_only["recommended_strike"], 24850.0)
        self.assertFalse(res_atm_only["is_theoretical_only"])
        itm_b = next(r for r in res_atm_only["strike_matrix"] if r["strike"] == 24800.0)
        atm_b = next(r for r in res_atm_only["strike_matrix"] if r["strike"] == 24850.0)
        self.assertIsNone(itm_b["ltp"])
        self.assertFalse(itm_b["is_tradable"])
        self.assertEqual(atm_b["ltp"], 142.5)
        self.assertTrue(atm_b["is_tradable"])

    def test_07_verified_angel_one_record_resolves_to_broker_quote_and_live(self):
        angel_provider = AngelOneSmartAPIProvider()
        self.assertIsNone(angel_provider.get_option_chain("RELIANCE"))

        profile = evaluate_single_stock_full_profile(
            {
                "symbol": "RELIANCE",
                "name": "Reliance Industries",
                "provider_name": "ANGEL_ONE",
                "lot_size": 250,
                "candles": self._sample_candles(),
                "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
                "option_chain": {
                    1280.0: {"ce_ltp": 45.0, "ce_bid": 44.5, "ce_ask": 45.5, "ce_oi": 800000, "ce_vol": 120000}
                },
            },
            source_provider=angel_provider,
        )
        self.assertEqual(profile["options"]["provenance"], "BROKER_QUOTE")
        self.assertEqual(profile["options"]["option_chain_status"], "LIVE")
        self.assertEqual(profile["options"]["recommended_strike"], 1280.0)
        self.assertIsNotNone(profile["option_recommendation"])
        self.assertEqual(profile["option_recommendation"]["provenance"], "BROKER_QUOTE")
        self.assertTrue(profile["option_recommendation"]["is_tradable"])

    def test_08_yahoo_historical_provider_not_labelled_broker_quote_or_live(self):
        res = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            chain_data={
                24850.0: {"ce_ltp": 140.0, "ce_bid": 139.5, "ce_ask": 140.5, "ce_oi": 500000, "ce_vol": 50000}
            },
            symbol="NIFTY",
            chain_provenance="YAHOO_FINANCE",
        )
        self.assertEqual(res["provenance"], "HISTORICAL")
        self.assertEqual(res["option_chain_status"], "HISTORICAL")
        self.assertIsNone(res["recommended_strike"])
        atm_row = next(r for r in res["strike_matrix"] if r["strike"] == 24850.0)
        self.assertEqual(atm_row["data_status"], "HISTORICAL")
        self.assertFalse(atm_row["is_tradable"])

        hist_stock = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "provider": "YAHOO_FINANCE",
            "data_status": DataStatus.HISTORICAL,
            "is_fno": True,
            "lot_size": 250,
            "candles": self._sample_candles(),
            "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
            "option_chain": {
                1280.0: {"ce_ltp": 45.0, "ce_bid": 44.5, "ce_ask": 45.5, "ce_oi": 800000, "ce_vol": 120000}
            },
        }
        profile = evaluate_single_stock_full_profile(hist_stock)
        self.assertEqual(profile["options"]["provenance"], "HISTORICAL")
        self.assertNotEqual(profile["options"]["option_chain_status"], "LIVE")
        self.assertEqual(profile["suitability"]["options"]["status"], "UNAVAILABLE")
        scan = scan_and_shortlist_universe([hist_stock])
        self.assertEqual(scan["top_options_setups"], [])

    def test_09_unknown_or_unverified_provider_never_becomes_broker_or_exchange(self):
        for bad_prov in (None, "", "UNKNOWN_FEED", "LIVE"):
            with self.subTest(chain_provenance=bad_prov):
                res = evaluate_option_chain_for_underlying(
                    spot_price=24840.0,
                    lot_size=75,
                    chain_data={
                        24850.0: {"ce_ltp": 140.0, "ce_bid": 139.5, "ce_ask": 140.5, "ce_oi": 800000, "ce_vol": 120000}
                    },
                    symbol="NIFTY",
                    chain_provenance=bad_prov,
                )
                self.assertEqual(res["provenance"], "UNAVAILABLE")
                self.assertEqual(res["option_chain_status"], "UNAVAILABLE")
                self.assertIsNone(res["recommended_strike"])
                self.assertFalse(res["has_observed_ltp"])
                atm_row = next(r for r in res["strike_matrix"] if r["strike"] == 24850.0)
                self.assertEqual(atm_row["provenance"], "UNAVAILABLE")
                self.assertIsNone(atm_row["ltp"])
                self.assertFalse(atm_row["is_tradable"])

        unverified_stock = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "data_status": DataStatus.LIVE,  # status alone must NOT imply broker provenance
            "is_fno": True,
            "lot_size": 250,
            "candles": self._sample_candles(),
            "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
            "option_chain": {
                1280.0: {"ce_ltp": 45.0, "ce_bid": 44.5, "ce_ask": 45.5, "ce_oi": 800000, "ce_vol": 120000}
            },
        }
        profile = evaluate_single_stock_full_profile(unverified_stock)
        self.assertEqual(profile["options"]["provenance"], "UNAVAILABLE")
        self.assertIsNone(profile["options"]["recommended_strike"])
        self.assertEqual(profile["suitability"]["options"]["status"], "UNAVAILABLE")
        scan = scan_and_shortlist_universe([unverified_stock])
        self.assertEqual(scan["top_options_setups"], [])

    def test_10_untrusted_row_claims_cannot_override_unknown_or_conflicting_provider(self):
        # Untrusted row-level EXCHANGE_OBSERVED / BROKER_QUOTE claims under unknown provider -> UNAVAILABLE
        for claimed in ("EXCHANGE_OBSERVED", "OFFICIAL_EXCHANGE", "BROKER_QUOTE"):
            with self.subTest(claimed=claimed):
                res = evaluate_option_chain_for_underlying(
                    spot_price=24840.0,
                    lot_size=75,
                    chain_data={
                        24850.0: {"ce_ltp": 140.0, "ce_bid": 139.5, "ce_ask": 140.5, "ce_oi": 800000, "ce_vol": 90000, "provenance": claimed},
                    },
                    symbol="NIFTY",
                    chain_provenance=None,
                )
                atm_row = next(r for r in res["strike_matrix"] if r["strike"] == 24850.0)
                self.assertEqual(atm_row["provenance"], "UNAVAILABLE")
                self.assertIsNone(atm_row["ltp"])
                self.assertFalse(atm_row["is_tradable"])
                self.assertIsNone(res["recommended_strike"])
                self.assertEqual(res["option_chain_status"], "UNAVAILABLE")

        # Conflicting row claim under trusted BROKER_QUOTE chain resolves safely to UNAVAILABLE
        angel = AngelOneSmartAPIProvider()
        chain_conflict = {
            24800.0: {"ce_ltp": 210.0, "ce_bid": 209.5, "ce_ask": 210.5, "ce_oi": 500000, "ce_vol": 60000},
            24850.0: {"ce_ltp": 140.0, "ce_bid": 139.5, "ce_ask": 140.5, "ce_oi": 800000, "ce_vol": 90000, "provenance": "EXCHANGE_OBSERVED"},
        }
        res_conflict = evaluate_option_chain_for_underlying(
            spot_price=24840.0,
            lot_size=75,
            chain_data=chain_conflict,
            symbol="NIFTY",
            trusted_source=issue_provenance_seal(angel, "BROKER_QUOTE", symbol="NIFTY", record=chain_conflict),
        )
        itm_row = next(r for r in res_conflict["strike_matrix"] if r["strike"] == 24800.0)
        atm_row = next(r for r in res_conflict["strike_matrix"] if r["strike"] == 24850.0)
        self.assertEqual(itm_row["provenance"], "BROKER_QUOTE")
        self.assertEqual(atm_row["provenance"], "UNAVAILABLE")
        self.assertIsNone(atm_row["ltp"])
        self.assertIsNone(res_conflict["recommended_strike"])
        self.assertEqual(res_conflict["option_chain_status"], "PARTIAL")


class TestOptionRecommendationBypassAndTrustBoundary(unittest.TestCase):
    @staticmethod
    def _sample_candles():
        candles = []
        for idx in range(58):
            c = 1230.0 + idx * 0.9
            candles.append({
                "timestamp": f"2026-10-{(idx % 28) + 1:02d}T15:15:00+05:30",
                "open": round(c - 2.0, 2),
                "high": round(c + 8.0, 2),
                "low": round(c - 8.0, 2),
                "close": round(c, 2),
                "volume": 100000,
            })
        candles.append({
            "timestamp": "2026-12-14T15:15:00+05:30",
            "open": 1278.0,
            "high": 1345.0,
            "low": 1268.0,
            "close": 1282.0,
            "volume": 180000,
        })
        candles.append({
            "timestamp": "2026-12-15T15:15:00+05:30",
            "open": 1279.0,
            "high": 1286.0,
            "low": 1275.0,
            "close": 1280.0,
            "volume": 220000,
        })
        return candles

    def test_01_legacy_option_recommendation_without_valid_provenance_rejected(self):
        legacy_stock = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "is_fno": True,
            "lot_size": 250,
            "candles": self._sample_candles(),
            "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
            "option_chain": None,
            "option_recommendation": {
                "strike": 1280.0,
                "type": "CE",
                "premium": 45.0,
                "ltp": 45.0,
                "lot_size": 250,
                "capital_required": 11250.0,
                "option_chain_status": "LIVE",
                "is_theoretical_only": False,
                "is_tradable": True,
                "provenance": "BROKER_QUOTE",  # plain untrusted dict cannot self-certify
            },
        }
        profile = evaluate_single_stock_full_profile(legacy_stock)
        self.assertIsNone(profile["option_recommendation"])
        scan = scan_and_shortlist_universe([legacy_stock])
        self.assertEqual(scan["top_options_setups"], [])

    def test_02_legacy_recommendation_with_missing_ltp_rejected(self):
        angel = AngelOneSmartAPIProvider()
        stock = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "is_fno": True,
            "lot_size": 0,
            "candles": self._sample_candles(),
            "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
            "option_recommendation": {
                "strike": 1280.0,
                "type": "CE",
                "premium": None,
                "ltp": None,
                "option_chain_status": "LIVE",
                "is_theoretical_only": False,
                "is_tradable": True,
                "provenance": "BROKER_QUOTE",
            },
        }
        profile = evaluate_single_stock_full_profile(stock, source_provider=angel)
        self.assertIsNone(profile["option_recommendation"])
        scan = scan_and_shortlist_universe([stock], source_provider=angel)
        self.assertEqual(scan["top_options_setups"], [])

    def test_03_legacy_recommendation_marked_theoretical_rejected(self):
        angel = AngelOneSmartAPIProvider()
        stock = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "is_fno": True,
            "lot_size": 0,
            "candles": self._sample_candles(),
            "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
            "option_recommendation": {
                "strike": 1280.0,
                "type": "CE",
                "premium": 45.0,
                "ltp": 45.0,
                "option_chain_status": "LIVE",
                "is_theoretical_only": True,
                "is_tradable": True,
                "provenance": "BROKER_QUOTE",
            },
        }
        profile = evaluate_single_stock_full_profile(stock, source_provider=angel)
        self.assertIsNone(profile["option_recommendation"])
        scan = scan_and_shortlist_universe([stock], source_provider=angel)
        self.assertEqual(scan["top_options_setups"], [])

    def test_04_legacy_recommendation_with_is_tradable_false_rejected(self):
        angel = AngelOneSmartAPIProvider()
        stock = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "is_fno": True,
            "lot_size": 0,
            "candles": self._sample_candles(),
            "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
            "option_recommendation": {
                "strike": 1280.0,
                "type": "CE",
                "premium": 45.0,
                "ltp": 45.0,
                "option_chain_status": "LIVE",
                "is_theoretical_only": False,
                "is_tradable": False,
                "provenance": "BROKER_QUOTE",
            },
        }
        profile = evaluate_single_stock_full_profile(stock, source_provider=angel)
        self.assertIsNone(profile["option_recommendation"])
        scan = scan_and_shortlist_universe([stock], source_provider=angel)
        self.assertEqual(scan["top_options_setups"], [])

    def test_05_valid_canonical_broker_recommendation_remains_eligible(self):
        angel = AngelOneSmartAPIProvider()
        stock = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "is_fno": True,
            "lot_size": 250,
            "candles": self._sample_candles(),
            "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
            "option_chain": {
                1280.0: {
                    "ce_ltp": 45.0,
                    "ce_bid": 44.5,
                    "ce_ask": 45.5,
                    "ce_oi": 800000,
                    "ce_vol": 120000,
                }
            },
        }
        scan = scan_and_shortlist_universe([stock], source_provider=angel)
        self.assertEqual(len(scan["top_options_setups"]), 1)
        setup = scan["top_options_setups"][0]
        self.assertEqual(setup["option_recommendation"]["strike"], 1280.0)
        self.assertEqual(setup["option_recommendation"]["ltp"], 45.0)
        self.assertEqual(setup["option_recommendation"]["provenance"], "BROKER_QUOTE")
        self.assertTrue(setup["option_recommendation"]["is_tradable"])

    def test_06_plain_dict_cannot_self_certify_angel_one_or_exchange(self):
        for bad_record in (
            {
                "symbol": "RELIANCE",
                "provider_name": "ANGEL_ONE",
                "option_chain_provenance": "BROKER_QUOTE",
                "is_fno": True,
                "lot_size": 250,
                "candles": self._sample_candles(),
                "option_chain": {1280.0: {"ce_ltp": 45.0, "ce_bid": 44.5, "ce_ask": 45.5, "ce_oi": 800000, "ce_vol": 120000}},
            },
            {
                "symbol": "RELIANCE",
                "provider_name": "NSE_EXCHANGE",
                "option_chain_provenance": "EXCHANGE_OBSERVED",
                "is_fno": True,
                "lot_size": 250,
                "candles": self._sample_candles(),
                "option_chain": {1280.0: {"ce_ltp": 45.0, "ce_bid": 44.5, "ce_ask": 45.5, "ce_oi": 800000, "ce_vol": 120000}},
            },
        ):
            with self.subTest(bad_record=bad_record["option_chain_provenance"]):
                profile = evaluate_single_stock_full_profile(bad_record)
                self.assertEqual(profile["options"]["provenance"], "UNAVAILABLE")
                self.assertIsNone(profile["options"]["recommended_strike"])
                self.assertIsNone(profile["option_recommendation"])
                self.assertEqual(profile["suitability"]["options"]["status"], "UNAVAILABLE")

    def test_07_simulated_options_isolated_from_live_actionable_shortlist(self):
        sample_provider = SampleUniverseProvider()
        sim_stock = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "is_fno": True,
            "lot_size": 250,
            "data_status": DataStatus.SIMULATED,
            "candles": self._sample_candles(),
            "fundamentals": {"status": "UNAVAILABLE", "is_available": False},
            "option_chain": {
                1280.0: {"ce_ltp": 45.0, "ce_bid": 44.5, "ce_ask": 45.5, "ce_oi": 800000, "ce_vol": 120000}
            },
        }
        profile = evaluate_single_stock_full_profile(sim_stock, source_provider=sample_provider)
        self.assertTrue(profile["is_simulated"])
        self.assertEqual(profile["options"]["provenance"], "SIMULATED")
        self.assertEqual(profile["options"]["option_chain_status"], "SIMULATED")
        self.assertIsNone(profile["options"]["recommended_strike"])
        self.assertIsNone(profile["option_recommendation"])
        self.assertEqual(profile["suitability"]["options"]["status"], "SIMULATED_PREVIEW_ONLY")

        scan = scan_and_shortlist_universe([sim_stock], source_provider=sample_provider)
        self.assertEqual(scan["top_options_setups"], [])
        self.assertEqual(len(scan["simulated_options_previews"]), 1)
        self.assertTrue(scan["simulated_options_previews"][0]["is_simulated"])


class TestMinimalProvenanceSealHardening(unittest.TestCase):
    def test_01_approved_adapters_issue_only_permitted_provenance(self):
        angel = AngelOneSmartAPIProvider()
        sample = SampleUniverseProvider()
        yahoo = YahooFinanceProvider()
        yahoo_sim = YahooFinanceProvider(allow_sample_fallback=True)

        rec_a = {"symbol": "RELIANCE"}
        seal_a = issue_provenance_seal(angel, "BROKER_QUOTE", symbol="RELIANCE", record=rec_a)
        self.assertEqual(verify_provenance_seal(seal_a, expected_provider=angel, expected_symbol="RELIANCE", expected_record=rec_a), "BROKER_QUOTE")

        rec_s = {"symbol": "RELIANCE"}
        seal_s = issue_provenance_seal(sample, "SIMULATED", symbol="RELIANCE", record=rec_s)
        self.assertEqual(verify_provenance_seal(seal_s, expected_provider=sample, expected_symbol="RELIANCE", expected_record=rec_s), "SIMULATED")

        rec_y = {"symbol": "RELIANCE"}
        seal_y = issue_provenance_seal(yahoo, "HISTORICAL", symbol="RELIANCE", record=rec_y)
        self.assertEqual(verify_provenance_seal(seal_y, expected_provider=yahoo, expected_symbol="RELIANCE", expected_record=rec_y), "HISTORICAL")

        rec_ys = {"symbol": "RELIANCE"}
        seal_ys = issue_provenance_seal(yahoo_sim, "SIMULATED", symbol="RELIANCE", record=rec_ys)
        self.assertEqual(verify_provenance_seal(seal_ys, expected_provider=yahoo_sim, expected_symbol="RELIANCE", expected_record=rec_ys), "SIMULATED")

    def test_02_arbitrary_string_or_unknown_provider_cannot_issue_seal(self):
        class _RogueProvider(MarketDataProvider):
            def get_quote(self, symbol: str):
                return {}

            def get_candles(self, symbol: str, interval: str = "1d", limit: int = 100):
                return []

            def get_fundamentals(self, symbol: str):
                return {}

            def get_option_chain(self, symbol: str, expiry=None):
                return None

        rec = {"symbol": "RELIANCE"}
        for bad_provider in ("AngelOneSmartAPIProvider", "NSE_EXCHANGE", object(), _RogueProvider()):
            with self.subTest(bad_provider=bad_provider):
                with self.assertRaises(PermissionError):
                    issue_provenance_seal(bad_provider, "BROKER_QUOTE", symbol="RELIANCE", record=rec)

        with self.assertRaises(PermissionError):
            TrustedProvenanceSeal(object(), "AngelOneSmartAPIProvider", "app.data.angel_one", "BROKER_QUOTE", "RELIANCE", id(rec))

    def test_03_04_05_disallowed_provider_provenance_combinations_rejected(self):
        angel = AngelOneSmartAPIProvider()
        yahoo = YahooFinanceProvider()
        yahoo_sim = YahooFinanceProvider(allow_sample_fallback=True)
        sample = SampleUniverseProvider()
        rec = {"symbol": "RELIANCE"}

        for bad_pair in (
            (angel, "SIMULATED"),
            (angel, "EXCHANGE_OBSERVED"),
            (angel, "HISTORICAL"),
            (yahoo, "BROKER_QUOTE"),
            (yahoo, "EXCHANGE_OBSERVED"),
            (yahoo, "SIMULATED"),  # disallowed when allow_sample_fallback=False
            (yahoo_sim, "BROKER_QUOTE"),
            (sample, "BROKER_QUOTE"),
            (sample, "EXCHANGE_OBSERVED"),
            (sample, "HISTORICAL"),
        ):
            with self.subTest(provider=type(bad_pair[0]).__name__, provenance=bad_pair[1]):
                with self.assertRaises(PermissionError):
                    issue_provenance_seal(bad_pair[0], bad_pair[1], symbol="RELIANCE", record=rec)

    def test_06_07_08_copied_or_mismatched_seals_fail_closed(self):
        angel = AngelOneSmartAPIProvider()
        candles = generate_candle_series(target_cmp=1280.0, setup="pullback_bounce", count=60)
        chain = {1280.0: {"ce_ltp": 45.0, "ce_bid": 44.5, "ce_ask": 45.5, "ce_oi": 800000, "ce_vol": 120000}}

        orig = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries",
            "lot_size": 250,
            "candles": candles,
            "option_chain": chain,
        }
        seal = issue_provenance_seal(angel, "BROKER_QUOTE", symbol="RELIANCE", record=orig)
        orig["_provenance_seal"] = seal

        # Baseline direct verification passes for orig
        self.assertEqual(
            verify_provenance_seal(seal, expected_provider=angel, expected_provenance="BROKER_QUOTE", expected_symbol="RELIANCE", expected_record=orig),
            "BROKER_QUOTE",
        )

        # 6. Copied to different symbol fails
        diff_sym = {"symbol": "TCS", "lot_size": 150, "candles": candles, "option_chain": chain, "_provenance_seal": seal}
        self.assertIsNone(verify_provenance_seal(seal, expected_symbol="TCS", expected_record=diff_sym))
        p_diff_sym = evaluate_single_stock_full_profile(diff_sym)
        self.assertEqual(p_diff_sym["options"]["provenance"], "UNAVAILABLE")
        self.assertIsNone(p_diff_sym["options"]["recommended_strike"])

        # 7. Copied to a different dict for the SAME symbol fails record-identity binding
        same_sym_copy = {"symbol": "RELIANCE", "lot_size": 250, "candles": candles, "option_chain": chain, "_provenance_seal": seal}
        self.assertIsNone(verify_provenance_seal(seal, expected_symbol="RELIANCE", expected_record=same_sym_copy))
        p_copy = evaluate_single_stock_full_profile(same_sym_copy)
        self.assertEqual(p_copy["options"]["provenance"], "UNAVAILABLE")
        self.assertIsNone(p_copy["options"]["recommended_strike"])

        # 8. Mismatched expected provider or provenance fails
        yahoo = YahooFinanceProvider()
        self.assertIsNone(verify_provenance_seal(seal, expected_provider=yahoo, expected_symbol="RELIANCE", expected_record=orig))
        self.assertIsNone(verify_provenance_seal(seal, expected_provenance="EXCHANGE_OBSERVED", expected_symbol="RELIANCE", expected_record=orig))
        p_mismatch = evaluate_single_stock_full_profile(orig, source_provider=yahoo)
        self.assertEqual(p_mismatch["options"]["provenance"], "UNAVAILABLE")
        self.assertIsNone(p_mismatch["options"]["recommended_strike"])

    def test_09_historical_provenance_remains_valid_without_artificial_ttl(self):
        class _OldHistoricalTicker:
            def history(self, period="3mo", interval="1d"):
                return _FakeDataFrame([
                    ("2020-01-15T15:15:00+05:30", {"Open": 1270.0, "High": 1285.0, "Low": 1265.0, "Close": 1280.0, "Volume": 100000})
                ])

        yahoo = YahooFinanceProvider(yfinance_module=SimpleNamespace(Ticker=lambda _: _OldHistoricalTicker()))
        quote = yahoo.get_quote("RELIANCE")
        self.assertEqual(quote["data_status"], DataStatus.HISTORICAL)
        self.assertEqual(
            verify_provenance_seal(quote.get("_provenance_seal"), expected_provider=yahoo, expected_symbol="RELIANCE", expected_record=quote),
            "HISTORICAL",
        )

    def test_10_internal_seals_never_appear_in_api_responses(self):
        sample = SampleUniverseProvider()
        stocks = sample.get_all_stocks()
        self.assertIn("_provenance_seal", stocks[0])

        scan = scan_and_shortlist_universe(stocks, source_provider=sample)
        serialized_scan = json.dumps(scan)
        self.assertNotIn("_provenance_seal", serialized_scan)
        self.assertNotIn("TrustedProvenanceSeal", serialized_scan)

        rt = TradeLensAppRuntime(allow_sample_fallback=True)
        payload = rt.get_scan_payload()
        serialized_rt = json.dumps(payload)
        self.assertNotIn("_provenance_seal", serialized_rt)
        self.assertNotIn("TrustedProvenanceSeal", serialized_rt)


if __name__ == "__main__":
    unittest.main()
