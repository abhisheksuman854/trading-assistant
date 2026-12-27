"""Tests for Lesson 11.6.27: Beginner-First UX Mode, Plain-English Market Intelligence & Chart Study Guide."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
INDEX_HTML = REPO_ROOT / "frontend" / "index.html"
UX_MODE_JS = REPO_ROOT / "frontend" / "assets" / "core" / "ux_mode.js"


class TestBeginnerUxAndChartStudy(unittest.TestCase):
    def test_01_ux_mode_js_syntax_glossary_and_narrative_contracts(self) -> None:
        chk = subprocess.run(["node", "--check", str(UX_MODE_JS)], capture_output=True, text=True, check=False)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "check_ux.mjs"
            driver.write_text(
                f"""
import assert from 'node:assert/strict';
const mod = await import({json.dumps(UX_MODE_JS.as_uri())});

// Defaults to beginner mode when localStorage is unavailable
assert.equal(mod.getStoredUxMode(), mod.UX_MODE_BEGINNER);

// Glossary covers all required plain-English terms
const terms = new Map(mod.PLAIN_ENGLISH_GLOSSARY.map(x => [x.term, x.label]));
assert.equal(terms.get('20-DMA'), 'Average price over the last 20 trading sessions');
assert.equal(terms.get('Advances / Declines'), 'Number of stocks rising versus falling');
assert.equal(terms.get('Market Breadth'), 'How widely stocks are participating in the market move');
assert.equal(terms.get('NORMALIZED_CM_EOD_UNAVAILABLE'), 'Verified stock-market data is unavailable');
assert.equal(terms.get('EXCHANGE_OBSERVED'), 'Observed in exchange data');
assert.equal(terms.get('1D_EOD'), 'Daily historical data');
assert.equal(terms.get('Insufficient history'), 'Not enough historical sessions to calculate this reliably');

// Reason code translation never leaks blank text
assert.match(mod.explainReasonCode('NORMALIZED_CM_EOD_UNAVAILABLE'), /not available/i);
assert.match(mod.explainReasonCode('INSUFFICIENT_HISTORY'), /Not enough historical sessions/i);

// UNAVAILABLE narrative stays strictly honest (no fake direction/predictions)
const unavail = mod.buildBeginnerNarrative({{ status: 'UNAVAILABLE', reason: 'NORMALIZED_CM_EOD_UNAVAILABLE' }});
assert(unavail.known.length >= 1);
assert(unavail.unknown.length >= 1);
assert(unavail.risks.length >= 1);
assert.doesNotMatch(unavail.interpretation, /buy now|guaranteed|will rise|probability of profit \\d/i);

// AVAILABLE narrative with insufficient 20d/50d history reports missing history honestly
const avail = mod.buildBeginnerNarrative({{
  status: 'AVAILABLE',
  session_date: '2026-12-21',
  market_overview: {{
    advances: 900,
    declines: 600,
    available_history_sessions: 10,
    pct_above_20_sma: null,
    pct_above_50_sma: null,
    zero_or_missing_volume_count: 5,
    index_snapshot: {{ 'Nifty 50': {{ close: 24500.5 }} }},
  }},
  opportunity_shortlist: [{{ symbol: 'TCS' }}],
}});
assert(avail.known.some(s => s.includes('24500.5')));
assert(avail.known.some(s => s.includes('900')));
assert(avail.unknown.some(s => s.includes('20 trading sessions')));
assert(avail.unknown.some(s => s.includes('50 trading sessions')));
assert(avail.risks.some(s => s.includes('5 symbol(s)')));
assert.match(avail.interpretation, /does not predict/i);

// 1-session archive with 0 advances / 0 declines must NOT say "mixed participation"
const oneSess = mod.buildBeginnerNarrative({{
  status: 'AVAILABLE',
  session_date: '2026-12-24',
  market_overview: {{
    advances: 0,
    declines: 0,
    available_history_sessions: 1,
    pct_above_20_sma: null,
    pct_above_50_sma: null,
    zero_or_missing_volume_count: 0,
    index_snapshot: {{ 'Nifty 50': {{ close: 25280.4 }} }},
  }},
  opportunity_shortlist: [],
}});
assert.match(oneSess.interpretation, /Only 1 historical session/i);
assert.doesNotMatch(oneSess.interpretation, /mixed participation/i);
assert(!oneSess.known.some(s => /0 eligible stocks rose/i.test(s)), 'Must not report fabricated 0 rose/0 fell as a known fact on 1-session archive');
assert(oneSess.unknown.some(s => /Previous-session comparisons/i.test(s)));
assert(oneSess.unknown.some(s => /5 trading sessions/i.test(s)));

