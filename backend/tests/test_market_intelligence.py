import csv
import http.client
import json
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path

from backend.app.core.market_intelligence import MarketIntelligenceService
from backend.app.main import ThreadingTradeLensServer, TradeLensAppRuntime, make_api_handler


def _trading_dates(n: int, start: date = date(2026, 11, 2)) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _seed_synthetic_archive(root: Path, *, num_sessions: int = 10, include_future_mutation: bool = False) -> list[str]:
    norm = root / "prospective" / "archive" / "normalized"
    norm.mkdir(parents=True, exist_ok=True)
    dates = _trading_dates(num_sessions)

    idx_lines = ["date,index_name,open,high,low,close,volume,turnover_cr,source_file"]
    for d in dates:
        idx_lines.append(f"{d},Nifty 50,25000.0,25100.0,24900.0,25050.0,100000,2000.0,ind.csv")
    (norm / "indices_daily.csv").write_text("\n".join(idx_lines) + "\n", encoding="utf-8")

    cm_lines = ["date,isin,symbol,series,open,high,low,close,prev_close,volume,turnover,source_file"]
    deliv_lines = [
        "session_date,symbol,series,traded_qty,deliverable_qty,delivery_pct,source_delivery_pct,validation_status,source_file,source_format"
    ]

    for i, d in enumerate(dates):
        # ALPHA: steady uptrend + breakout + high volume + high delivery + liquid on all days
        prev_a = 100.0 + (i - 1) * 0.5 if i > 0 else 99.5
        jump_a = 4.0 if (len(dates) < 15 and i == len(dates) - 1) else (1.5 if i == len(dates) - 1 else 0.0)
        cls_a = 100.0 + i * 0.5 + jump_a
        vol_a = 45000 if i == len(dates) - 1 else 30000
        cm_lines.append(
            f"{d},INE001A01001,ALPHA,EQ,{cls_a-2},{cls_a+0.5},{cls_a-3},{cls_a},{prev_a},{vol_a},{cls_a*vol_a},cm.zip"
        )
        deliv_lines.append(f"{d},ALPHA,EQ,{vol_a},{int(vol_a*0.6)},60.0,60.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV")

        # BETA: declining stock
        prev_b = 200.0 - (i - 1) if i > 0 else 201.0
        cls_b = 200.0 - i
        cm_lines.append(
            f"{d},INE002A01002,BETA,EQ,{cls_b+1},{cls_b+2},{cls_b-1},{cls_b},{prev_b},1000,{cls_b*1000},cm.zip"
        )
        deliv_lines.append(f"{d},BETA,EQ,1000,400,40.0,40.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV")

        # GAMMA: missing delivery on final day
        cm_lines.append(
            f"{d},INE003A01003,GAMMA,EQ,50.0,51.0,49.0,50.5,50.0,1000,50500.0,cm.zip"
        )
        if i < len(dates) - 1:
            deliv_lines.append(f"{d},GAMMA,EQ,1000,500,50.0,50.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV")

        # ZEROVOL: zero volume on final day
        zvol = 0 if i == len(dates) - 1 else 1000
        cm_lines.append(
            f"{d},INE004A01004,ZEROVOL,EQ,80.0,81.0,79.0,80.0,80.0,{zvol},{80*zvol},cm.zip"
        )

        # BADOHLC: invalid high < low on final day
        if i == len(dates) - 1:
            cm_lines.append(f"{d},INE005A01005,BADOHLC,EQ,100.0,90.0,95.0,98.0,99.0,1000,98000.0,cm.zip")
            cm_lines.append(f"{d},,NOISIN,EQ,100.0,102.0,99.0,101.0,100.0,1000,101000.0,cm.zip")
        else:
            cm_lines.append(f"{d},INE005A01005,BADOHLC,EQ,99.0,100.0,98.0,99.0,99.0,1000,99000.0,cm.zip")

    if include_future_mutation:
        fut = "2027-01-04"
        cm_lines.append(f"{fut},INE001A01001,ALPHA,EQ,999.0,1000.0,990.0,995.0,110.0,99999,999999.0,cm.zip")

    (norm / "cm_eq_isin_prospective.csv").write_text("\n".join(cm_lines) + "\n", encoding="utf-8")
    (norm / "delivery_prospective.csv").write_text("\n".join(deliv_lines) + "\n", encoding="utf-8")
    return dates


