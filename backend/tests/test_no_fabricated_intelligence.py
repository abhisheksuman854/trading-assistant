"""Phase 0 / P0 Regression Tests: Remove Fabricated Market Intelligence.

Verifies:
1. Frontend shortlist removes fabricated probability/sample_size/option-premium fallbacks.
2. Live AngelOneSmartAPIProvider never substitutes SampleUniverseProvider or hardcoded fundamentals/option chains.
3. Missing probability, sample size, option recommendation, and option premium render as UNAVAILABLE.
4. Calculated unvalidated rule confluence / insufficient-evidence probability is distinguished from unavailable probability.
5. Shortlist scoring and suitability handle missing inputs safely without treating missing as zero.
6. Explicit SampleUniverseProvider remains functional for synthetic/simulation/test mode.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

_REPO_ROOT = Path(__file__).resolve().parents[2]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.fundamentals import evaluate_fundamentals
from app.core.shortlist_engine import evaluate_single_stock_full_profile, scan_and_shortlist_universe
from app.data.angel_one import AngelOneSmartAPIProvider
from app.data.base import DataStatus
from app.data.sample_universe import SampleUniverseProvider, generate_candle_series
from app.main import TradeLensAppRuntime


def _make_candles(count: int = 30, base_close: float = 1300.0) -> List[Dict[str, Any]]:
    candles: List[Dict[str, Any]] = []
    for i in range(count):
        c = base_close + i * 2.0
        candles.append({
            "timestamp": f"2026-12-{1 + (i % 20):02d}T15:30:00+05:30",
            "open": c - 1.5,
            "high": c + 3.0,
            "low": c - 2.5,
            "close": c,
            "volume": 100000 + i * 1000,
        })
    return candles


class TestNoFabricatedIntelligence(unittest.TestCase):

    def test_01_live_angel_one_fundamentals_unavailable(self) -> None:
        provider = AngelOneSmartAPIProvider()
        res = provider.get_fundamentals("RELIANCE")
        self.assertEqual(res["status"], DataStatus.UNAVAILABLE)
        self.assertEqual(res["data_status"], DataStatus.UNAVAILABLE)
        self.assertIs(res["is_available"], False)
        self.assertNotIn("pe", res)
        self.assertNotIn("roe", res)

    def test_02_live_angel_one_option_chain_unavailable(self) -> None:
        provider = AngelOneSmartAPIProvider()
        res = provider.get_option_chain("RELIANCE")
        self.assertIsNone(res)

    def test_03_live_angel_one_get_all_stocks_no_sample_fallback_or_defaults(self) -> None:
        provider = AngelOneSmartAPIProvider()
        provider.is_authenticated = True
        provider.cached_quotes = {
            "RELIANCE": {
                "ltp": 1360.0,
                "open": 1345.0,
                "high": 1365.0,
                "low": 1340.0,
                "tradeVolume": 250000,
                "percentChange": 1.25,
            }
        }
        provider.fetch_live_quotes = lambda _allow_reconnect=True: None  # type: ignore[assignment]
        candles = _make_candles(30, 1300.0)
        provider.fetch_historical_candles = (  # type: ignore[assignment]
            lambda token, exchange="NSE", interval="ONE_DAY", _allow_reconnect=True: candles if str(token) == "2885" else []
        )

        stocks = provider.get_all_stocks(_allow_reconnect=False)
        self.assertEqual(len(stocks), 1)
        rec = stocks[0]
        self.assertEqual(rec["symbol"], "RELIANCE")
        self.assertEqual(rec["fundamentals_status"], DataStatus.UNAVAILABLE)
        self.assertEqual(rec["fundamentals"]["status"], DataStatus.UNAVAILABLE)
        self.assertIs(rec["fundamentals"]["is_available"], False)
        self.assertNotIn("pe", rec["fundamentals"])
        self.assertIsNone(rec["option_chain"])
        self.assertEqual(rec["option_chain_status"], DataStatus.UNAVAILABLE)
        self.assertIsNone(rec["option_recommendation"])
        self.assertIsNone(rec["days_to_earnings"])
        self.assertIsNone(rec["days_to_expiry"])

    def test_04_evaluate_fundamentals_unavailable_never_invents_score(self) -> None:
        for empty_input in (
            {},
            {"cmp": 1350.0},
            {"status": "UNAVAILABLE", "is_available": False, "cmp": 1350.0},
        ):
            res = evaluate_fundamentals(empty_input)
            self.assertEqual(res["status"], "UNAVAILABLE")
            self.assertIs(res["is_available"], False)
            self.assertIsNone(res["score"])
            self.assertIsNone(res["valuation"]["margin_of_safety_pct"])

    def test_05_shortlist_and_suitability_handle_missing_inputs_safely(self) -> None:
        live_like_stock = {
            "symbol": "RELIANCE",
            "name": "Reliance Industries Ltd",
            "category": "F&O / Energy",
            "lot_size": 250,
            "cmp": 1300.0,
            "live_change_pct": 1.25,
            "candles": generate_candle_series(target_cmp=1300.0, setup="pullback_bounce", count=60),
            "fundamentals": {
                "status": DataStatus.UNAVAILABLE,
                "is_available": False,
                "source": "ANGEL_ONE_UNAVAILABLE",
            },
            "option_chain": None,
            "option_recommendation": None,
            "days_to_earnings": None,
            "days_to_expiry": None,
        }
        profile = evaluate_single_stock_full_profile(live_like_stock, market_sentiment="BULLISH")
        self.assertEqual(profile["fundamentals"]["status"], "UNAVAILABLE")
        self.assertIsNone(profile["fundamentals"]["score"])
        self.assertEqual(profile["suitability"]["investment"]["status"], "UNAVAILABLE")
        self.assertEqual(profile["suitability"]["options"]["status"], "UNAVAILABLE")
        self.assertIsNone(profile["option_recommendation"])
        self.assertIsNone(profile["pcr"])
        self.assertIsNone(profile["probability"]["sample_size"])
        self.assertIsNone(profile["probability"]["target_first_rate_pct"])
        self.assertEqual(profile["probability"]["backtest_status"], "UNVALIDATED_RULE_ESTIMATE")
        # Compare against explicitly distressed fundamentals (score ~0) to prove missing != zero
        distressed_stock = dict(live_like_stock)
        distressed_stock["fundamentals"] = {
            "is_banking": False,
            "eps": -10.0,
            "bvps": 50.0,
            "pe": -100.0,
            "industry_pe": 20.0,
            "debt_to_equity": 3.0,
            "interest_coverage": 0.5,
            "current_ratio": 0.5,
            "roe": 2.0,
            "roce": 3.0,
            "revenue_growth_3yr": 1.0,
            "profit_growth_3yr": 1.0,
            "fcf_cr": -50.0,
            "cfo_cr": -10.0,
            "net_profit_cr": -10.0,
            "promoter_holding": 20.0,
            "promoter_pledge": 40.0,
        }
        profile_distressed = evaluate_single_stock_full_profile(distressed_stock, market_sentiment="BULLISH")
        self.assertGreater(profile["composite_score"], profile_distressed["composite_score"])

        scan = scan_and_shortlist_universe([live_like_stock], top_n=5, market_sentiment="BULLISH")
        self.assertEqual(scan["top_options_setups"], [])
        if scan["top_movers"]:
            self.assertIsNone(scan["top_movers"][0]["pcr"])

    def test_06_synthetic_fixtures_remain_usable_in_explicit_synthetic_mode(self) -> None:
        sample = SampleUniverseProvider()
        self.assertIn("pe", sample.get_fundamentals("RELIANCE"))
        sample_stocks = sample.get_all_stocks()
        self.assertGreater(len(sample_stocks), 0)
        self.assertEqual(sample_stocks[0]["candles"][0]["candle_status"], DataStatus.SIMULATED)

        rt = TradeLensAppRuntime(allow_sample_fallback=True)
        payload = rt.get_scan_payload()
        self.assertEqual(payload["data_status"], "SIMULATED")
        self.assertGreater(payload["total_scanned"], 0)
        self.assertGreater(len(payload["top_swing_setups"]) + len(payload["avoid_or_vetoed"]), 0)
        self.assertEqual(rt.order_execution_enabled, False)

    def test_07_frontend_shortlist_removes_fabricated_defaults_and_renders_unavailable(self) -> None:
        html_path = _REPO_ROOT / "frontend" / "index.html"
        content = html_path.read_text(encoding="utf-8")

        # Verify fabricated fallback patterns are absent from renderShortlist
        start = content.index("function renderShortlist(data)")
        end = content.index("// Render Options Matrix", start)
        shortlist_fn = content[start:end]
        self.assertNotIn("62.3", shortlist_fn)
        self.assertNotIn("sample_size: 300", shortlist_fn)
        self.assertNotIn("defaultPrem", shortlist_fn)
        self.assertNotIn("defaultStrike", shortlist_fn)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not available for JS execution check")

        # Extract helpers + renderShortlist and run deterministic JS cases
        js_harness = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[1], 'utf8');
function extractBetween(startMarker, endMarker) {
  const i = html.indexOf(startMarker);
  const j = html.indexOf(endMarker, i);
  if (i === -1 || j === -1) throw new Error('Marker not found: ' + startMarker);
  return html.slice(i, j);
}
const helpers = extractBetween('function safeNum(', '// Theme Management');
const shortlistBlock = extractBetween('function renderShortlist(data)', '// Render Options Matrix');

function makeEl() {
  return { innerHTML: '', textContent: '', children: [], appendChild(c) { this.children.push(c); }, scrollIntoView() {} };
}
const elements = {};
for (const id of ['shortlistCards','moversList','filterCount-ALL','filterCount-INTRADAY','filterCount-SWING','filterCount-OPTIONS','shortlistBadgeCount','shortlistCount']) {
  elements[id] = makeEl();
}
const document = {
  getElementById: (id) => elements[id] || null,
  createElement: () => ({ className: '', innerHTML: '' }),
};
let currentShortlistFilter = 'ALL';
let currentSymbolFilter = null;
function escapeHtml(s) { return String(s ?? ''); }

eval(helpers + '\n' + shortlistBlock);

renderShortlist({
  top_movers: [{ symbol: 'RELIANCE', change_pct: 1.1, rvol: null }],
  top_swing_setups: [
    {
      symbol: 'MISSING_ALL',
      cmp: 1245,
      live_change_pct: 1.0,
      composite_score: 70,
      pcr: null,
      rvol: null,
      rsi: null,
      strategy_name: null,
      probability: null,
      option_recommendation: null,
      trade_setup: { entry_range: [1240, 1250], stop_loss: 1220, target_1: 1285 },
    },
    {
      symbol: 'RULE_ONLY',
      cmp: 1300,
      live_change_pct: 1.0,
      composite_score: 75,
      probability: { confluence_score: 80, target_first_rate_pct: null, sample_size: null, net_expectancy_pct: null, backtest_status: 'UNVALIDATED_RULE_ESTIMATE' },
      option_recommendation: { strike: 1300, type: 'CE', premium: null, delta: null, lot_size: 250, capital_required: null, pcr: null },
      trade_setup: { entry_range: [1295, 1305], stop_loss: 1275, target_1: 1340 },
    },
    {
      symbol: 'CALC_NO_SAMPLE',
      cmp: 1300,
      live_change_pct: 1.0,
      composite_score: 72,
      probability: { target_first_rate_pct: 61.5, sample_size: null, net_expectancy_pct: null },
      option_recommendation: null,
      trade_setup: { entry_range: [1295, 1305], stop_loss: 1275, target_1: 1340 },
    },
    {
      symbol: 'VALID_EMPIRICAL',
      cmp: 1300,
      live_change_pct: 1.0,
      composite_score: 88,
      pcr: 0.85,
      rvol: 2.4,
      rsi: 61,
      probability: { target_first_rate_pct: 58.0, sample_size: 120, net_expectancy_pct: 1.25, backtest_status: 'VALIDATED_HISTORICAL_DATA' },
      option_recommendation: { strike: 1300, type: 'CE', premium: 42.5, delta: 0.51, lot_size: 250, capital_required: 10625, pcr: 0.85 },
      trade_setup: { entry_range: [1295, 1305], stop_loss: 1275, target_1: 1340 },
    }
  ],
});

const cards = elements['shortlistCards'].children.map(c => c.innerHTML);
console.log(JSON.stringify({ moversHtml: elements['moversList'].innerHTML, cards }));
"""
        proc = subprocess.run(
            [node_bin, "-e", js_harness, str(html_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"node failed (rc={proc.returncode}): {proc.stderr}")
        out = json.loads(proc.stdout)
        self.assertIn("RVOL UNAVAILABLE", out["moversHtml"])

        c_missing, c_rule, c_calc_no_sample, c_valid = out["cards"]
        # 1. Missing probability + missing option recommendation
        self.assertIn("Probability UNAVAILABLE", c_missing)
        self.assertIn("Option Contract &amp; Premium", c_missing)
        self.assertIn("UNAVAILABLE", c_missing)
        self.assertNotIn("62.3", c_missing)
        self.assertNotIn("300", c_missing)
        self.assertIn('data-premium=""', c_missing)

        # 2. Rule confluence only + missing option premium
        self.assertIn("Rule Score 80/100 · No Sample", c_rule)
        self.assertIn("Premium: <b class=\"text-theme-primary\">UNAVAILABLE</b>", c_rule)
        self.assertNotIn("₹0", c_rule)

        # 3. Calculated win rate without sample size distinguished from unavailable
        self.assertIn("61.5%", c_calc_no_sample)
        self.assertIn("Insufficient Evidence · No Sample", c_calc_no_sample)

        # 4. Valid empirical stats & real option premium preserved
        self.assertIn("58.0%", c_valid)
        self.assertIn("EV +1.25% (n=120)", c_valid)
        self.assertIn("₹42.5", c_valid)
        self.assertIn('data-premium="42.5"', c_valid)


if __name__ == "__main__":
    unittest.main()