// 0-session archive reports no historical sessions honestly
const zeroSess = mod.buildBeginnerNarrative({{
  status: 'AVAILABLE',
  session_date: null,
  market_overview: {{
    advances: 0,
    declines: 0,
    available_history_sessions: 0,
    pct_above_5_sma: null,
    pct_above_20_sma: null,
    pct_above_50_sma: null,
  }},
  opportunity_shortlist: [],
}});
assert.match(zeroSess.interpretation, /No historical sessions/i);
assert(!zeroSess.known.some(s => /0 eligible stocks rose/i.test(s)));

// Sufficient history (>=20 sessions) reports actual counts and 20-DMA breadth
const richSess = mod.buildBeginnerNarrative({{
  status: 'AVAILABLE',
  session_date: '2026-12-24',
  market_overview: {{
    advances: 1120,
    declines: 740,
    available_history_sessions: 30,
    pct_above_5_sma: 61.2,
    pct_above_20_sma: 54.8,
    pct_above_50_sma: null,
    index_snapshot: {{ 'Nifty 50': {{ close: 25280.4 }} }},
  }},
  opportunity_shortlist: [{{ symbol: 'TCS' }}],
}});
assert(richSess.known.some(s => /1120 eligible stocks rose and 740 fell/i.test(s)));
assert(richSess.known.some(s => /54\\.8%/.test(s)));
assert(richSess.unknown.some(s => /50 trading sessions/i.test(s)));
console.log('UX_MODE_CONTRACTS_OK');
""",
                encoding="utf-8",
            )
            proc = subprocess.run(["node", str(driver)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"STDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
            self.assertIn("UX_MODE_CONTRACTS_OK", proc.stdout)

    def test_02_index_html_beginner_sections_data_states_and_chart_guide(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")

        # Header mode toggle
        for elem_id in ("uxModeToggle", "uxModeBeginnerBtn", "uxModeAdvancedBtn"):
            self.assertIn(f'id="{elem_id}"', html)

        # 5 distinct data-state indicators
        for state_id in ("miStateSync", "miStateValidation", "miStateAnalysis", "miStateSession", "miStateBroker"):
            self.assertIn(f'id="{state_id}"', html)

        # Beginner Market Intelligence sections (What This Means, Risks, Learn More)
        for sec_id in ("miWhatThisMeansCard", "miPlainInterpretation", "miKnownList", "miUnknownList", "miRisksCard", "miRisksList", "miLearnMorePanel", "miLearnMoreBody"):
            self.assertIn(f'id="{sec_id}"', html)

        # Advanced functionality preserved
        for adv_id in ("miArchiveSelect", "miDateSelect", "miLimitSelect", "miCompareBtn", "miShortlistBody", "miBreadthGrid", "miIndexContext", "miMethodologyBody"):
            self.assertIn(f'id="{adv_id}"', html)

        # Chart Study guide & KLineCharts Apache-2.0 evaluation note
        self.assertIn('id="chartPlainFreshnessNote"', html)
        self.assertIn('id="chartIndicatorGuide"', html)
        self.assertIn("Apache-2.0", html)
        self.assertIn("KLineCharts", html)

        # Static frontend server allowlist must serve /assets/core/ux_mode.js
        from backend.app.runtime.frontend_server import FrontendStaticHandler
        from backend.tests.test_frontend_static_assets import _dispatch_frontend
        st_ux, body_ux, hdrs_ux = _dispatch_frontend(FrontendStaticHandler, "/assets/core/ux_mode.js")
        self.assertEqual(st_ux, 200)
        self.assertIn("javascript", hdrs_ux.get("content-type", "").lower())
        self.assertIn(b"PLAIN_ENGLISH_GLOSSARY", body_ux)

        # #panel-brokers zero-input invariant preserved
        brokers_match = re.search(r'<section id="panel-brokers"[\s\S]*?</section>', html)
        self.assertIsNotNone(brokers_match)
        self.assertNotIn("<input", brokers_match.group(0))

        # All inline scripts parse cleanly
        scripts = re.findall(r"<script[^>]*>([\s\S]*?)</script>", html)
        self.assertGreaterEqual(len(scripts), 1)
        with tempfile.TemporaryDirectory() as ntmp:
            for idx, src in enumerate(scripts):
                if not src.strip():
                    continue
                is_module = "export " in src or "import " in src
                p = Path(ntmp) / f"inline_{idx}.{'mjs' if is_module else 'js'}"
                p.write_text(src, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True, check=False)
                self.assertEqual(chk.returncode, 0, f"Inline script {idx} syntax error:\n{chk.stderr}")

    def test_03_broker_feed_and_index_provenance_distinctions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "check_status_clarity.mjs"
            driver.write_text(
                f"""