class TestMarketIntelligence(unittest.TestCase):
    def test_01_breadth_sma_boundaries_and_exclusions_10_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root, num_sessions=10)
            svc = MarketIntelligenceService(data_root=root)
            rep = svc.generate_report(session_date=dates[-1], limit=25)

            self.assertEqual(rep["status"], "AVAILABLE")
            self.assertFalse(rep["requires_broker_auth"])
            self.assertFalse(rep["order_execution_enabled"])

            ov = rep["market_overview"]
            self.assertEqual(ov["available_history_sessions"], 10)
            self.assertEqual(ov["advances"], 1)  # ALPHA
            self.assertEqual(ov["declines"], 1)  # BETA
            self.assertEqual(ov["unchanged"], 2)  # GAMMA, ZEROVOL
            self.assertEqual(ov["advance_decline_ratio"], 1.0)
            self.assertEqual(ov["pct_advancing"], 25.0)
            self.assertIsNotNone(ov["pct_above_5_sma"])
            self.assertIsNone(ov["pct_above_20_sma"])
            self.assertIsNone(ov["pct_above_50_sma"])
            self.assertIsNone(ov["new_20d_closing_highs"])
            self.assertEqual(ov["window_lookback_sessions"], 9)
            self.assertGreaterEqual(ov["new_window_closing_highs"], 1)
            self.assertGreaterEqual(ov["excluded_count"], 2)  # BADOHLC + NOISIN

    def test_02_sma20_available_when_21_sessions_exist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root, num_sessions=21)
            svc = MarketIntelligenceService(data_root=root)
            rep = svc.generate_report(session_date=dates[-1], limit=25)

            ov = rep["market_overview"]
            self.assertEqual(ov["available_history_sessions"], 21)
            self.assertIsNotNone(ov["pct_above_20_sma"])
            self.assertEqual(ov["sma_20_status"], "AVAILABLE")
            self.assertIsNone(ov["pct_above_50_sma"])
            self.assertEqual(ov["new_20d_hl_status"], "AVAILABLE")
            alpha = next(r for r in rep["opportunity_shortlist"] if r["symbol"] == "ALPHA")
            self.assertEqual(alpha["breakout_20d_status"], "CONFIRMED_BREAKOUT")
            self.assertIsNotNone(alpha["sma_20"])

    def test_03_ranking_determinism_missing_delivery_and_watch_exclusions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root, num_sessions=10)
            svc = MarketIntelligenceService(data_root=root)
            rep1 = svc.generate_report(session_date=dates[-1], limit=25)
            rep2 = svc.generate_report(session_date=dates[-1], limit=25)
            self.assertEqual(rep1, rep2)

            shortlist = rep1["opportunity_shortlist"]
            self.assertEqual(shortlist[0]["symbol"], "ALPHA")
            self.assertEqual(shortlist[0]["rank"], 1)
            self.assertEqual(shortlist[0]["scoring_version"], "v2_continuous_causal")
            self.assertEqual(shortlist[0]["relative_delivery_status"], "INSUFFICIENT_HISTORY")
            self.assertEqual(shortlist[0]["component_scores"]["delivery_participation"], 0.0)
            self.assertGreater(shortlist[0]["total_score"], 0.0)
            self.assertLessEqual(shortlist[0]["total_score"], 75.0)
            self.assertEqual(shortlist[0]["delivery_pct"], 60.0)
            self.assertEqual(shortlist[0]["source_delivery_pct"], 60.0)

            # GAMMA (missing delivery), ZEROVOL, BADOHLC, NOISIN must be in avoid_watch, not shortlist
            shortlist_syms = {r["symbol"] for r in shortlist}
            for excluded_sym in ("GAMMA", "ZEROVOL", "BADOHLC", "NOISIN"):
                self.assertNotIn(excluded_sym, shortlist_syms)
            aw_by_sym = {x["symbol"]: x for x in rep1["avoid_watch"]}
            self.assertIn("MISSING_DELIVERY", aw_by_sym["GAMMA"]["reasons"])
            self.assertIn("ZERO_OR_MISSING_VOLUME", aw_by_sym["ZEROVOL"]["reasons"])
            self.assertIn("INVALID_OHLCV", aw_by_sym["BADOHLC"]["reasons"])
            self.assertIn("MISSING_ISIN", aw_by_sym["NOISIN"]["reasons"])

    def test_04_lookahead_prevention_and_historical_date_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            d1 = _seed_synthetic_archive(Path(td1), num_sessions=10, include_future_mutation=False)
            d2 = _seed_synthetic_archive(Path(td2), num_sessions=10, include_future_mutation=True)
            rep1 = MarketIntelligenceService(data_root=Path(td1)).generate_report(session_date=d1[-1])
            rep2 = MarketIntelligenceService(data_root=Path(td2)).generate_report(session_date=d2[-1])
            self.assertEqual(rep1["market_overview"], rep2["market_overview"])
            self.assertEqual(rep1["opportunity_shortlist"], rep2["opportunity_shortlist"])

    def test_05_empty_stale_and_http_api_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            empty_rep = MarketIntelligenceService(data_root=root).generate_report()
            self.assertEqual(empty_rep["status"], "UNAVAILABLE")

            dates = _seed_synthetic_archive(root / "research", num_sessions=10)
            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            runtime = TradeLensAppRuntime(
                state_dir=state_dir,
                environ={
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root / "research"),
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
                conn.request("GET", f"/api/public-eod/intelligence?date={dates[-1]}&limit=10", headers={"Host": "localhost:8000"})
                r1 = conn.getresponse()
                d1 = json.loads(r1.read().decode("utf-8"))
                self.assertEqual(r1.status, 200)
                self.assertEqual(d1["status"], "AVAILABLE")
                self.assertFalse(d1["requires_broker_auth"])

                conn.request("GET", "/api/public-eod/intelligence?date=bad-date", headers={"Host": "localhost:8000"})
                r2 = conn.getresponse()
                r2.read()
                self.assertEqual(r2.status, 400)

                conn.request("GET", "/api/public-eod/intelligence?limit=0", headers={"Host": "localhost:8000"})
                r3 = conn.getresponse()
                r3.read()
                self.assertEqual(r3.status, 400)

                conn.request("GET", "/api/public-eod/intelligence?date=2099-01-01", headers={"Host": "localhost:8000"})
                r4 = conn.getresponse()
                d4 = json.loads(r4.read().decode("utf-8"))
                self.assertEqual(r4.status, 200)
                self.assertEqual(d4["status"], "UNAVAILABLE")
                conn.close()
            finally:
                server.shutdown()
                server.server_close()

            html = Path(__file__).resolve().parents[2].joinpath("frontend", "index.html").read_text(encoding="utf-8")
            for marker in ("tab-intelligence", "panel-intelligence", "/api/public-eod/intelligence", "miShortlistBody", "miEtfBody"):
                self.assertIn(marker, html)

    def test_06_liquidity_policy_microcap_boundary_and_missing_turnover(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root, num_sessions=10)
            norm = root / "prospective" / "archive" / "normalized"
            with (norm / "cm_eq_isin_prospective.csv").open("a", encoding="utf-8") as f:
                for i, d in enumerate(dates):
                    # MICRO: ~3 lakh turnover (1000 * 300 = 300,000) -> LOW_LIQUIDITY
                    f.write(f"{d},INE010A01010,MICRO,EQ,298,302,297,300,295,1000,300000,cm.zip\n")
                    # JUSTBELOW: turnover 2,490,000 (< 2,500,000) -> LOW_LIQUIDITY
                    f.write(f"{d},INE011A01011,JUSTBELOW,EQ,248,250,247,249,245,10000,2490000,cm.zip\n")
                    # JUSTABOVE: turnover 2,510,000 (>= 2,500,000) and vol 10,000, missing raw turnover -> computed
                    f.write(f"{d},INE012A01012,JUSTABOVE,EQ,250,252,249,251,245,10000,,cm.zip\n")
            with (norm / "delivery_prospective.csv").open("a", encoding="utf-8") as f:
                for d in dates:
                    for sym, vol in (("MICRO", 1000), ("JUSTBELOW", 10000), ("JUSTABOVE", 10000)):
                        f.write(f"{d},{sym},EQ,{vol},{int(vol*0.6)},60.0,60.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")

            rep = MarketIntelligenceService(data_root=root).generate_report(session_date=dates[-1], limit=50)
            self.assertEqual(rep["liquidity_policy"]["min_turnover_inr"], 2_500_000.0)
            self.assertFalse(rep["liquidity_policy"]["empirically_validated"])
            shortlist_syms = {r["symbol"]: r for r in rep["opportunity_shortlist"]}
            aw_syms = {r["symbol"]: r for r in rep["avoid_watch"]}
            self.assertNotIn("MICRO", shortlist_syms)
            self.assertNotIn("JUSTBELOW", shortlist_syms)
            self.assertIn("LOW_LIQUIDITY", aw_syms["MICRO"]["reasons"])
            self.assertIn("LOW_LIQUIDITY", aw_syms["JUSTBELOW"]["reasons"])
            self.assertIn("JUSTABOVE", shortlist_syms)
            self.assertEqual(shortlist_syms["JUSTABOVE"]["liquidity_status"], "PASS")
            self.assertEqual(shortlist_syms["JUSTABOVE"]["turnover_inr"], 2_510_000.0)

    def test_07_instrument_classification_etf_and_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root, num_sessions=10)
            norm = root / "prospective" / "archive" / "normalized"
            with (norm / "cm_eq_isin_prospective.csv").open("a", encoding="utf-8") as f:
                for d in dates:
                    f.write(f"{d},INF109KC1Q72,HEALTHIETF,EQ,194,196,193,195,192,500000,97500000,cm.zip\n")
                    f.write(f"{d},INE999A01099,BEITEM,BE,100,102,99,101,100,50000,5050000,cm.zip\n")
                    f.write(f"{d},XYZ123456789,WEIRDISIN,EQ,100,102,99,101,100,50000,5050000,cm.zip\n")
            with (norm / "delivery_prospective.csv").open("a", encoding="utf-8") as f:
                for d in dates:
                    f.write(f"{d},HEALTHIETF,EQ,500000,400000,80.0,80.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                    f.write(f"{d},BEITEM,BE,50000,30000,60.0,60.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                    f.write(f"{d},WEIRDISIN,EQ,50000,30000,60.0,60.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")

            rep = MarketIntelligenceService(data_root=root).generate_report(session_date=dates[-1], limit=50)
            shortlist_syms = {r["symbol"] for r in rep["opportunity_shortlist"]}
            etf_syms = {r["symbol"]: r for r in rep["etf_research_results"]}
            aw_syms = {r["symbol"]: r for r in rep["avoid_watch"]}

            self.assertNotIn("HEALTHIETF", shortlist_syms)
            self.assertIn("HEALTHIETF", etf_syms)
            self.assertEqual(etf_syms["HEALTHIETF"]["instrument_type"], "ETF_OR_MF_UNIT")
            self.assertEqual(etf_syms["HEALTHIETF"]["etf_note"], "ETF_DELIVERY_NOT_EQUIVALENT_TO_EQUITY")

            self.assertNotIn("BEITEM", shortlist_syms)
            self.assertNotIn("WEIRDISIN", shortlist_syms)
            self.assertEqual(aw_syms["WEIRDISIN"]["instrument_type"], "UNKNOWN")
            self.assertIn("NON_OPERATING_EQUITY_OR_UNKNOWN_TYPE", aw_syms["WEIRDISIN"]["reasons"])

    def test_08_extreme_move_overnight_gap_and_atr_extension(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root, num_sessions=16)
            norm = root / "prospective" / "archive" / "normalized"
            with (norm / "cm_eq_isin_prospective.csv").open("a", encoding="utf-8") as f:
                for i, d in enumerate(dates):
                    if i == len(dates) - 1:
                        # +20% daily move
                        f.write(f"{d},INE020A01020,MOVER20,EQ,102,120,101,120,100,100000,12000000,cm.zip\n")
                        # +7% overnight gap
                        f.write(f"{d},INE021A01021,GAPPER,EQ,107,109,106,108,100,100000,10800000,cm.zip\n")
                        # ATR extension (> 2.5x ATR(14) above SMA) with < 10% move
                        f.write(f"{d},INE022A01022,STRETCH,EQ,101,109,101,109,100,100000,10900000,cm.zip\n")
                    else:
                        f.write(f"{d},INE020A01020,MOVER20,EQ,99.5,100.5,99.5,100,100,50000,5000000,cm.zip\n")
                        f.write(f"{d},INE021A01021,GAPPER,EQ,99.5,100.5,99.5,100,100,50000,5000000,cm.zip\n")
                        f.write(f"{d},INE022A01022,STRETCH,EQ,99.8,100.2,99.8,100,100,50000,5000000,cm.zip\n")
            with (norm / "delivery_prospective.csv").open("a", encoding="utf-8") as f:
                for d in dates:
                    for sym in ("MOVER20", "GAPPER", "STRETCH"):
                        f.write(f"{d},{sym},EQ,100000,60000,60.0,60.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")

            rep = MarketIntelligenceService(data_root=root).generate_report(session_date=dates[-1], limit=50)
            aw_syms = {r["symbol"]: r for r in rep["avoid_watch"]}
            self.assertIn("EXTREME_DAILY_MOVE", aw_syms["MOVER20"]["reasons"])
            self.assertEqual(aw_syms["MOVER20"]["caution_status"], "WATCH_CAUTION")
            self.assertIn("LARGE_OVERNIGHT_GAP", aw_syms["GAPPER"]["reasons"])
            self.assertIn("ATR_EXTENSION", aw_syms["STRETCH"]["reasons"])

            # Verify INSUFFICIENT_RISK_HISTORY when < 15 sessions
            rep_10 = MarketIntelligenceService(data_root=root).generate_report(session_date=dates[9], limit=50)
            alpha_10 = next(r for r in rep_10["opportunity_shortlist"] if r["symbol"] == "ALPHA")
            self.assertIn("INSUFFICIENT_RISK_HISTORY", alpha_10["risk_flags"])

    def test_09_continuous_scoring_monotonicity_bounds_and_correlation_separation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root, num_sessions=10)
            norm = root / "prospective" / "archive" / "normalized"
            with (norm / "cm_eq_isin_prospective.csv").open("a", encoding="utf-8") as f:
                for i, d in enumerate(dates):
                    for sym, isin, mult, hi_pad in (
                        ("VOL12", "INE030A01030", 1.2, 0.2),
                        ("VOL20", "INE031A01031", 2.0, 0.2),
                        ("VOL40", "INE032A01032", 4.0, 0.2),
                        ("LOWCLV", "INE033A01033", 2.0, 4.0),
                    ):
                        vol = int(30000 * mult) if i == len(dates) - 1 else 30000
                        cls_p = 100.0 + i * 0.5 + (2.0 if i == len(dates) - 1 else 0.0)
                        prev_p = 100.0 + (i - 1) * 0.5 if i > 0 else 99.5
                        f.write(
                            f"{d},{isin},{sym},EQ,{cls_p-2},{cls_p+hi_pad},{cls_p-2.5},{cls_p},{prev_p},{vol},{cls_p*vol},cm.zip\n"
                        )
            with (norm / "delivery_prospective.csv").open("a", encoding="utf-8") as f:
                for i, d in enumerate(dates):
                    for sym, mult in (("VOL12", 1.2), ("VOL20", 2.0), ("VOL40", 4.0), ("LOWCLV", 2.0)):
                        vol = int(30000 * mult) if i == len(dates) - 1 else 30000
                        f.write(f"{d},{sym},EQ,{vol},{int(vol*0.5)},50.0,50.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")

            rep = MarketIntelligenceService(data_root=root).generate_report(session_date=dates[-1], limit=50)
            by_sym = {r["symbol"]: r for r in rep["opportunity_shortlist"]}

            # Smooth monotonic volume increase -> strictly increasing volume_expansion & total_score
            self.assertLess(by_sym["VOL12"]["component_scores"]["volume_expansion"], by_sym["VOL20"]["component_scores"]["volume_expansion"])
            self.assertLess(by_sym["VOL20"]["component_scores"]["volume_expansion"], by_sym["VOL40"]["component_scores"]["volume_expansion"])
            self.assertLess(by_sym["VOL12"]["total_score"], by_sym["VOL20"]["total_score"])
            self.assertLess(by_sym["VOL20"]["total_score"], by_sym["VOL40"]["total_score"])

            # Orthogonalization: VOL20 & LOWCLV share identical trend_persistence but differ in breakout_candle_quality (CLV)
            self.assertEqual(by_sym["VOL20"]["component_scores"]["trend_persistence"], by_sym["LOWCLV"]["component_scores"]["trend_persistence"])
            self.assertGreater(by_sym["VOL20"]["component_scores"]["breakout_candle_quality"], by_sym["LOWCLV"]["component_scores"]["breakout_candle_quality"])

            # Component and total bounds
            for r in rep["opportunity_shortlist"]:
                self.assertGreaterEqual(r["total_score"], 0.0)
                self.assertLessEqual(r["total_score"], 100.0)
                for v in r["component_scores"].values():
                    self.assertGreaterEqual(v, 0.0)
                    self.assertLessEqual(v, 25.0)

    def test_10_relative_delivery_21_sessions_causality_and_series_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            dates = _seed_synthetic_archive(Path(td1), num_sessions=21, include_future_mutation=False)
            _seed_synthetic_archive(Path(td2), num_sessions=21, include_future_mutation=True)

            # Give ALPHA 35% delivery in prior 20 days and 75% on day 21, plus ETF and BE series
            for td, add_future in ((td1, False), (td2, True)):
                norm = Path(td) / "prospective" / "archive" / "normalized"
                with (norm / "cm_eq_isin_prospective.csv").open("a", encoding="utf-8") as f:
                    for i, d in enumerate(dates):
                        f.write(f"{d},INF109KC1Q72,HEALTHIETF,EQ,194,196,193,195,192,500000,97500000,cm.zip\n")
                deliv_rows = []
                with (norm / "delivery_prospective.csv").open("r", encoding="utf-8") as f:
                    for line in f:
                        if ",ALPHA,EQ," in line and line.startswith(dates[-1]):
                            parts = line.strip().split(",")
                            parts[4] = str(int(int(parts[3]) * 0.75))
                            parts[5] = "75.0"
                            parts[6] = "75.0"
                            deliv_rows.append(",".join(parts) + "\n")
                        elif ",ALPHA,EQ," in line:
                            parts = line.strip().split(",")
                            parts[4] = str(int(int(parts[3]) * 0.35))
                            parts[5] = "35.0"
                            parts[6] = "35.0"
                            deliv_rows.append(",".join(parts) + "\n")
                        else:
                            deliv_rows.append(line)
                    for i, d in enumerate(dates):
                        deliv_rows.append(f"{d},ALPHA,BE,30000,27000,90.0,90.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                        deliv_rows.append(f"{d},HEALTHIETF,EQ,500000,450000,90.0,90.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                    if add_future:
                        deliv_rows.append("2027-01-04,ALPHA,EQ,30000,3000,10.0,10.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                (norm / "delivery_prospective.csv").write_text("".join(deliv_rows), encoding="utf-8")

            rep1 = MarketIntelligenceService(data_root=Path(td1)).generate_report(session_date=dates[-1], limit=50)
            rep2 = MarketIntelligenceService(data_root=Path(td2)).generate_report(session_date=dates[-1], limit=50)
            self.assertEqual(rep1["relative_delivery_policy"]["status"], "AVAILABLE")

            a1 = next(r for r in rep1["opportunity_shortlist"] if r["symbol"] == "ALPHA")
            a2 = next(r for r in rep2["opportunity_shortlist"] if r["symbol"] == "ALPHA")
            self.assertEqual(a1["relative_delivery_status"], "AVAILABLE")
            self.assertAlmostEqual(a1["trailing_avg_delivery_pct"], 35.0, places=2)
            self.assertAlmostEqual(a1["relative_delivery_vs_avg_pct_points"], 40.0, places=2)
            self.assertGreater(a1["component_scores"]["delivery_participation"], 20.0)
            self.assertEqual(a1, a2)  # Future mutation does not alter causal result

            etf = next(r for r in rep1["etf_research_results"] if r["symbol"] == "HEALTHIETF")
            self.assertEqual(etf["relative_delivery_status"], "EXCLUDED_ETF_NON_EQUITY")
            self.assertEqual(etf["component_scores"]["delivery_participation"], 0.0)

    def test_11_five_session_return_interval_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _trading_dates(6)
            norm = root / "prospective" / "archive" / "normalized"
            norm.mkdir(parents=True, exist_ok=True)

            idx_lines = ["date,index_name,open,high,low,close,volume,turnover_cr,source_file"]
            cm_lines = ["date,isin,symbol,series,open,high,low,close,prev_close,volume,turnover,source_file"]
            deliv_lines = [
                "session_date,symbol,series,traded_qty,deliverable_qty,delivery_pct,source_delivery_pct,validation_status,source_file,source_format"
            ]
            closes = [100.0, 102.0, 104.0, 106.0, 108.0, 110.0]
            for i, d in enumerate(dates):
                idx_lines.append(f"{d},Nifty 50,25000,25100,24900,25050,100000,2000.0,ind.csv")
                c = closes[i]
                prev_c = closes[i - 1] if i > 0 else 99.0
                cm_lines.append(f"{d},INE555A01001,FIVERET,EQ,{c-1},{c+0.5},{c-1.5},{c},{prev_c},50000,{c*50000},cm.zip")
                deliv_lines.append(f"{d},FIVERET,EQ,50000,30000,60.0,60.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV")

            (norm / "indices_daily.csv").write_text("\n".join(idx_lines) + "\n", encoding="utf-8")
            (norm / "cm_eq_isin_prospective.csv").write_text("\n".join(cm_lines) + "\n", encoding="utf-8")
            (norm / "delivery_prospective.csv").write_text("\n".join(deliv_lines) + "\n", encoding="utf-8")

            svc = MarketIntelligenceService(data_root=root)
            with (norm / "cm_eq_isin_prospective.csv").open("r", encoding="utf-8", newline="") as f:
                cm_rows = list(csv.DictReader(f))
            causal_dates5, bars5, _, conf5 = svc._build_bars_by_isin_date(cm_rows, dates[4])
            key5 = next(iter(bars5.keys()))
            ev5 = svc._evaluate_instrument(
                key=key5,
                date_map=bars5[key5],
                causal_dates=causal_dates5,
                target_date=dates[4],
                deliv_by_key={},
                deliv_ambiguous=set(),
                deliv_history_by_sym_ser={},
                breadth_summary=None,
                conflicting_duplicate_dates=conf5.get(key5, ()),
            )
            self.assertIsNone(ev5["ret_5d_pct"])
            self.assertIn("RETURN_5D", ev5["unavailable_evidence"])

            # At 6 sessions (5 intervals), ret_5d_pct must compare close[5] (110.0) against close[0] (100.0) = +10.0%.
            rep6 = svc.generate_report(session_date=dates[5], limit=10)
            row6 = next(r for r in rep6["opportunity_shortlist"] if r["symbol"] == "FIVERET")
            self.assertAlmostEqual(row6["ret_5d_pct"], 10.0, places=4)
            self.assertNotIn("RETURN_5D", row6["unavailable_evidence"])

    def test_12_duplicate_cm_observation_identical_vs_conflicting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root, num_sessions=10)
            norm = root / "prospective" / "archive" / "normalized"

            # Add IDENTDUP (exact duplicate row), CONFDUP (same ISIN, conflicting close/vol), SYMDUP (same ISIN, different symbol)
            with (norm / "cm_eq_isin_prospective.csv").open("a", encoding="utf-8") as f:
                for i, d in enumerate(dates):
                    c = 100.0 + i * 0.5 + (3.0 if i == len(dates) - 1 else 0.0)
                    prev_c = 100.0 + (i - 1) * 0.5 if i > 0 else 99.5
                    vol = 45000 if i == len(dates) - 1 else 30000
                    f.write(f"{d},INE701A01001,IDENTDUP,EQ,{c-1},{c+0.5},{c-1.5},{c},{prev_c},{vol},{c*vol},cm.zip\n")
                    f.write(f"{d},INE702A01002,CONFDUP,EQ,{c-1},{c+0.5},{c-1.5},{c},{prev_c},{vol},{c*vol},cm.zip\n")
                    f.write(f"{d},INE703A01003,SYMDUP,EQ,{c-1},{c+0.5},{c-1.5},{c},{prev_c},{vol},{c*vol},cm.zip\n")
                    if i == len(dates) - 1:
                        # Identical duplicate on final day -> preserved
                        f.write(f"{d},INE701A01001,IDENTDUP,EQ,{c-1},{c+0.5},{c-1.5},{c},{prev_c},{vol},{c*vol},cm2.zip\n")
                        # Conflicting OHLCV duplicate on final day -> excluded
                        f.write(f"{d},INE702A01002,CONFDUP,EQ,{c-1},{c+0.5},{c-1.5},{c+2.0},{prev_c},{vol+1000},{(c+2.0)*(vol+1000)},cm2.zip\n")
                        # Differing symbol for same ISIN on final day -> excluded
                        f.write(f"{d},INE703A01003,SYMDUP_ALT,EQ,{c-1},{c+0.5},{c-1.5},{c},{prev_c},{vol},{c*vol},cm2.zip\n")

            with (norm / "delivery_prospective.csv").open("a", encoding="utf-8") as f:
                for d in dates:
                    for sym in ("IDENTDUP", "CONFDUP", "SYMDUP"):
                        f.write(f"{d},{sym},EQ,45000,27000,60.0,60.0,VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")

            rep = MarketIntelligenceService(data_root=root).generate_report(session_date=dates[-1], limit=50)
            shortlist_syms = {r["symbol"] for r in rep["opportunity_shortlist"]}
            aw_by_sym = {r["symbol"]: r for r in rep["avoid_watch"]}

            self.assertIn("IDENTDUP", shortlist_syms)
            self.assertNotIn("CONFDUP", shortlist_syms)
            self.assertNotIn("SYMDUP", shortlist_syms)
            self.assertIn("CONFLICTING_DUPLICATE_CM_OBSERVATION", aw_by_sym["CONFDUP"]["reasons"])
            self.assertIn("CONFLICTING_DUPLICATE_CM_OBSERVATION", aw_by_sym["SYMDUP"]["reasons"])

    def test_13_http_min_turnover_and_min_volume_validation_and_delivery_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root / "research", num_sessions=10)
            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            runtime = TradeLensAppRuntime(
                state_dir=state_dir,
                environ={
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root / "research"),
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
                for bad_query in ("min_turnover=abc", "min_volume=abc"):
                    conn.request("GET", f"/api/public-eod/intelligence?{bad_query}", headers={"Host": "localhost:8000"})
                    resp = conn.getresponse()
                    resp.read()
                    self.assertEqual(resp.status, 400)

                conn.request(
                    "GET",
                    f"/api/public-eod/intelligence?date={dates[-1]}&min_turnover=0&min_volume=0",
                    headers={"Host": "localhost:8000"},
                )
                ok = conn.getresponse()
                payload = json.loads(ok.read().decode("utf-8"))
                self.assertEqual(ok.status, 200)
                alpha = next(r for r in payload["opportunity_shortlist"] if r["symbol"] == "ALPHA")
                self.assertEqual(alpha["delivery_evidence_state"], "INSUFFICIENT_HISTORY")
                self.assertEqual(alpha["component_states"]["delivery_participation"], "INSUFFICIENT_HISTORY")
                self.assertEqual(alpha["component_scores"]["delivery_participation"], 0.0)
                self.assertIn("[INSUFFICIENT_HISTORY]", alpha["explanation"])
            finally:
                server.shutdown()
                server.server_close()

    def test_14_isin_safe_delivery_history_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates = _seed_synthetic_archive(root, num_sessions=30)
            norm = root / "prospective" / "archive" / "normalized"

            # Add:
            # - SPAL: ISIN INE212I01016 for first 24 sessions -> INE212I01024 for last 6 sessions
            # - RENAMED: same ISIN INE888A01001, symbol RENOLD for 29 sessions -> RENNEW on final session
            # - SHORTISIN: uninterrupted ISIN INE888A01002 for last 10 sessions (< 21)
            # - INVALDEL: uninterrupted ISIN INE888A01003 for 30 sessions, INVALID_RECORD on final day
            # - MISSDEL: uninterrupted ISIN INE888A01004 for 30 sessions, missing delivery on final day
            # - ETF21: INF109KC1Q72 for 30 sessions
            with (norm / "cm_eq_isin_prospective.csv").open("a", encoding="utf-8") as f:
                for i, d in enumerate(dates):
                    spal_isin = "INE212I01016" if i < 24 else "INE212I01024"
                    f.write(f"{d},{spal_isin},SPAL,EQ,100,103,99,102,100,50000,5100000,cm.zip\n")
                    ren_sym = "RENOLD" if i < 29 else "RENNEW"
                    f.write(f"{d},INE888A01001,{ren_sym},EQ,100,103,99,102,100,50000,5100000,cm.zip\n")
                    if i >= 20:
                        f.write(f"{d},INE888A01002,SHORTISIN,EQ,100,103,99,102,100,50000,5100000,cm.zip\n")
                    f.write(f"{d},INE888A01003,INVALDEL,EQ,100,103,99,102,100,50000,5100000,cm.zip\n")
                    f.write(f"{d},INE888A01004,MISSDEL,EQ,100,103,99,102,100,50000,5100000,cm.zip\n")
                    f.write(f"{d},INF109KC1Q72,ETF21,EQ,100,103,99,102,100,50000,5100000,cm.zip\n")

            with (norm / "delivery_prospective.csv").open("a", encoding="utf-8") as f:
                for i, d in enumerate(dates):
                    dpct = 35.0 if i < len(dates) - 1 else 75.0
                    dqty = int(50000 * dpct / 100.0)
                    f.write(f"{d},SPAL,EQ,50000,{dqty},{dpct},{dpct},VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                    ren_sym = "RENOLD" if i < 29 else "RENNEW"
                    f.write(f"{d},{ren_sym},EQ,50000,{dqty},{dpct},{dpct},VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                    if i >= 20:
                        f.write(f"{d},SHORTISIN,EQ,50000,{dqty},{dpct},{dpct},VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                    if i < len(dates) - 1:
                        f.write(f"{d},INVALDEL,EQ,50000,{dqty},{dpct},{dpct},VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                        f.write(f"{d},MISSDEL,EQ,50000,{dqty},{dpct},{dpct},VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                    else:
                        f.write(f"{d},INVALDEL,EQ,50000,,,,INVALID_RECORD,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")
                    f.write(f"{d},ETF21,EQ,50000,{dqty},{dpct},{dpct},VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV\n")

            svc = MarketIntelligenceService(data_root=root)
            rep = svc.generate_report(session_date=dates[-1], limit=100)

            # 1 & 2. Uninterrupted 30-session ALPHA retains MEASURED & 7.5 delivery points (60% constant delivery)
            alpha = next(r for r in rep["opportunity_shortlist"] if r["symbol"] == "ALPHA")
            self.assertEqual(alpha["delivery_evidence_state"], "MEASURED")
            self.assertEqual(alpha["component_states"]["delivery_participation"], "MEASURED")
            self.assertAlmostEqual(alpha["component_scores"]["delivery_participation"], 7.5, places=2)

            # 3. SPAL (cross-ISIN transition): must be IDENTITY_AMBIGUOUS with 0.0 points
            spal = next(r for r in rep["opportunity_shortlist"] if r["symbol"] == "SPAL")
            self.assertEqual(spal["isin"], "INE212I01024")
            self.assertEqual(spal["delivery_evidence_state"], "IDENTITY_AMBIGUOUS")
            self.assertEqual(spal["component_states"]["delivery_participation"], "IDENTITY_AMBIGUOUS")
            self.assertEqual(spal["component_scores"]["delivery_participation"], 0.0)
            self.assertIn("IDENTITY_AMBIGUOUS", spal["risk_flags"])

            # 4. Symbol rename under same ISIN: no unsupported cross-symbol merge -> INSUFFICIENT_HISTORY
            ren = next(r for r in rep["opportunity_shortlist"] if r["symbol"] == "RENNEW")
            self.assertEqual(ren["delivery_evidence_state"], "INSUFFICIENT_HISTORY")
            self.assertEqual(ren["component_scores"]["delivery_participation"], 0.0)

            # 5. Uninterrupted ISIN with < 21 sessions -> INSUFFICIENT_HISTORY
            short_row = next(r for r in rep["opportunity_shortlist"] if r["symbol"] == "SHORTISIN")
            self.assertEqual(short_row["delivery_evidence_state"], "INSUFFICIENT_HISTORY")
            self.assertEqual(short_row["component_scores"]["delivery_participation"], 0.0)

            # 6. ETF exclusion -> EXCLUDED_ETF_NON_EQUITY
            etf_row = next(r for r in rep["etf_research_results"] if r["symbol"] == "ETF21")
            self.assertEqual(etf_row["delivery_evidence_state"], "EXCLUDED_ETF_NON_EQUITY")
            self.assertEqual(etf_row["component_scores"]["delivery_participation"], 0.0)

            # 7. Invalid & missing current delivery -> avoid_watch (never 0% or MEASURED)
            aw_by_sym = {r["symbol"]: r for r in rep["avoid_watch"]}
            self.assertIn("UNVERIFIED_DELIVERY", aw_by_sym["INVALDEL"]["reasons"])
            self.assertIn("MISSING_DELIVERY", aw_by_sym["MISSDEL"]["reasons"])

    def test_15_archive_selection_and_temporal_isin_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            research = root / "research"
            # Seed original_10 with 10 sessions
            dates10 = _seed_synthetic_archive(research, num_sessions=10)

            # Seed candidate_30 with 30 sessions, including RECOV (transition outside 21-session window:
            # OLD_ISIN on first 5 days, NEW_ISIN on next 25 days)
            cand_dir = research / "prospective" / "archive" / "normalized_candidate_30"
            cand_dir.mkdir(parents=True, exist_ok=True)
            dates30 = _trading_dates(30, start=date(2026, 10, 1))
            idx_lines = ["date,index_name,open,high,low,close,volume,turnover_cr,source_file"]
            cm_lines = ["date,isin,symbol,series,open,high,low,close,prev_close,volume,turnover,source_file"]
            del_lines = ["session_date,symbol,series,traded_qty,deliverable_qty,delivery_pct,source_delivery_pct,validation_status,source_file,source_format"]
            for i, d in enumerate(dates30):
                idx_lines.append(f"{d},Nifty 50,25000,25100,24900,25050,100000,2000.0,ind.csv")
                # ALPHA30 uninterrupted (wide enough bar range so ATR(14) prevents ATR_EXTENSION flag)
                c = 100.0 + i * 0.5 + (1.0 if i == len(dates30) - 1 else 0.0)
                pc = 100.0 + (i - 1) * 0.5 if i > 0 else 99.5
                vol = 60000 if i == len(dates30) - 1 else 40000
                cm_lines.append(f"{d},INE001A01001,ALPHA30,EQ,{c-2},{c+0.5},{c-2.5},{c},{pc},{vol},{c*vol},cm.zip")
                dp = 75.0 if i == len(dates30) - 1 else 35.0
                del_lines.append(f"{d},ALPHA30,EQ,{vol},{int(vol*dp/100)},{dp},{dp},VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV")
                # RECOV: INE900A01001 for i < 5, INE900A01002 for i >= 5 (25 sessions -> outside 21d window on day 30!)
                rec_isin = "INE900A01001" if i < 5 else "INE900A01002"
                cm_lines.append(f"{d},{rec_isin},RECOV,EQ,{c-2},{c+0.5},{c-2.5},{c},{pc},{vol},{c*vol},cm.zip")
                del_lines.append(f"{d},RECOV,EQ,{vol},{int(vol*dp/100)},{dp},{dp},VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV")

            (cand_dir / "indices_daily.csv").write_text("\n".join(idx_lines) + "\n", encoding="utf-8")
            (cand_dir / "cm_eq_isin_prospective.csv").write_text("\n".join(cm_lines) + "\n", encoding="utf-8")
            (cand_dir / "delivery_prospective.csv").write_text("\n".join(del_lines) + "\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                MarketIntelligenceService(data_root=research, archive_source="/etc/passwd")

            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            runtime = TradeLensAppRuntime(
                state_dir=state_dir,
                environ={
                    "TRADELENS_RESEARCH_DATA_ROOT": str(research),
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
                # Invalid source -> 400
                conn.request("GET", "/api/public-eod/intelligence?source=bad_src", headers={"Host": "localhost:8000"})
                r_bad = conn.getresponse()
                r_bad.read()
                self.assertEqual(r_bad.status, 400)

                # Default original_10 -> 10 sessions
                conn.request("GET", f"/api/public-eod/intelligence?date={dates10[-1]}&limit=10", headers={"Host": "localhost:8000"})
                r10 = conn.getresponse()
                d10 = json.loads(r10.read().decode("utf-8"))
                self.assertEqual(r10.status, 200)
                self.assertEqual(d10["archive_source"], "original_10")
                self.assertEqual(d10["data_freshness"], "HISTORICAL_EOD")
                self.assertEqual(d10["market_overview"]["available_history_sessions"], 10)

                # Explicit candidate_30 -> 30 sessions, isolated cache, RECOV recovered after 21 independent sessions!
                conn.request("GET", f"/api/public-eod/intelligence?source=candidate_30&date={dates30[-1]}&limit=20", headers={"Host": "localhost:8000"})
                r30 = conn.getresponse()
                d30 = json.loads(r30.read().decode("utf-8"))
                self.assertEqual(r30.status, 200)
                self.assertEqual(d30["archive_source"], "candidate_30")
                self.assertEqual(d30["market_overview"]["available_history_sessions"], 30)
                recov = next(r for r in d30["opportunity_shortlist"] if r["symbol"] == "RECOV")
                self.assertEqual(recov["isin"], "INE900A01002")
                self.assertEqual(recov["delivery_evidence_state"], "MEASURED")
                self.assertGreater(recov["component_scores"]["delivery_participation"], 20.0)

                # Missing candidate_30 files -> UNAVAILABLE (no silent fallback to original_10)
                for fn in ("cm_eq_isin_prospective.csv", "delivery_prospective.csv", "indices_daily.csv"):
                    (cand_dir / fn).unlink()
                conn.request("GET", "/api/public-eod/intelligence?source=candidate_30", headers={"Host": "localhost:8000"})
                rmiss = conn.getresponse()
                dmiss = json.loads(rmiss.read().decode("utf-8"))
                self.assertEqual(rmiss.status, 200)
                self.assertEqual(dmiss["status"], "UNAVAILABLE")
                self.assertEqual(dmiss["archive_source"], "candidate_30")
            finally:
                server.shutdown()
                server.server_close()

            # Verify frontend UI elements use CSP-safe event delegation and 7-section explainable detail panel
            html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
            for token in (
                "miArchiveSelect",
                "original_10",
                "candidate_30",
                "miDetailDrawer",
                "miComparisonPanel",
                "openMarketIntelligenceDetail",
                "data-mi-key",
                "tr[data-mi-key]",
                "MI_RISK_EXPLANATIONS",
                "MI_UNAVAILABLE_EXPLANATIONS",
                "1. Opportunity Summary",
                "2. Why It Ranked",
                "3. Technical Interpretation",
                "4. Market Context",
                "5. Risks &amp; Missing Evidence",
                "6. What To Check Next",
                "7. Data Provenance &amp; Methodology",
                "8. Opportunity Quality",
                "9. What Could Invalidate This Setup?",
                "10. Evidence To Monitor",
            ):
                self.assertIn(token, html)
            self.assertNotIn("onclick=\"openMarketIntelligenceDetail", html)

    def test_16_opportunity_quality_and_invalidation_intelligence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dates10 = _seed_synthetic_archive(root, num_sessions=10)
            rep10 = MarketIntelligenceService(data_root=root, archive_source="original_10").generate_report(
                session_date=dates10[-1], limit=10
            )
            a10 = next(r for r in rep10["opportunity_shortlist"] if r["symbol"] == "ALPHA")
            dims10 = a10["opportunity_quality"]["dimensions"]
            self.assertEqual(dims10["trend_quality"]["classification"], "INSUFFICIENT")
            self.assertEqual(dims10["breakout_quality"]["classification"], "INSUFFICIENT")
            self.assertEqual(dims10["delivery_participation"]["classification"], "INSUFFICIENT")
            self.assertEqual(dims10["volatility_extension_risk"]["classification"], "INSUFFICIENT")
            self.assertEqual(dims10["broader_market_support"]["classification"], "INSUFFICIENT")
            self.assertTrue(
                any(c["status"] == "INSUFFICIENT_EVIDENCE" for c in a10["invalidation_intelligence"]["invalidation_conditions"])
            )

        with tempfile.TemporaryDirectory() as td30:
            root30 = Path(td30)
            dates30 = _seed_synthetic_archive(root30, num_sessions=30)
            rep30 = MarketIntelligenceService(data_root=root30, archive_source="original_10").generate_report(
                session_date=dates30[-1], limit=10
            )
            a30 = next(r for r in rep30["opportunity_shortlist"] if r["symbol"] == "ALPHA")
            dims30 = a30["opportunity_quality"]["dimensions"]
            self.assertEqual(dims30["trend_quality"]["classification"], "SUPPORTED")
            self.assertEqual(dims30["breakout_quality"]["classification"], "SUPPORTED")
            self.assertEqual(dims30["liquidity_adequacy"]["classification"], "SUPPORTED")
            self.assertEqual(dims30["volatility_extension_risk"]["classification"], "SUPPORTED")
            self.assertIn(dims30["broader_market_support"]["classification"], ("WEAK", "MIXED", "SUPPORTED"))
            self.assertTrue(
                any(c["status"] == "MONITOR" and c["reference_available"] for c in a30["invalidation_intelligence"]["invalidation_conditions"])
            )

    def test_17_candidate_32_integration_cache_isolation_and_consistency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            research = root / "research"
            dates10 = _seed_synthetic_archive(research, num_sessions=10)

            # Seed candidate_30 (30 sessions) and candidate_32 (same 30 + 2 extra sessions)
            dates32 = _trading_dates(32, start=date(2026, 10, 1))
            dates30 = dates32[:30]

            for sub, dlist in (("normalized_candidate_30", dates30), ("normalized_candidate_32", dates32)):
                ddir = research / "prospective" / "archive" / sub
                ddir.mkdir(parents=True, exist_ok=True)
                idx_lines = ["date,index_name,open,high,low,close,volume,turnover_cr,source_file"]
                cm_lines = ["date,isin,symbol,series,open,high,low,close,prev_close,volume,turnover,source_file"]
                del_lines = ["session_date,symbol,series,traded_qty,deliverable_qty,delivery_pct,source_delivery_pct,validation_status,source_file,source_format"]
                for i, d in enumerate(dlist):
                    idx_lines.append(f"{d},Nifty 50,25000,25100,24900,25050,100000,2000.0,ind.csv")
                    c = 100.0 + i * 0.5 + (1.0 if i in (len(dates30) - 1, len(dates32) - 1) else 0.0)
                    pc = 100.0 + (i - 1) * 0.5 if i > 0 else 99.5
                    vol = 60000 if i in (len(dates30) - 1, len(dates32) - 1) else 40000
                    cm_lines.append(f"{d},INE001A01001,ALPHA32,EQ,{c-2},{c+0.5},{c-2.5},{c},{pc},{vol},{c*vol},cm.zip")
                    dp = 75.0 if i in (len(dates30) - 1, len(dates32) - 1) else 35.0
                    del_lines.append(f"{d},ALPHA32,EQ,{vol},{int(vol*dp/100)},{dp},{dp},VALID,sec.csv,NSE_SEC_BHAVDATA_FULL_CSV")
                (ddir / "indices_daily.csv").write_text("\n".join(idx_lines) + "\n", encoding="utf-8")
                (ddir / "cm_eq_isin_prospective.csv").write_text("\n".join(cm_lines) + "\n", encoding="utf-8")
                (ddir / "delivery_prospective.csv").write_text("\n".join(del_lines) + "\n", encoding="utf-8")

            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            runtime = TradeLensAppRuntime(
                state_dir=state_dir,
                environ={"TRADELENS_RESEARCH_DATA_ROOT": str(research), "TRADELENS_REMOTE_MODE": "0", "TRADELENS_REQUIRE_LOCAL_AUTH": "0"},
                allow_sample_fallback=False,
            )
            server = ThreadingTradeLensServer(("127.0.0.1", 0), make_api_handler(runtime))
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

                # Compare candidate_30 vs candidate_32 on common session dates30[-1]
                conn.request("GET", f"/api/public-eod/intelligence?source=candidate_30&date={dates30[-1]}&limit=10", headers={"Host": "localhost:8000"})
                d30 = json.loads(conn.getresponse().read().decode("utf-8"))
                conn.request("GET", f"/api/public-eod/intelligence?source=candidate_32&date={dates30[-1]}&limit=10", headers={"Host": "localhost:8000"})
                d32_prev = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertEqual(d30["market_overview"]["eligible_count"], d32_prev["market_overview"]["eligible_count"])
                self.assertEqual(d30["opportunity_shortlist"], d32_prev["opportunity_shortlist"])

                # Latest date on candidate_32 -> 32 sessions
                conn.request("GET", f"/api/public-eod/intelligence?source=candidate_32&date={dates32[-1]}&limit=10", headers={"Host": "localhost:8000"})
                r32 = conn.getresponse()
                d32 = json.loads(r32.read().decode("utf-8"))
                self.assertEqual(r32.status, 200)
                self.assertEqual(d32["archive_source"], "candidate_32")
                self.assertEqual(d32["market_overview"]["available_history_sessions"], 32)
                self.assertEqual(d32["date_range"], {"start": dates32[0], "end": dates32[-1]})
                self.assertIn("opportunity_quality", d32["opportunity_shortlist"][0])
                self.assertIn("invalidation_intelligence", d32["opportunity_shortlist"][0])

                # Unavailable date on candidate_32
                conn.request("GET", "/api/public-eod/intelligence?source=candidate_32&date=2099-01-01", headers={"Host": "localhost:8000"})
                d_unavail = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertEqual(d_unavail["status"], "UNAVAILABLE")

                # Missing candidate_32 archive -> UNAVAILABLE (no fallback)
                c32_dir = research / "prospective" / "archive" / "normalized_candidate_32"
                for fn in ("cm_eq_isin_prospective.csv", "delivery_prospective.csv", "indices_daily.csv"):
                    (c32_dir / fn).unlink()
                conn.request("GET", "/api/public-eod/intelligence?source=candidate_32", headers={"Host": "localhost:8000"})
                d_miss = json.loads(conn.getresponse().read().decode("utf-8"))
                self.assertEqual(d_miss["status"], "UNAVAILABLE")
                self.assertEqual(d_miss["archive_source"], "candidate_32")
            finally:
                server.shutdown()
                server.server_close()

            html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
            self.assertIn('value="candidate_32"', html)
            self.assertIn("Expanded 32 Sessions (through 21 Dec 2026)", html)

    def test_18_clean_dashboard_layout_and_slide_over_drawer(self) -> None:
        html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
        # Compact operational bar & collapsible system health
        for token in (
            'id="compactStatusBar"',
            'id="compactEodPill"',
            'id="compactEodDate"',
            'id="compactBrokerPill"',
            'id="toggleSystemHealthBtn"',
            'id="systemHealthDetails" class="hidden',
        ):
            self.assertIn(token, html)

        # Market Intelligence default active tab & hidden research panel
        self.assertIn('id="tab-intelligence"', html)
        self.assertIn('id="panel-research" class="hidden', html)
        self.assertIn("switchTab('intelligence');", html)

        # 5-card Market KPI strip & 2-column movers workspace
        for token in (
            'id="miKpiStrip"',
            'id="miKpiNifty50"',
            'id="miKpiBankNifty"',
            'id="miKpiAdvances"',
            'id="miKpiDeclines"',
            'id="miKpiSma20"',
            'id="miMoversPanel"',
            'id="miTopGainersBody"',
            'id="miHighDelivBody"',
        ):
            self.assertIn(token, html)

        # Slide-over detail drawer with dialog semantics and Escape handler
        for token in (
            'id="miDetailBackdrop"',
            'id="miDetailDrawer" role="dialog" aria-modal="true"',
            'id="miCloseDetailBtn"',
            "if (ev.key === 'Escape') clearMarketIntelligenceDetail();",
            'renderMarketMovers()',
        ):
            self.assertIn(token, html)

        # CSP safety: no inline onclick handlers
        self.assertNotIn("onclick=", html)


if __name__ == "__main__":
    unittest.main()
