import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from backend.app.core.public_nse_eod import (
    PROVENANCE_CALCULATED,
    PROVENANCE_EXCHANGE_OBSERVED,
    PublicNseEodService,
)
from backend.app.main import ThreadingTradeLensServer, TradeLensAppRuntime, make_api_handler


def _seed_normalized_archive(root: Path, *, include_ambiguous_delivery: bool = False) -> None:
    norm = root / "prospective" / "archive" / "normalized"
    norm.mkdir(parents=True, exist_ok=True)
    (norm / "indices_daily.csv").write_text(
        "\n".join([
            "date,index_name,open,high,low,close,volume,turnover_cr,source_file",
            "2026-12-16,Nifty 50,25800.0,25900.0,25750.0,25850.0,100000,2000.0,ind_close_all_16122026.csv",
            "2026-12-17,Nifty 50,25860.0,26000.0,25820.0,25950.0,110000,2100.0,ind_close_all_17122026.csv",
        ]) + "\n",
        encoding="utf-8",
    )
    (norm / "cm_eq_isin_prospective.csv").write_text(
        "\n".join([
            "date,isin,symbol,series,open,high,low,close,prev_close,volume,turnover,source_file",
            "2026-12-16,INE002A01018,RELIANCE,EQ,1280.0,1295.0,1275.0,1290.0,1270.0,500000,645000000,cm_16.zip",
            "2026-12-17,INE002A01018,RELIANCE,EQ,1290.0,1310.0,1285.0,1300.0,1290.0,600000,780000000,cm_17.zip",
            "2026-12-17,INE467B01029,TCS,EQ,4100.0,4150.0,4080.0,4120.0,4000.0,200000,824000000,cm_17.zip",
        ]) + "\n",
        encoding="utf-8",
    )
    deliv_lines = [
        "session_date,symbol,series,traded_qty,deliverable_qty,delivery_pct,source_delivery_pct,validation_status,source_file,source_format",
        "2026-12-17,RELIANCE,EQ,600000,300000,50.0,50.0,VALID,sec_bhavdata_full_17122026.csv,NSE_SEC_BHAVDATA_FULL_CSV",
        "2026-12-17,TCS,EQ,200000,100000,50.0,50.0,VALID,sec_bhavdata_full_17122026.csv,NSE_SEC_BHAVDATA_FULL_CSV",
    ]
    if include_ambiguous_delivery:
        deliv_lines.append(
            "2026-12-17,TCS,EQ,200000,120000,60.0,60.0,VALID,sec_bhavdata_full_17122026_dup.csv,NSE_SEC_BHAVDATA_FULL_CSV"
        )
    (norm / "delivery_prospective.csv").write_text("\n".join(deliv_lines) + "\n", encoding="utf-8")