import assert from 'node:assert/strict';
const mod = await import({json.dumps(UX_MODE_JS.as_uri())});

// Broker states: never conflate AUTHENTICATED with live ticks
const out = mod.formatBrokerFeedSummary({{ broker_auth_status: 'EXPLICIT_AUTH_REQUIRED' }});
assert.match(out.compactLabel, /Not signed in/i);
assert.equal(out.tileLabel, 'Signed out');

const noWs = mod.formatBrokerFeedSummary({{
  broker_auth_status: 'AUTHENTICATED',
  transport_status: 'SOCKET_DISCONNECTED',
  market_data_freshness: 'UNAVAILABLE',
}});
assert.match(noWs.compactLabel, /Feed disconnected/i);
assert.equal(noWs.tileLabel, 'Signed in (No stream)');

const closed = mod.formatBrokerFeedSummary({{
  broker_auth_status: 'AUTHENTICATED',
  transport_status: 'SOCKET_CONNECTED',
  market_data_freshness: 'UNAVAILABLE',
  market_data_delivery_status: 'OUTSIDE_TRADING_HOURS',
  in_trading_hours: false,
}});
assert.match(closed.compactLabel, /Market closed/i);
assert.equal(closed.tileLabel, 'Connected · Market closed');

const stale = mod.formatBrokerFeedSummary({{
  broker_auth_status: 'AUTHENTICATED',
  transport_status: 'SOCKET_CONNECTED',
  market_data_freshness: 'STALE',
  in_trading_hours: true,
}});
assert.match(stale.tileDetail, /stale/i);

const live = mod.formatBrokerFeedSummary({{
  broker_auth_status: 'AUTHENTICATED',
  transport_status: 'SOCKET_CONNECTED',
  market_data_freshness: 'FRESH',
  in_trading_hours: true,
}});
assert.equal(live.tileLabel, 'Live ticks active');
assert.equal(live.tone, 'emerald');

// Index provenance labels: distinguish LIVE, LAST_RECEIVED snapshot, HISTORICAL_EOD, and UNAVAILABLE
const idxLive = mod.formatIndexProvenanceLabel({{ presentation_status: 'LIVE', data_source: 'WEBSOCKET_V2' }});
assert.equal(idxLive.isLive, true);
assert.match(idxLive.label, /LIVE · Broker stream/);

const idxSnap = mod.formatIndexProvenanceLabel({{
  presentation_status: 'LAST_RECEIVED',
  data_source: 'WEBSOCKET_V2',
  market_session_status: 'MARKET_CLOSED',
}});
assert.equal(idxSnap.isLive, false);
assert.equal(idxSnap.isStale, true);
assert.match(idxSnap.label, /LAST SNAPSHOT.*Market closed.*Broker stream/);

const idxHist = mod.formatIndexProvenanceLabel({{
  presentation_status: 'HISTORICAL_EOD',
  data_source: 'PUBLIC_NSE_EOD',
  session_date: '2026-12-21',
}});
assert.equal(idxHist.isLive, false);
assert.match(idxHist.label, /HISTORICAL DAILY.*NSE EOD archive.*2026-12-21/);

const idxUnavail = mod.formatIndexProvenanceLabel({{ presentation_status: 'UNAVAILABLE' }});
assert.equal(idxUnavail.isLive, false);
assert.equal(idxUnavail.label, 'UNAVAILABLE');
console.log('STATUS_CLARITY_OK');
""",
                encoding="utf-8",
            )
            proc = subprocess.run(["node", str(driver)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"STDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
            self.assertIn("STATUS_CLARITY_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
