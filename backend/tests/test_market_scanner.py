import http.client
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path

from app.data.angel_one import AngelOneSmartAPIProvider
from app.data.base import DataStatus, issue_provenance_seal
from backend.app.core.market_scanner import (
    OBS_BROKER_QUOTE,
    OBS_CALCULATED,
    OBS_EXCHANGE_OBSERVED,
    OBS_SIMULATED,
    OBS_UNAVAILABLE,
    evaluate_market_scan,
    inspect_local_scanner_data_status,
    run_scanner_walkforward_evaluation,
    scan_angel_one_live_opportunities,
    scan_public_nse_eod,
)
from backend.app.main import ThreadingTradeLensServer, TradeLensAppRuntime, make_api_handler


def _trading_dates(start: date, count: int) -> list[str]:
    out = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _seed_scanner_eod_archive(root: Path, *, num_sessions: int = 55) -> list[str]:
    """Create deterministic NSE EOD CSVs (indices, CM EQ + ISIN, and delivery) covering num_sessions."""
    norm = root / "prospective" / "archive" / "normalized"
    norm.mkdir(parents=True, exist_ok=True)
    dates = _trading_dates(date(2026, 9, 1), num_sessions)

    idx_lines = ["date,index_name,open,high,low,close,volume,turnover_cr,source_file"]
    cm_lines = ["date,isin,symbol,series,open,high,low,close,prev_close,volume,turnover,source_file"]
    deliv_lines = [
        "session_date,symbol,series,traded_qty,deliverable_qty,delivery_pct,source_delivery_pct,validation_status,source_file,source_format"
    ]

    for i, d in enumerate(dates):
        # Nifty 50 modest uptrend: +0.1% per session
        n_close = round(24000.0 + i * 24.0, 2)
        idx_lines.append(f"{d},Nifty 50,{n_close - 15},{n_close + 25},{n_close - 30},{n_close},1000000,5000.0,ind_{d}.csv")
        # Nifty IT outperforming sector
        it_close = round(38000.0 + i * 70.0, 2)
        idx_lines.append(f"{d},Nifty IT,{it_close - 30},{it_close + 50},{it_close - 40},{it_close},400000,2500.0,ind_{d}.csv")
        # Nifty Bank lagging sector
        bk_close = round(52000.0 - i * 10.0, 2)
        idx_lines.append(f"{d},Nifty Bank,{bk_close + 10},{bk_close + 30},{bk_close - 25},{bk_close},500000,3000.0,ind_{d}.csv")

        is_last = (i == num_sessions - 1)

        # 1. STRONG_BRK (INE001A01001): steady base 100..110 then clean 50D + 20D high breakout with 2.2x vol, strong CLV, strong delivery
        if not is_last:
            sb_close = round(100.0 + (i % 8) * 1.1, 2)
            sb_prev = round(100.0 + ((i - 1) % 8) * 1.1, 2) if i > 0 else 99.5
            sb_high = round(sb_close + 1.0, 2)
            sb_low = round(sb_close - 1.5, 2)
            sb_open = round(sb_close - 0.5, 2)
            sb_vol = 200000
            deliv_pct = 45.0
        else:
            sb_open, sb_high, sb_low, sb_close, sb_prev = 107.8, 110.8, 107.2, 110.4, 107.7
            sb_vol = 460000
            deliv_pct = 62.0
        cm_lines.append(
            f"{d},INE001A01001,STRONG_BRK,EQ,{sb_open},{sb_high},{sb_low},{sb_close},{sb_prev},{sb_vol},{round(sb_close * sb_vol, 2)},cm_{d}.zip"
        )
        deliv_lines.append(
            f"{d},STRONG_BRK,EQ,{sb_vol},{int(sb_vol * deliv_pct / 100)},{deliv_pct},{deliv_pct},VALID,deliv_{d}.csv,NSE_SEC_BHAVDATA_FULL_CSV"
        )

        # 2. EARLY_APPR (INE002A01002): approaching 20D high (-1.2% away) with positive RS & rising day
        if not is_last:
            ea_c = round(200.0 + (10.0 if i == num_sessions - 12 else (i % 6)), 2)
            ea_p = 200.0
            ea_o, ea_h, ea_l = round(ea_c - 1.0, 2), round(ea_c + 1.0, 2), round(ea_c - 2.0, 2)
            ea_vol = 150000
        else:
            # prior_20_closing_high = 210.0; close at 208.0 (-0.95% away) with positive day
            ea_o, ea_h, ea_l, ea_c, ea_p = 204.0, 208.5, 203.5, 208.0, 204.0
            ea_vol = 210000
        cm_lines.append(
            f"{d},INE002A01002,EARLY_APPR,EQ,{ea_o},{ea_h},{ea_l},{ea_c},{ea_p},{ea_vol},{round(ea_c * ea_vol, 2)},cm_{d}.zip"
        )

        # 3. WEAK_VOL_BRK (INE003A01003): breaks out on weak 0.5x volume & poor CLV (upper wick)
        if not is_last:
            wb_c = round(300.0 + (i % 5) * 0.5, 2)
            wb_o, wb_h, wb_l, wb_p = round(wb_c - 0.5, 2), round(wb_c + 1.0, 2), round(wb_c - 1.0, 2), 300.0
            wb_vol = 120000
        else:
            wb_o, wb_h, wb_l, wb_c, wb_p = 303.0, 316.0, 302.0, 306.0, 302.0
            wb_vol = 55000
        cm_lines.append(
            f"{d},INE003A01003,WEAK_VOL_BRK,EQ,{wb_o},{wb_h},{wb_l},{wb_c},{wb_p},{wb_vol},{round(wb_c * wb_vol, 2)},cm_{d}.zip"
        )

        # 4. FAIL_REV (INE004A01004): pierces 20D high intraday then closes back below resistance
        if not is_last:
            fr_c = round(400.0 + (i % 4), 2)
            fr_o, fr_h, fr_l, fr_p = round(fr_c - 0.5, 2), round(fr_c + 1.0, 2), round(fr_c - 1.0, 2), 400.0
            fr_vol = 100000
        else:
            fr_o, fr_h, fr_l, fr_c, fr_p = 403.0, 412.0, 399.0, 401.0, 403.0
            fr_vol = 180000
        cm_lines.append(
            f"{d},INE004A01004,FAIL_REV,EQ,{fr_o},{fr_h},{fr_l},{fr_c},{fr_p},{fr_vol},{round(fr_c * fr_vol, 2)},cm_{d}.zip"
        )

        # 5. WEAK_LAG (INE005A01005): steadily declining below 20 SMA, weak RS vs NIFTY
        wl_c = round(500.0 - i * 1.4, 2)
        wl_p = round(500.0 - max(0, i - 1) * 1.4, 2)
        wl_vol = 80000
        cm_lines.append(
            f"{d},INE005A01005,WEAK_LAG,EQ,{wl_c + 1.0},{wl_c + 2.0},{wl_c - 1.5},{wl_c},{wl_p},{wl_vol},{round(wl_c * wl_vol, 2)},cm_{d}.zip"
        )

        # 6. CA_SPLIT (INE006A01006): >45% overnight drop on final day (unadjusted split discontinuity)
        ca_c = 1000.0 if not is_last else 500.0
        ca_p = 1000.0
        cm_lines.append(
            f"{d},INE006A01006,CA_SPLIT,EQ,{ca_c},{ca_c + 5},{ca_c - 5},{ca_c},{ca_p},50000,{round(ca_c * 50000, 2)},cm_{d}.zip"
        )

        # 7. ILLIQ_PENNY (INE007A01007): low turnover (< 1 Cr threshold: 115 * 5000 = 5.75 lakh = 0.0575 Cr)
        il_c = 104.0 if not is_last else 115.0
        il_h = 105.0 if not is_last else 116.0
        cm_lines.append(
            f"{d},INE007A01007,ILLIQ_PENNY,EQ,100.0,{il_h},99.0,{il_c},104.0,5000,575000.0,cm_{d}.zip"
        )

        # 8. STALE_OLD (INE008A01008): missing latest session bar (stops 1 day early)
        if not is_last:
            cm_lines.append(
                f"{d},INE008A01008,STALE_OLD,EQ,250.0,255.0,248.0,252.0,250.0,100000,25200000.0,cm_{d}.zip"
            )

    (norm / "indices_daily.csv").write_text("\n".join(idx_lines) + "\n", encoding="utf-8")
    (norm / "cm_eq_isin_prospective.csv").write_text("\n".join(cm_lines) + "\n", encoding="utf-8")
    (norm / "delivery_prospective.csv").write_text("\n".join(deliv_lines) + "\n", encoding="utf-8")
    return dates