class TestPublicNseEod(unittest.TestCase):
    def test_01_status_chart_and_watchlist_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _seed_normalized_archive(root)
            svc = PublicNseEodService(data_root=root)

            st = svc.get_status()
            self.assertEqual(st["status"], "AVAILABLE")
            self.assertEqual(st["latest_date"], "2026-12-17")
            self.assertFalse(st["requires_broker_auth"])
            self.assertFalse(st["is_intraday"])
            self.assertEqual(st["timeframe"], "1D_EOD")

            chart = svc.get_daily_chart(symbol="Nifty 50", limit=30)
            self.assertEqual(chart["status"], "AVAILABLE")
            self.assertEqual(chart["timeframe"], "1D_EOD")
            self.assertFalse(chart["is_intraday"])
            self.assertEqual(chart["latest_available_session"], "2026-12-17")
            self.assertEqual(chart["provenance_category"], PROVENANCE_EXCHANGE_OBSERVED)
            self.assertEqual(len(chart["bars"]), 2)
            self.assertEqual(chart["bars"][1]["provenance"]["ohlcv"], PROVENANCE_EXCHANGE_OBSERVED)
            self.assertEqual(chart["bars"][1]["provenance"]["daily_change_pct"], PROVENANCE_CALCULATED)

            wl = svc.get_watchlist(session_date="2026-12-17", limit=10)
            self.assertEqual(wl["status"], "AVAILABLE")
            self.assertEqual(wl["latest_available_session"], "2026-12-17")
            tcs = next(r for r in wl["rows"] if r["symbol"] == "TCS")
            self.assertEqual(tcs["daily_change_pct"], 3.0)
            self.assertEqual(tcs["delivery_status"], "AVAILABLE")
            self.assertEqual(tcs["deliverable_qty"], 100000)
            self.assertEqual(tcs["field_provenance"]["close"], PROVENANCE_EXCHANGE_OBSERVED)
            self.assertEqual(tcs["field_provenance"]["daily_change_pct"], PROVENANCE_CALCULATED)
            self.assertEqual(tcs["field_provenance"]["delivery_pct"], PROVENANCE_CALCULATED)

    def test_02_missing_data_and_ambiguous_delivery_join_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            empty_svc = PublicNseEodService(data_root=Path(td) / "empty")
            self.assertEqual(empty_svc.get_status()["status"], "UNAVAILABLE")
            self.assertEqual(empty_svc.get_daily_chart(symbol="Nifty 50")["status"], "UNAVAILABLE")
            self.assertEqual(empty_svc.get_watchlist()["status"], "UNAVAILABLE")

            ambig_root = Path(td) / "ambig"
            _seed_normalized_archive(ambig_root, include_ambiguous_delivery=True)
            ambig_svc = PublicNseEodService(data_root=ambig_root)
            wl = ambig_svc.get_watchlist(session_date="2026-12-17")
            tcs = next(r for r in wl["rows"] if r["symbol"] == "TCS")
            self.assertEqual(tcs["delivery_status"], "AMBIGUOUS_DELIVERY_JOIN")
            self.assertIsNone(tcs["deliverable_qty"])
            self.assertIsNone(tcs["delivery_pct"])

    def test_03_public_eod_http_accessible_without_broker_auth_and_live_gates_intact(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            _seed_normalized_archive(root / "research")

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
                conn.request("GET", "/api/public-eod/status", headers={"Host": "localhost:8000"})
                r1 = conn.getresponse()
                d1 = json.loads(r1.read().decode("utf-8"))
                self.assertEqual(r1.status, 200)
                self.assertEqual(d1["status"], "AVAILABLE")
                self.assertEqual(d1["latest_date"], "2026-12-17")

                conn.request("GET", "/api/public-eod/chart?symbol=Nifty%2050", headers={"Host": "localhost:8000"})
                r2 = conn.getresponse()
                d2 = json.loads(r2.read().decode("utf-8"))
                self.assertEqual(r2.status, 200)
                self.assertEqual(d2["timeframe"], "1D_EOD")

                conn.request("GET", "/api/public-eod/watchlist?date=2026-12-17", headers={"Host": "localhost:8000"})
                r3 = conn.getresponse()
                d3 = json.loads(r3.read().decode("utf-8"))
                self.assertEqual(r3.status, 200)
                self.assertEqual(len(d3["rows"]), 2)

                # Live broker gate remains UNAVAILABLE without Angel One auth
                conn.request("GET", "/api/scan", headers={"Host": "localhost:8000"})
                r4 = conn.getresponse()
                d4 = json.loads(r4.read().decode("utf-8"))
                self.assertEqual(r4.status, 200)
                self.assertEqual(d4["data_status"], "UNAVAILABLE")
                self.assertEqual(d4["all_watchlist_stocks"], [])
                conn.close()
            finally:
                server.shutdown()
                server.server_close()

    def test_04_frontend_disables_silent_demo_fallback_and_static_fundamentals(self) -> None:
        html = Path(__file__).resolve().parents[2].joinpath("frontend", "index.html").read_text(encoding="utf-8")
        self.assertNotIn("scanData = fallbackData;", html)
        self.assertIn("Public NSE EOD Research (No Broker Auth Required)", html)
        self.assertIn("Verified Fundamental &amp; DCF Feed: UNAVAILABLE", html)

    def test_05_validate_cm_zip_preserves_isin_and_handles_missing_isin(self) -> None:
        import csv
        import io
        import zipfile
        from datetime import date
        from scratch.daily_research.acquire_and_validate import validate_cm_zip

        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=[
                "TradDt", "TckrSymb", "SctySrs", "ISIN",
                "OpnPric", "HghPric", "LwPric", "ClsPric", "PrvsClsgPric",
                "TtlTradgVol", "TtlTrfVal",
            ],
        )
        writer.writeheader()
        writer.writerow({
            "TradDt": "2026-12-17", "TckrSymb": "HDFCBANK", "SctySrs": "EQ", "ISIN": " INE040A01034 ",
            "OpnPric": "872.45", "HghPric": "878.05", "LwPric": "858.0", "ClsPric": "877.5",
            "PrvsClsgPric": "879.0", "TtlTradgVol": "28887540", "TtlTrfVal": "25000000000",
        })
        writer.writerow({
            "TradDt": "2026-12-17", "TckrSymb": "NOISIN", "SctySrs": "EQ", "ISIN": "",
            "OpnPric": "100.0", "HghPric": "102.0", "LwPric": "99.0", "ClsPric": "101.0",
            "PrvsClsgPric": "100.0", "TtlTradgVol": "1000", "TtlTrfVal": "100000",
        })
        writer.writerow({
            "TradDt": "2026-12-17", "TckrSymb": "HDFCBANK", "SctySrs": "BE", "ISIN": "INE040A01034",
            "OpnPric": "872.0", "HghPric": "875.0", "LwPric": "870.0", "ClsPric": "874.0",
            "PrvsClsgPric": "873.0", "TtlTradgVol": "500", "TtlTrfVal": "437000",
        })

        with tempfile.TemporaryDirectory() as td:
            zpath = Path(td) / "BhavCopy_NSE_CM_0_0_0_20261217_F_0000.csv.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("BhavCopy_NSE_CM_0_0_0_20261217_F_0000.csv", buf.getvalue())
            stats, eq_rows = validate_cm_zip(zpath, date(2026, 12, 17))

        self.assertEqual(stats["eq_rows"], 2)
        by_sym = {r["symbol"]: r for r in eq_rows}
        self.assertEqual(by_sym["HDFCBANK"]["isin"], "INE040A01034")
        self.assertEqual(by_sym["HDFCBANK"]["series"], "EQ")
        self.assertEqual(by_sym["HDFCBANK"]["close"], 877.5)
        self.assertEqual(by_sym["NOISIN"]["isin"], "")

    def test_06_delivery_serialization_and_watchlist_series_isolation(self) -> None:
        import csv
        from backend.app.core.delivery_intelligence import (
            parse_sec_bhavdata_full_csv,
            validate_and_compute_delivery_record,
        )

        raw_csv = "\n".join([
            "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER",
            "HDFCBANK, EQ, 17-Dec-2026, 879.0, 872.45, 878.05, 858.0, 877.5, 877.5, 870.0, 1000, 8.7, 10, 450, 45.00",
            "HDFCBANK, BE, 17-Dec-2026, 879.0, 872.45, 878.05, 858.0, 877.5, 877.5, 870.0, 500, 4.3, 5, 500, 100.00",
            "TCS, EQ, 17-Dec-2026, 2562.1, 2525.0, 2560.0, 2482.0, 2495.0, 2495.0, 2500.0, 1000, 25.0, 10, 0, 0.00",
            "INFY, EQ, 17-Dec-2026, 1500.0, 1505.0, 1510.0, 1495.0, 1502.0, 1502.0, 1503.0, 1000, 15.0, 10, -, -",
            "SBIN, EQ, 17-Dec-2026, 800.0, 801.0, 805.0, 798.0, 802.0, 802.0, 801.0, 100, 0.8, 2, 150, 150.00",
        ]) + "\n"
        parsed = [
            validate_and_compute_delivery_record(r)
            for r in parse_sec_bhavdata_full_csv(raw_csv, source_file="sec_bhavdata_full_17122026.csv")
        ]
        by_key = {(r["symbol"], r["series"]): r for r in parsed}
        self.assertEqual(by_key[("HDFCBANK", "EQ")]["validation_status"], "VALID")
        self.assertEqual(by_key[("HDFCBANK", "EQ")]["delivery_percentage"], 45.0)
        self.assertEqual(by_key[("HDFCBANK", "EQ")]["provenance"]["source_delivery_pct"], "45.00")
        self.assertEqual(by_key[("TCS", "EQ")]["validation_status"], "VALID")
        self.assertEqual(by_key[("TCS", "EQ")]["delivery_percentage"], 0.0)
        self.assertEqual(by_key[("INFY", "EQ")]["validation_status"], "INVALID_RECORD")
        self.assertIsNone(by_key[("INFY", "EQ")]["delivery_percentage"])
        self.assertEqual(by_key[("SBIN", "EQ")]["validation_status"], "INVALID_DELIVERABLE_EXCEEDS_TRADED")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            norm = root / "prospective" / "archive" / "normalized"
            norm.mkdir(parents=True, exist_ok=True)
            (norm / "indices_daily.csv").write_text(
                "date,index_name,open,high,low,close,volume,turnover_cr,source_file\n",
                encoding="utf-8",
            )
            (norm / "cm_eq_isin_prospective.csv").write_text(
                "\n".join([
                    "date,isin,symbol,series,open,high,low,close,prev_close,volume,turnover,source_file",
                    "2026-12-17,INE040A01034,HDFCBANK,EQ,872.45,878.05,858.0,877.5,879.0,1000,870000,cm_17.zip",
                    "2026-12-17,INE467B01029,TCS,EQ,2525.0,2560.0,2482.0,2495.0,2562.1,1000,2500000,cm_17.zip",
                    "2026-12-17,INE009A01021,INFY,EQ,1505.0,1510.0,1495.0,1502.0,1500.0,1000,1500000,cm_17.zip",
                    "2026-12-17,INE062A01020,SBIN,EQ,801.0,805.0,798.0,802.0,800.0,100,80200,cm_17.zip",
                ]) + "\n",
                encoding="utf-8",
            )
            with (norm / "delivery_prospective.csv").open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(
                    f,
                    fieldnames=[
                        "session_date", "symbol", "series", "traded_qty", "deliverable_qty",
                        "delivery_pct", "source_delivery_pct", "validation_status", "source_file", "source_format",
                    ],
                )
                w.writeheader()
                for r in parsed:
                    w.writerow({
                        "session_date": r.get("session_date"),
                        "symbol": r.get("symbol"),
                        "series": r.get("series"),
                        "traded_qty": r.get("traded_qty"),
                        "deliverable_qty": r.get("deliverable_qty"),
                        "delivery_pct": r.get("delivery_percentage"),
                        "source_delivery_pct": r.get("provenance", {}).get("source_delivery_pct"),
                        "validation_status": r.get("validation_status"),
                        "source_file": r.get("provenance", {}).get("source_file"),
                        "source_format": r.get("provenance", {}).get("source_format"),
                    })

            svc = PublicNseEodService(data_root=root)
            wl = svc.get_watchlist(session_date="2026-12-17", limit=10)
            wrows = {r["symbol"]: r for r in wl["rows"]}
            self.assertEqual(wrows["HDFCBANK"]["availability_status"], "AVAILABLE")
            self.assertEqual(wrows["HDFCBANK"]["delivery_status"], "AVAILABLE")
            self.assertEqual(wrows["HDFCBANK"]["isin"], "INE040A01034")
            self.assertEqual(wrows["HDFCBANK"]["delivery_pct"], 45.0)
            self.assertEqual(wrows["HDFCBANK"]["source_delivery_pct"], 45.0)
            self.assertEqual(wrows["HDFCBANK"]["field_provenance"]["delivery_pct"], PROVENANCE_CALCULATED)
            self.assertEqual(wrows["HDFCBANK"]["field_provenance"]["source_delivery_pct"], PROVENANCE_EXCHANGE_OBSERVED)
            self.assertEqual(wrows["TCS"]["delivery_status"], "AVAILABLE")
            self.assertEqual(wrows["TCS"]["delivery_pct"], 0.0)
            self.assertEqual(wrows["INFY"]["delivery_status"], "UNVERIFIED:INVALID_RECORD")
            self.assertIsNone(wrows["INFY"]["delivery_pct"])
            self.assertEqual(wrows["SBIN"]["delivery_status"], "UNVERIFIED:INVALID_DELIVERABLE_EXCEEDS_TRADED")
            self.assertIsNone(wrows["SBIN"]["delivery_pct"])

    def test_07_watchlist_pagination_completeness_and_2808_scale(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            norm = root / "prospective" / "archive" / "normalized"
            norm.mkdir(parents=True, exist_ok=True)
            (norm / "indices_daily.csv").write_text(
                "date,index_name,open,high,low,close,volume,turnover_cr,source_file\n",
                encoding="utf-8",
            )
            cm_lines = ["date,isin,symbol,series,open,high,low,close,prev_close,volume,turnover,source_file"]
            expected_keys = set()
            for i in range(2808):
                sym = f"SYM{i:04d}"
                isin = f"INE{i:07d}1"
                turnover = float(3000 - i)
                cm_lines.append(f"2026-12-17,{isin},{sym},EQ,100.0,105.0,99.0,102.0,100.0,1000,{turnover},cm_17.zip")
                expected_keys.add((sym, "EQ"))
            (norm / "cm_eq_isin_prospective.csv").write_text("\n".join(cm_lines) + "\n", encoding="utf-8")
            (norm / "delivery_prospective.csv").write_text(
                "session_date,symbol,series,traded_qty,deliverable_qty,delivery_pct,source_delivery_pct,validation_status,source_file,source_format\n",
                encoding="utf-8",
            )

            svc = PublicNseEodService(data_root=root)
            seen_keys = []
            offset = 0
            pages = 0
            while True:
                page = svc.get_watchlist(session_date="2026-12-17", limit=250, offset=offset)
                self.assertEqual(page["status"], "AVAILABLE")
                self.assertEqual(page["total_session_rows"], 2808)
                self.assertEqual(page["matched_rows"], 2808)
                self.assertEqual(page["limit"], 250)
                self.assertEqual(page["offset"], offset)
                self.assertEqual(page["returned_rows"], len(page["rows"]))
                for r in page["rows"]:
                    seen_keys.append((r["symbol"], r["series"]))
                pages += 1
                if not page["has_more"]:
                    self.assertIsNone(page["next_offset"])
                    self.assertEqual(offset, 2750)
                    self.assertEqual(page["returned_rows"], 58)
                    break
                self.assertEqual(page["next_offset"], offset + 250)
                offset = page["next_offset"]

            self.assertEqual(pages, 12)
            self.assertEqual(len(seen_keys), 2808)
            self.assertEqual(len(set(seen_keys)), 2808)
            self.assertEqual(set(seen_keys), expected_keys)

    def test_08_watchlist_pagination_boundaries_and_http_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc_empty = PublicNseEodService(data_root=root)
            empty_res = svc_empty.get_watchlist(session_date="2026-12-17", limit=50, offset=0)
            self.assertEqual(empty_res["status"], "UNAVAILABLE")
            self.assertEqual(empty_res["total_session_rows"], 0)
            self.assertEqual(empty_res["matched_rows"], 0)
            self.assertFalse(empty_res["has_more"])
            self.assertIsNone(empty_res["next_offset"])
            self.assertEqual(empty_res["rows"], [])

            _seed_normalized_archive(root)
            svc = PublicNseEodService(data_root=root)
            p_eq = svc.get_watchlist(session_date="2026-12-17", limit=50, offset=2)
            self.assertEqual(p_eq["rows"], [])
            self.assertEqual(p_eq["returned_rows"], 0)
            self.assertEqual(p_eq["total_session_rows"], 2)
            self.assertEqual(p_eq["matched_rows"], 2)
            self.assertFalse(p_eq["has_more"])
            self.assertIsNone(p_eq["next_offset"])

            p_gt = svc.get_watchlist(session_date="2026-12-17", limit=50, offset=99)
            self.assertEqual(p_gt["rows"], [])
            self.assertFalse(p_gt["has_more"])
            self.assertIsNone(p_gt["next_offset"])

            state_dir = root / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            runtime = TradeLensAppRuntime(
                state_dir=state_dir,
                environ={
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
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
                for bad_off in ("-1", "abc"):
                    conn.request("GET", f"/api/public-eod/watchlist?date=2026-12-17&offset={bad_off}", headers={"Host": "localhost:8000"})
                    r_bad = conn.getresponse()
                    d_bad = json.loads(r_bad.read().decode("utf-8"))
                    self.assertEqual(r_bad.status, 400)
                    self.assertIn("offset", d_bad["error"].lower())

                conn.request("GET", "/api/public-eod/watchlist?date=2026-12-17&limit=0&offset=0", headers={"Host": "localhost:8000"})
                r_min = conn.getresponse()
                d_min = json.loads(r_min.read().decode("utf-8"))
                self.assertEqual(r_min.status, 200)
                self.assertEqual(d_min["limit"], 1)
                self.assertEqual(d_min["returned_rows"], 1)
                self.assertTrue(d_min["has_more"])
                self.assertEqual(d_min["next_offset"], 1)

                conn.request("GET", "/api/public-eod/watchlist?date=2026-12-17&limit=3000&offset=0", headers={"Host": "localhost:8000"})
                r_max = conn.getresponse()
                d_max = json.loads(r_max.read().decode("utf-8"))
                self.assertEqual(r_max.status, 200)
                self.assertEqual(d_max["limit"], 250)
                self.assertEqual(d_max["returned_rows"], 2)
                self.assertFalse(d_max["has_more"])
                self.assertIsNone(d_max["next_offset"])
                conn.close()
            finally:
                server.shutdown()
                server.server_close()

    def test_09_watchlist_pagination_search_and_deterministic_sorting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            norm = root / "prospective" / "archive" / "normalized"
            norm.mkdir(parents=True, exist_ok=True)
            (norm / "indices_daily.csv").write_text(
                "date,index_name,open,high,low,close,volume,turnover_cr,source_file\n",
                encoding="utf-8",
            )
            (norm / "cm_eq_isin_prospective.csv").write_text(
                "\n".join([
                    "date,isin,symbol,series,open,high,low,close,prev_close,volume,turnover,source_file",
                    "2026-12-17,INE001A01001,ZETA,EQ,100,105,99,102,100,1000,5000.0,cm_17.zip",
                    "2026-12-17,INE002A01002,ALPHA,SM,100,105,99,102,100,1000,1000.0,cm_17.zip",
                    "2026-12-17,INE003A01003,ALPHA,EQ,100,105,99,102,100,1000,1000.0,cm_17.zip",
                    "2026-12-17,INE004A01004,ALPHA,BE,100,105,99,102,100,1000,1000.0,cm_17.zip",
                    "2026-12-17,INE005A01005,BETA,EQ,100,105,99,102,100,1000,1000.0,cm_17.zip",
                ]) + "\n",
                encoding="utf-8",
            )
            (norm / "delivery_prospective.csv").write_text(
                "session_date,symbol,series,traded_qty,deliverable_qty,delivery_pct,source_delivery_pct,validation_status,source_file,source_format\n",
                encoding="utf-8",
            )

            svc = PublicNseEodService(data_root=root)
            p1 = svc.get_watchlist(session_date="2026-12-17", limit=2, offset=0)
            p2 = svc.get_watchlist(session_date="2026-12-17", limit=2, offset=2)
            p3 = svc.get_watchlist(session_date="2026-12-17", limit=2, offset=4)
            ordered = [(r["symbol"], r["series"]) for r in (p1["rows"] + p2["rows"] + p3["rows"])]
            self.assertEqual(ordered, [("ZETA", "EQ"), ("ALPHA", "BE"), ("ALPHA", "EQ"), ("ALPHA", "SM"), ("BETA", "EQ")])

            # Repeated request returns identical ordering
            p2_repeat = svc.get_watchlist(session_date="2026-12-17", limit=2, offset=2)
            self.assertEqual([(r["symbol"], r["series"]) for r in p2_repeat["rows"]], [("ALPHA", "EQ"), ("ALPHA", "SM")])

            # Search with and without offset; total_session_rows stays unfiltered
            s_all = svc.get_watchlist(session_date="2026-12-17", search="ALPHA", limit=50, offset=0)
            self.assertEqual(s_all["total_session_rows"], 5)
            self.assertEqual(s_all["matched_rows"], 3)
            self.assertFalse(s_all["has_more"])

            s_off = svc.get_watchlist(session_date="2026-12-17", search="ALPHA", limit=2, offset=1)
            self.assertEqual(s_off["total_session_rows"], 5)
            self.assertEqual(s_off["matched_rows"], 3)
            self.assertEqual([(r["symbol"], r["series"]) for r in s_off["rows"]], [("ALPHA", "EQ"), ("ALPHA", "SM")])
            self.assertFalse(s_off["has_more"])

            s_none = svc.get_watchlist(session_date="2026-12-17", search="NONEXISTENT", limit=50, offset=0)
            self.assertEqual(s_none["total_session_rows"], 5)
            self.assertEqual(s_none["matched_rows"], 0)
            self.assertEqual(s_none["rows"], [])
            self.assertFalse(s_none["has_more"])

            html = Path(__file__).resolve().parents[2].joinpath("frontend", "index.html").read_text(encoding="utf-8")
            for marker in ("publicEodPrevBtn", "publicEodNextBtn", "publicEodPaginationInfo", "matched_rows"):
                self.assertIn(marker, html)


if __name__ == "__main__":
    unittest.main()
