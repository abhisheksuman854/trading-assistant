"""Tests for Lesson 11.6.29: Evidence-Driven, Beginner-First Stock Research Experience."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from backend.app.runtime.frontend_server import FrontendStaticHandler
from backend.tests.test_frontend_static_assets import _dispatch_frontend

REPO_ROOT = Path(__file__).resolve().parents[2]
INDEX_HTML = REPO_ROOT / "frontend" / "index.html"
STOCK_RESEARCH_JS = REPO_ROOT / "frontend" / "assets" / "features" / "stock_research.js"


class TestStockResearchExperience(unittest.TestCase):
    def test_01_static_asset_served_and_syntax_ok(self) -> None:
        st, body, hdrs = _dispatch_frontend(FrontendStaticHandler, "/assets/features/stock_research.js")
        self.assertEqual(st, 200)
        self.assertIn("javascript", hdrs.get("content-type", "").lower())
        self.assertIn(b"buildStockResearchModel", body)

        chk = subprocess.run(["node", "--check", str(STOCK_RESEARCH_JS)], capture_output=True, text=True, check=False)
        self.assertEqual(chk.returncode, 0, chk.stderr)

    def test_02_evidence_model_contracts_no_fabrication_and_missing_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "check_sr.mjs"
            driver.write_text(
                f"""
import assert from 'node:assert/strict';
const mod = await import({json.dumps(STOCK_RESEARCH_JS.as_uri())});

// Null input returns null cleanly
assert.equal(mod.buildStockResearchModel(null), null);

// Minimal row with missing profile/fundamentals/F&O/history: NEVER fabricates values or turns missing into 0
const sparse = mod.buildStockResearchModel({{
  symbol: 'INFY',
  isin: 'INE009A01021',
  session_date: '2026-12-21',
  close: 1550.25,
  daily_change_pct: null,
  ret_5d_pct: null,
  sma_20: null,
  volume_ratio: null,
  delivery_pct: null,
  delivery_evidence_state: 'UNAVAILABLE',
  risk_flags: ['INSUFFICIENT_RISK_HISTORY'],
  unavailable_evidence: ['SMA_20', 'ATR_14', 'DELIVERY_20D'],
}}, {{ archive_source: 'original_10', data_freshness: 'HISTORICAL_EOD', session_date: '2026-12-21' }});

assert.equal(sparse.overview.symbol, 'INFY');
assert.equal(sparse.overview.companyName, null);
assert.equal(sparse.overview.sector, null);
assert.equal(sparse.overview.marketCap, null);
assert.match(sparse.overview.missingProfileNote, /not included/i);
assert.match(sparse.overview.freshnessLabel, /Historical daily data/i);
assert.equal(sparse.triggers.length, 0);

const missingCodes = new Set(sparse.missingItems.map(m => m.code));
for (const req of ['SMA_20', 'ATR_14', 'DELIVERY_20D', 'COMPANY_PROFILE', 'FUNDAMENTALS', 'FO_OPEN_INTEREST', 'LIVE_INTRADAY_FEED']) {{
  assert(missingCodes.has(req), `Missing required item: ${{req}}`);
}}
const priceGrp = sparse.evidenceGroups.find(g => g.group === 'Price behaviour');
assert.equal(priceGrp.strength, 'Insufficient');
assert.match(priceGrp.observed, /Unavailable/i);
assert.doesNotMatch(priceGrp.observed, /\\+0\\.00%/);

// Rich row with confirmed breakout, high volume, measured delivery, and contradictory risk flag
const rich = mod.buildStockResearchModel({{
  symbol: 'TCS',
  isin: 'INE467B01029',
  session_date: '2026-12-21',
  close: 4120.0,
  daily_change_pct: 2.4,
  ret_5d_pct: 4.1,
  sma_5: 4050.0,
  sma_20: 3980.0,
  prior_window_high: 4100.0,
  breakout_20d_status: 'CONFIRMED_BREAKOUT',
  volume_ratio: 2.15,
  delivery_pct: 58.4,
  relative_delivery_vs_avg_pct_points: 6.2,
  delivery_evidence_state: 'MEASURED',
  total_score: 78.5,
  risk_flags: ['WEAK_MARKET_BREADTH'],
  unavailable_evidence: [],
}}, {{ archive_source: 'candidate_32', data_freshness: 'HISTORICAL_EOD', session_date: '2026-12-21' }});

assert(rich.triggers.some(t => t.label.includes('20-session high') && t.value.includes('4100')));
assert(rich.triggers.some(t => t.label.includes('Trading activity') && t.value.includes('2.15x')));
assert(rich.triggers.some(t => t.label.includes('Delivery participation') && t.value.includes('58.40%')));
assert.equal(rich.evidenceGroups.find(g => g.group === 'Trading activity').strength, 'Strong');
assert.equal(rich.evidenceGroups.find(g => g.group === 'Delivery participation').strength, 'Strong');
assert.equal(rich.observedRisks.length, 1);
assert.equal(rich.observedRisks[0].code, 'WEAK_MARKET_BREADTH');
assert.match(rich.scoreSummary.explanation, /Not a probability of profit/i);
assert(rich.monitorChecklist.some(c => c.includes('4100')));
assert.doesNotMatch(rich.monitorChecklist.join(' '), /target|stop-loss|buy now/i);

const htmlOut = mod.renderBeginnerStockResearchHtml(rich);
for (const sec of ['srSectionOverview', 'srSectionTriggers', 'srSectionPositive', 'srSectionRisks', 'srSectionMissing', 'srSectionMonitor']) {{
  assert(htmlOut.includes(`id="${{sec}}"`), `Missing rendered section: ${{sec}}`);
}}
console.log('STOCK_RESEARCH_CONTRACTS_OK');
""",
                encoding="utf-8",
            )
            proc = subprocess.run(["node", str(driver)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"STDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
            self.assertIn("STOCK_RESEARCH_CONTRACTS_OK", proc.stdout)

    def test_03_index_html_imports_and_drawer_preserved(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn("from '/assets/features/stock_research.js'", html)
        self.assertIn("renderBeginnerStockResearchHtml", html)
        self.assertIn('id="miDetailDrawer"', html)
        self.assertIn('id="miSaveWatchlistBtn"', html)
        self.assertIn('id="miOpenWatchlistBtn"', html)

        # Inline script syntax check
        scripts = re.findall(r"<script[^>]*>([\s\S]*?)</script>", html)
        with tempfile.TemporaryDirectory() as ntmp:
            for idx, src in enumerate(scripts):
                if not src.strip():
                    continue
                is_module = "export " in src or "import " in src
                p = Path(ntmp) / f"inline_{idx}.{'mjs' if is_module else 'js'}"
                p.write_text(src, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True, check=False)
                self.assertEqual(chk.returncode, 0, f"Inline script {idx} syntax error:\n{chk.stderr}")


if __name__ == "__main__":
    unittest.main()