class TestMarketOpportunityScanner(unittest.TestCase):
    def test_01_empty_research_root_returns_explicit_unavailable_no_fabrication(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            empty_root = Path(td) / "empty_research"
            status = inspect_local_scanner_data_status(data_root=empty_root)
            self.assertEqual(status["eod_status"], OBS_UNAVAILABLE)
            self.assertEqual(status["session_count"], 0)
            self.assertIsNone(status["latest_session"])
            self.assertGreaterEqual(len(status["missing_requirements"]), 2)

            scan = scan_public_nse_eod(data_root=empty_root)
            self.assertEqual(scan["status"], OBS_UNAVAILABLE)
            self.assertEqual(scan["observation_category"], OBS_UNAVAILABLE)
            self.assertEqual(scan["candidates"], [])
            self.assertFalse(scan["order_execution_enabled"])
            self.assertGreaterEqual(len(scan["missing_requirements"]), 2)

    def test_02_full_eod_scan_breakout_early_strength_rs_volume_candle_delivery_and_breadth(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_scanner_eod_archive(root, num_sessions=55)
            scan = scan_public_nse_eod(data_root=root, include_rejected=True)

            self.assertEqual(scan["status"], "AVAILABLE")
            self.assertEqual(scan["data_source"], "PUBLIC_NSE_EOD")
            self.assertEqual(scan["observation_category"], OBS_EXCHANGE_OBSERVED)
            self.assertEqual(scan["timeframe"], "1D_EOD")
            self.assertEqual(scan["session_date"], dates[-1])
            self.assertEqual(scan["score_semantics"], "DETERMINISTIC_RESEARCH_RANKING_NOT_WIN_PROBABILITY")

            # Market overview, causal regime, breadth, and verified sector indices
            ov = scan["market_overview"]
            self.assertEqual(ov["status"], "AVAILABLE")
            self.assertEqual(ov["benchmark"]["index_name"], "Nifty 50")
            self.assertEqual(ov["benchmark"]["provenance"], OBS_EXCHANGE_OBSERVED)
            self.assertIsNotNone(ov["benchmark"]["return_1d_pct"])
            self.assertIsNotNone(ov["benchmark"]["return_20d_pct"])
            self.assertIn(ov["regime"]["regime"], {"UPTREND", "SIDEWAYS", "DOWNTREND", "TRANSITION", "INSUFFICIENT_PIVOTS"})

            br = scan["breadth"]
            self.assertEqual(br["status"], "OK")
            self.assertGreater(br["eligible_count"], 0)
            self.assertIsNotNone(br["pct_above_20_sma"])
            self.assertIsNotNone(br["pct_above_50_sma"])
            self.assertGreaterEqual(br["new_20d_closing_highs"], 1)

            sec = scan["sector_strength"]
            self.assertEqual(sec["status"], "AVAILABLE")
            sec_names = [s["index_name"] for s in sec["sectors"]]
            self.assertEqual(sec_names[0], "Nifty IT")
            self.assertIn("Nifty Bank", sec_names)

            # Opportunities shortlist ranking & component scores
            cands = scan["candidates"]
            syms = [c["symbol"] for c in cands]
            self.assertIn("STRONG_BRK", syms)
            self.assertIn("EARLY_APPR", syms)
            self.assertEqual(syms[0], "STRONG_BRK")

            strong = next(c for c in cands if c["symbol"] == "STRONG_BRK")
            self.assertEqual(strong["breakout_status"], "CONFIRMED_20D_HIGH_BREAKOUT")
            self.assertTrue(strong["new_50d_closing_high"])
            self.assertEqual(strong["category"], "CONFIRMED_BREAKOUT")
            self.assertGreater(strong["volume_confirmation"]["volume_ratio_20d"], 2.0)
            self.assertGreater(strong["candle_quality"]["close_location_value"], 0.8)
            self.assertGreater(strong["relative_strength"]["vs_nifty_20d_pct"], 0.0)
            self.assertEqual(strong["delivery_participation"]["status"], "AVAILABLE")
            self.assertEqual(strong["delivery_participation"]["delivery_pct"], 62.0)
            self.assertGreater(strong["delivery_participation"]["vs_trailing_avg_pct_points"], 10.0)
            self.assertEqual(strong["futures_oi"]["status"], OBS_UNAVAILABLE)
            self.assertIn("FO_OI_UNAVAILABLE", strong["missing_data_flags"])
            self.assertGreater(len(strong["qualification_reasons"]), 3)

            # Weak-volume breakout must carry risk flags & not beat confirmed strong breakout
            weak_vol = next(c for c in cands if c["symbol"] == "WEAK_VOL_BRK")
            self.assertIn("WEAK_VOLUME_BREAKOUT", weak_vol["risk_flags"])
            self.assertIn("POOR_CANDLE_QUALITY", weak_vol["risk_flags"])
            self.assertGreater(strong["overall_research_score"], weak_vol["overall_research_score"])
            self.assertIn("DELIVERY_DATA_UNAVAILABLE", weak_vol["missing_data_flags"])
            self.assertIsNone(weak_vol["delivery_participation"]["delivery_pct"])

            # Early / Approaching breakout
            early = next(c for c in scan["early_strength_candidates"] if c["symbol"] == "EARLY_APPR")
            self.assertEqual(early["breakout_status"], "APPROACHING_BREAKOUT")
            self.assertLessEqual(early["distance_from_20d_high_pct"], 0.0)

            # Failure-risk & weak momentum buckets
            fail_syms = [c["symbol"] for c in scan["failure_risk_candidates"]]
            self.assertIn("FAIL_REV", fail_syms)
            weak_syms = [c["symbol"] for c in scan["weak_or_deteriorating_candidates"]]
            self.assertIn("WEAK_LAG", weak_syms)

            # Rejected: CA discontinuity, illiquid, and stale/mixed-date
            rej_by_sym = {c["symbol"]: c for c in scan["rejected_candidates"]}
            self.assertIn("SUSPICIOUS_CA_DISCONTINUITY", rej_by_sym["CA_SPLIT"]["risk_flags"])
            self.assertIn("LOW_LIQUIDITY", rej_by_sym["ILLIQ_PENNY"]["risk_flags"])
            self.assertIn("MIXED_OBSERVATION_DATES", rej_by_sym["STALE_OLD"]["risk_flags"])

    def test_03_ranking_determinism_and_short_history_insufficient_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _seed_scanner_eod_archive(root, num_sessions=55)
            scan_a = scan_public_nse_eod(data_root=root)
            scan_b = scan_public_nse_eod(data_root=root)
            self.assertEqual(
                [(c["symbol"], c["overall_research_score"]) for c in scan_a["candidates"]],
                [(c["symbol"], c["overall_research_score"]) for c in scan_b["candidates"]],
            )

        with tempfile.TemporaryDirectory() as short_td:
            short_root = Path(short_td)
            _seed_scanner_eod_archive(short_root, num_sessions=10)
            short_scan = scan_public_nse_eod(data_root=short_root, include_rejected=True)
            self.assertEqual(short_scan["candidates"], [])
            self.assertEqual(short_scan["summary_counts"]["eligible_evaluated"], 0)
            self.assertTrue(
                all(
                    ("INSUFFICIENT_HISTORY" in c["risk_flags"] or "MIXED_OBSERVATION_DATES" in c["risk_flags"])
                    for c in short_scan["rejected_candidates"]
                )
            )

    def test_04_provenance_isolation_simulated_and_mixed_timeframe_rejected(self) -> None:
        sim_scan = evaluate_market_scan(
            session_date="2026-12-17",
            session_dates=["2026-12-17"],
            bars_by_isin_date={"INE001": {"2026-12-17": {"open": 100, "high": 105, "low": 99, "close": 104, "volume": 100000}}},
            indices_by_name_date={},
            observation_category=OBS_SIMULATED,
        )
        self.assertEqual(sim_scan["status"], OBS_UNAVAILABLE)
        self.assertEqual(sim_scan["reason"], "SIMULATED_DATA_ISOLATED_FROM_REAL_OPPORTUNITY_SCAN")
        self.assertEqual(sim_scan["candidates"], [])

        # Incompatible bar timeframe rejected cleanly
        dates = _trading_dates(date(2026, 10, 1), 25)
        bmap = {
            d: {
                "date": d,
                "isin": "INE_TF",
                "symbol": "TF_BAD",
                "series": "EQ",
                "timeframe": "5m" if i == 24 else "1D_EOD",
                "open": 100.0,
                "high": 105.0,
                "low": 99.0,
                "close": 104.0,
                "volume": 200000.0,
            }
            for i, d in enumerate(dates)
        }
        tf_scan = evaluate_market_scan(
            session_date=dates[-1],
            session_dates=dates,
            bars_by_isin_date={"INE_TF": bmap},
            indices_by_name_date={},
            include_rejected=True,
        )
        self.assertEqual(tf_scan["candidates"], [])
        self.assertIn("INCOMPATIBLE_TIMEFRAME", tf_scan["rejected_candidates"][0]["risk_flags"])

    def test_05_live_angel_one_adapter_separates_live_from_unavailable_and_sealed(self) -> None:
        stale_res = scan_angel_one_live_opportunities(
            stocks=[{"symbol": "RELIANCE", "data_status": DataStatus.SIMULATED}],
            indices=[],
            health_snapshot={"data_status": "UNAVAILABLE", "failure_reasons": ["BROKER_AUTH_EXPLICIT_AUTH_REQUIRED"]},
        )
        self.assertEqual(stale_res["status"], OBS_UNAVAILABLE)
        self.assertEqual(stale_res["reason"], "BROKER_AUTH_EXPLICIT_AUTH_REQUIRED")

        angel = AngelOneSmartAPIProvider()
        dates = _trading_dates(date(2026, 10, 1), 25)
        candles = []
        for i, d in enumerate(dates):
            close = 1300.0 if i < 24 else 1350.0
            candles.append({
                "timestamp": f"{d}T15:15:00+05:30",
                "open": close - 10.0,
                "high": close + 5.0,
                "low": close - 12.0,
                "close": close,
                "volume": 250000 if i < 24 else 550000,
            })
        stock_rec = {
            "symbol": "RELIANCE",
            "isin": "INE002A01018",
            "candles": candles,
            "data_status": DataStatus.LIVE,
        }
        stock_rec["_provenance_seal"] = issue_provenance_seal(angel, "BROKER_QUOTE", symbol="RELIANCE", record=stock_rec)

        live_scan = scan_angel_one_live_opportunities(
            stocks=[stock_rec],
            indices=[{"symbol": "NIFTY 50", "value": 24500.0, "change_pct": 0.4}],
            health_snapshot={"data_status": DataStatus.LIVE, "failure_reasons": []},
            source_provider=angel,
        )
        self.assertEqual(live_scan["status"], "AVAILABLE")
        self.assertEqual(live_scan["observation_category"], OBS_BROKER_QUOTE)
        self.assertEqual(live_scan["timeframe"], "LIVE_INTRADAY_1D_PROVISIONAL")
        self.assertEqual(live_scan["candidates"][0]["symbol"], "RELIANCE")
        self.assertEqual(live_scan["candidates"][0]["delivery_participation"]["status"], OBS_UNAVAILABLE)

    def test_06_chronological_walkforward_study_no_lookahead(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_scanner_eod_archive(root, num_sessions=60)
            from backend.app.core.market_scanner import _load_nse_eod_dataset

            loaded = _load_nse_eod_dataset(root)
            wf = run_scanner_walkforward_evaluation(
                session_dates=loaded["session_dates"],
                bars_by_isin_date=loaded["bars_by_isin_date"],
                indices_by_name_date=loaded["indices_by_name_date"],
                delivery_records=loaded["delivery_records"],
                holding_sessions=5,
                round_trip_cost_bps=20.0,
            )
            self.assertIn(wf["status"], {"AVAILABLE", "NO_QUALIFYING_TRADES"})
            self.assertEqual(len(dates), 60)
            if wf["status"] == "AVAILABLE":
                self.assertEqual(wf["study_design"], "CHRONOLOGICAL_WALK_FORWARD_DESCRIPTIVE_ONLY")
                self.assertIn("chronological_second_half_oos", wf)
                self.assertIn("overall_descriptive", wf)

            # Insufficient history fails cleanly
            short_wf = run_scanner_walkforward_evaluation(
                session_dates=dates[:12],
                bars_by_isin_date=loaded["bars_by_isin_date"],
                indices_by_name_date=loaded["indices_by_name_date"],
            )
            self.assertEqual(short_wf["status"], OBS_UNAVAILABLE)

    def test_07_api_endpoints_and_remote_security_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            research_dir = root / "research"
            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            dates = _seed_scanner_eod_archive(research_dir, num_sessions=55)

            runtime = TradeLensAppRuntime(
                state_dir=state_dir,
                environ={
                    "TRADELENS_RESEARCH_DATA_ROOT": str(research_dir),
                    "TRADELENS_REMOTE_MODE": "0",
                    "TRADELENS_REQUIRE_LOCAL_AUTH": "0",
                },
                allow_sample_fallback=False,
            )
            server = ThreadingTradeLensServer(("127.0.0.1", 0), make_api_handler(runtime))
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/scanner/status", headers={"Host": "localhost:8000"})
                r1 = conn.getresponse()
                d1 = json.loads(r1.read().decode("utf-8"))
                self.assertEqual(r1.status, 200)
                self.assertEqual(d1["eod_status"], "AVAILABLE")
                self.assertEqual(d1["latest_session"], dates[-1])
                self.assertFalse(d1["order_execution_enabled"])

                conn.request("GET", "/api/scanner/opportunities?source=nse_eod&include_rejected=1", headers={"Host": "localhost:8000"})
                r2 = conn.getresponse()
                d2 = json.loads(r2.read().decode("utf-8"))
                self.assertEqual(r2.status, 200)
                self.assertEqual(d2["status"], "AVAILABLE")
                self.assertEqual(d2["observation_category"], OBS_EXCHANGE_OBSERVED)
                self.assertEqual(d2["candidates"][0]["symbol"], "STRONG_BRK")

                conn.request("GET", "/api/scanner/opportunities?source=invalid", headers={"Host": "localhost:8000"})
                r_bad = conn.getresponse()
                r_bad.read()
                self.assertEqual(r_bad.status, 400)

                conn.request("GET", "/api/scanner/walkforward", headers={"Host": "localhost:8000"})
                r3 = conn.getresponse()
                d3 = json.loads(r3.read().decode("utf-8"))
                self.assertEqual(r3.status, 200)
                self.assertIn(d3["status"], {"AVAILABLE", "NO_QUALIFYING_TRADES"})

                # Remote authorization keeps /api/scanner/* blocked
                dec = runtime.remote_access.authorize_request("/api/scanner/opportunities", "GET", "100.95.157.49")
                self.assertFalse(dec.allowed)
            finally:
                server.shutdown()
                server.server_close()

    def test_08_frontend_renders_unavailable_and_observed_scanner_without_zero_fabrication(self) -> None:
        node_bin = shutil.which("node") or "/Users/abhisheksuman/.nvm/versions/node/v22.22.0/bin/node"
        if not Path(node_bin).exists():
            self.skipTest("node runtime not found for frontend scanner rendering verification")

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
const scannerCode = extractBetween('let scannerRequestSeq = 0;', 'document.getElementById(\'scannerSourceSelect\')?.addEventListener');

const els = {};
function makeEl() {
  return {
    innerHTML: '',
    textContent: '',
    value: '',
    className: '',
    classList: {
      _set: new Set(['hidden']),
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
      contains(c) { return this._set.has(c); }
    }
  };
}
const ids = [
  'scannerProvenanceBadge', 'scannerUnavailableBanner', 'scannerBenchClose', 'scannerBenchReturns',
  'scannerRegimeBadge', 'scannerRegimeDetail', 'scannerBreadthAd', 'scannerBreadthSma',
  'scannerCoverageMain', 'scannerCoverageSub', 'scannerCountsStrip', 'scannerSectorStatus',
  'scannerSectorBody', 'scannerMatchedBadge', 'scannerOpportunitiesList', 'scannerFailureRiskList',
  'scannerWeakList', 'scannerRejectedPanel', 'scannerRejectedList', 'scannerDisclosuresBox', 'scannerDateSelect'
];
ids.forEach(id => { els[id] = makeEl(); });

const document = {
  getElementById(id) { return els[id] || null; }
};
const apiFetch = async () => ({ ok: true, json: async () => ({}) });

const factory = new Function('document', 'escapeHtml', 'apiFetch', `${helpersCode}\n${scannerCode}\nreturn { renderMarketScanner };`);
const { renderMarketScanner } = factory(document, escapeHtml, apiFetch);

// 1. Unavailable state (missing local dataset)
renderMarketScanner({
  status: 'UNAVAILABLE',
  reason: 'NO_VERIFIED_NSE_EOD_DATASET_ON_DISK',
  observation_category: 'UNAVAILABLE',
  timeframe: '1D_EOD',
  freshness_status: 'UNAVAILABLE',
  missing_requirements: ['Missing normalized NSE CM equity BhavCopy CSV.'],
  candidates: [],
  disclosures: ['Research-ranking scores order observable evidence only.']
});
if (els.scannerUnavailableBanner.classList.contains('hidden')) throw new Error('Expected visible unavailable banner');
if (!els.scannerUnavailableBanner.innerHTML.includes('Missing normalized NSE CM equity BhavCopy CSV.')) throw new Error('Missing requirement text');
if (els.scannerBenchClose.textContent !== 'UNAVAILABLE') throw new Error('Expected UNAVAILABLE benchmark close');
if (els.scannerOpportunitiesList.innerHTML.includes('₹0')) throw new Error('Must never fabricate ₹0');

// 2. Observed NSE EOD state
renderMarketScanner({
  status: 'AVAILABLE',
  observation_category: 'EXCHANGE_OBSERVED',
  timeframe: '1D_EOD',
  freshness_status: 'HISTORICAL_EOD',
  session_date: '2026-12-17',
  available_dates: ['2026-12-16', '2026-12-17'],
  market_overview: {
    status: 'AVAILABLE',
    benchmark: { close: 25950.0, direction: 'UP', return_1d_pct: 0.4, return_5d_pct: 1.2, return_20d_pct: 3.5 },
    regime: { regime: 'UPTREND' },
    coverage: { session_count: 55, missing_calendar_sessions: [] }
  },
  breadth: { status: 'OK', advances: 3, declines: 1, advance_decline_ratio: 3.0, pct_above_20_sma: 75.0, pct_above_50_sma: 60.0, breadth_regime: 'STRONG_CONSTRUCTIVE_BREADTH' },
  sector_strength: { status: 'AVAILABLE', sectors: [{ index_name: 'Nifty IT', close: 39000, return_1d_pct: 1.1, return_5d_pct: 2.5, rs_vs_nifty_5d_pct: 1.3 }] },
  summary_counts: { total_instruments: 8, eligible_evaluated: 5, confirmed_breakouts: 1, approaching_breakouts: 1, failure_risk_reversals: 1, weak_or_deteriorating: 1, rejected_or_insufficient: 3, matched_opportunities: 1 },
  candidates: [{
    symbol: 'STRONG_BRK',
    isin: 'INE001A01001',
    observation_date: '2026-12-17',
    observation_category: 'EXCHANGE_OBSERVED',
    timeframe: '1D_EOD',
    category: 'CONFIRMED_BREAKOUT',
    breakout_status: 'CONFIRMED_20D_HIGH_BREAKOUT',
    last_price: 110.4,
    last_price_label: 'EXCHANGE_EOD_CLOSE',
    daily_change_pct: 2.51,
    distance_from_20d_high_pct: 2.51,
    evidence_completeness_pct: 100.0,
    overall_research_score: 88.5,
    relative_strength: { vs_nifty_5d_pct: 4.1, vs_nifty_20d_pct: 9.2 },
    volume_confirmation: { volume_ratio_20d: 2.3 },
    candle_quality: { close_location_value: 0.91 },
    delivery_participation: { status: 'AVAILABLE', delivery_pct: 62.0 },
    futures_oi: { status: 'UNAVAILABLE' },
    qualification_reasons: ['Closed above 20D high'],
    risk_flags: [],
    missing_data_flags: ['FO_OI_UNAVAILABLE']
  }],
  failure_risk_candidates: [{ symbol: 'FAIL_REV', breakout_status: 'FAILED_BREAKOUT_REVERSAL', risk_flags: ['FAILED_BREAKOUT_REVERSAL'] }],
  weak_or_deteriorating_candidates: [{ symbol: 'WEAK_LAG', relative_strength: { vs_nifty_20d_pct: -6.5 }, risk_flags: ['WEAK_RELATIVE_STRENGTH'] }],
  rejected_candidates: [],
  disclosures: ['Research-ranking scores order observable evidence only.']
});
if (!els.scannerUnavailableBanner.classList.contains('hidden')) throw new Error('Expected hidden unavailable banner when available');
if (!els.scannerOpportunitiesList.innerHTML.includes('STRONG_BRK')) throw new Error('Expected STRONG_BRK card');
if (!els.scannerOpportunitiesList.innerHTML.includes('Deliv 62.0%')) throw new Error('Expected delivery participation');
if (!els.scannerOpportunitiesList.innerHTML.includes('FO OI: UNAVAILABLE')) throw new Error('Expected explicit FO OI UNAVAILABLE');
if (!els.scannerFailureRiskList.innerHTML.includes('FAIL_REV')) throw new Error('Expected failure risk card');
if (!els.scannerWeakList.innerHTML.includes('WEAK_LAG')) throw new Error('Expected weak momentum card');
console.log('FRONTEND_MARKET_SCANNER_OK');
"""
        proc = subprocess.run(
            [node_bin, "-e", script, str(index_html)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr} stdout={proc.stdout}")
        self.assertIn("FRONTEND_MARKET_SCANNER_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
