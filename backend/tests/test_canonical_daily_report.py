import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from backend.app.runtime.canonical_daily_report import (
    CONFIDENCE_INTERVAL_DISCLOSURE,
    REPORT_SCHEMA_VERSION,
    RESEARCH_ONLY_DISCLOSURE,
    build_canonical_daily_report,
    render_canonical_markdown,
    render_canonical_pdf,
)
from backend.app.runtime.research_exports import ResearchExportService


FROZEN_HASH = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


class TestCanonicalDailyReport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.archive_dir = self.root / "archive_500"
        self.paper_dir = self.root / "paper_final"
        self.prosp_sessions = self.root / "prosp_sessions"
        self.prosp_archive = self.root / "prosp_archive"
        self.state_dir = self.root / "state"
        for p in (
            self.archive_dir / "normalized",
            self.archive_dir / "benchmark",
            self.archive_dir / "raw" / "indices",
            self.archive_dir / "raw" / "cm",
            self.paper_dir,
            self.prosp_sessions / "2026-12-15",
            self.prosp_archive / "normalized",
            self.state_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)

        self.frozen_cfg = self.root / "frozen_c_baseline_uptrend.json"
        self.frozen_cfg.write_text(
            json.dumps({
                "strategy_id": "C_Baseline_Uptrend",
                "version": "1.0.0-frozen",
                "initial_capital_inr": 1000000.0,
            }),
            encoding="utf-8",
        )
        self.frozen_hash = hashlib.sha256(self.frozen_cfg.read_bytes()).hexdigest()
        self.val_report = self.root / "validation_report.md"
        self.val_report.write_text("# Validation Report\nStatus: PASSED\n", encoding="utf-8")

        self.wf_json = self.archive_dir / "benchmark" / "walk_forward_results.json"
        self.wf_json.write_text(
            json.dumps({
                "sessions_total": 502,
                "warmup": {
                    "start_date": "2024-12-02",
                    "end_date": "2025-02-27",
                    "sessions": 62,
                },
                "continuous_oos": {
                    "C_Baseline_Uptrend": {
                        "start_date": "2025-02-28",
                        "end_date": "2026-12-14",
                        "sessions": 440,
                        "closed_trades": 281,
                        "win_rate_pct": 41.28,
                        "profit_factor": 1.213,
                        "portfolio_return_pct": 10.649,
                        "portfolio_max_drawdown_pct": 8.253,
                    }
                },
                "cost_sensitivity": {
                    "C_Baseline_Uptrend": {
                        "10bps": {"portfolio_return_pct": 10.649},
                        "20bps": {"portfolio_return_pct": 7.58},
                        "30bps": {"portfolio_return_pct": 4.6},
                        "50bps": {"portfolio_return_pct": -1.13},
                    }
                },
                "bootstrap_95pct_ci": {
                    "C_Baseline_Uptrend": {
                        "total_return_pct_ci": [-11.58, 42.64],
                        "method": "10-day circular block bootstrap",
                        "iterations": 2000,
                    }
                },
            }),
            encoding="utf-8",
        )

        # Indices CSV with 2026-12-14 and 2026-12-15
        self.indices_csv = self.prosp_archive / "normalized" / "indices_daily.csv"
        self.indices_csv.write_text(
            "date,index_name,open,high,low,close\n"
            "2026-12-14,Nifty 50,25900.0,25980.0,25880.0,25931.5\n"
            "2026-12-15,Nifty 50,26017.2,26050.2,25815.25,25900.6\n",
            encoding="utf-8",
        )
        self.cm_csv = self.prosp_archive / "normalized" / "cm_eq_isin_502.csv"
        self.cm_csv.write_text(
            "date,isin,symbol,close\n"
            "2026-12-15,INE018A01030,LT,3890.0\n",
            encoding="utf-8",
        )

        # 2026-12-14 historical report (must remain untouched)
        self.report_14 = self.paper_dir / "daily_paper_report_2026-12-14.md"
        self.report_14_text = "# Original 2026-12-14 Report\nPreserved verbatim.\n"
        self.report_14.write_text(self.report_14_text, encoding="utf-8")

        # 2026-12-15 prospective raw EOD files + HTTP 404 F&O
        idx15 = self.prosp_sessions / "2026-12-15" / "ind_close_all_15122026.csv"
        cm15 = self.prosp_sessions / "2026-12-15" / "BhavCopy_NSE_CM_0_0_0_20261215_F_0000.csv.zip"
        idx15.write_bytes(b"index,close\nNifty 50,25900.6\n")
        cm15.write_bytes(b"PK\x03\x04cm-15")
        self.idx15_sha = hashlib.sha256(idx15.read_bytes()).hexdigest()
        self.cm15_sha = hashlib.sha256(cm15.read_bytes()).hexdigest()

        manifest = {
            "sessions": [
                {
                    "date": "2026-12-15",
                    "datasets": {
                        "nse_indices": {
                            "status": "DOWNLOADED",
                            "file": str(idx15),
                            "sha256": self.idx15_sha,
                            "url": "https://nsearchives.nseindia.com/content/indices/ind_close_all_15122026.csv",
                            "retrieved_at": "2026-12-15T12:00:00+00:00",
                        },
                        "nse_cm": {
                            "status": "DOWNLOADED",
                            "file": str(cm15),
                            "sha256": self.cm15_sha,
                            "url": "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20261215_F_0000.csv.zip",
                            "retrieved_at": "2026-12-15T12:00:01+00:00",
                        },
                        "nse_fo": {
                            "status": "UNAVAILABLE",
                            "http_status": 404,
                            "url": "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20261215_F_0000.csv.zip",
                        },
                    },
                }
            ]
        }
        (self.prosp_sessions / "2026-12-15" / "dataset_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        self.ledger_entry_15 = {
            "session_date": "2026-12-15",
            "strategy_id": "C_Baseline_Uptrend",
            "strategy_version": "1.0.0-frozen",
            "strategy_hash": FROZEN_HASH,
            "market_regime": "SIDEWAYS",
            "trade_decision": "NO TRADE",
            "raw_breakout_signals_count": 5,
            "accepted_signals_count": 0,
            "rejected_by_regime_count": 5,
            "accepted_signals": [],
            "rejected_regime_signals": [
                {"symbol": "LT", "isin": "INE018A01030", "signal_date": "2026-12-15", "close": 3890.0, "breakout_level": 3850.0, "regime": "SIDEWAYS", "rejected_reason": "REGIME_SIDEWAYS"},
                {"symbol": "LAURUSLABS", "isin": "INE947Q01028", "signal_date": "2026-12-15", "close": 590.0, "breakout_level": 580.0, "regime": "SIDEWAYS", "rejected_reason": "REGIME_SIDEWAYS"},
                {"symbol": "EICHERMOT", "isin": "INE066A01021", "signal_date": "2026-12-15", "close": 4950.0, "breakout_level": 4900.0, "regime": "SIDEWAYS", "rejected_reason": "REGIME_SIDEWAYS"},
                {"symbol": "APOLLOHOSP", "isin": "INE437A01024", "signal_date": "2026-12-15", "close": 7150.0, "breakout_level": 7100.0, "regime": "SIDEWAYS", "rejected_reason": "REGIME_SIDEWAYS"},
                {"symbol": "SUNPHARMA", "isin": "INE044A01036", "signal_date": "2026-12-15", "close": 1820.0, "breakout_level": 1800.0, "regime": "SIDEWAYS", "rejected_reason": "REGIME_SIDEWAYS"},
            ],
            "universe_reconciliation": {
                "total_valid_eq_isins": 2840,
                "excluded_insufficient_history": 135,
                "excluded_ca_suspended": 0,
                "eligible_18_of_20_isins": 2705,
                "selected_isins_scanned": 100,
            },
            "portfolio_10bps": {
                "equity_inr": 1000000.0,
                "cash_inr": 1000000.0,
                "realized_pnl_today_inr": 0.0,
                "unrealized_pnl_inr": 0.0,
                "exposure_pct": 0.0,
            },
            "open_positions": [],
            "closed_today": [],
            "ca_flagged_positions": [],
        }
        (self.paper_dir / "paper_signals_ledger.jsonl").write_text(
            json.dumps({"session_date": "2026-12-14", "strategy_hash": FROZEN_HASH, "market_regime": "SIDEWAYS", "trade_decision": "NO TRADE"}) + "\n"
            + json.dumps(self.ledger_entry_15) + "\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _service(self) -> ResearchExportService:
        return ResearchExportService(
            repo_root=self.root,
            archive_dir=self.archive_dir,
            paper_dir=self.paper_dir,
            frozen_config_path=self.frozen_cfg,
            audit_log_path=self.state_dir / "audit.jsonl",
            prospective_sessions_dir=self.prosp_sessions,
            prospective_archive_dir=self.prosp_archive,
        )

    def test_01_all_9_sections_and_2026_12_15_content(self) -> None:
        rep = build_canonical_daily_report(
            session_date="2026-12-15",
            ledger_entry=self.ledger_entry_15,
            manifest_session=json.loads((self.prosp_sessions / "2026-12-15" / "dataset_manifest.json").read_text())["sessions"][0],
            indices_csv=self.indices_csv,
            cm_isin_csv=self.cm_csv,
            frozen_config_path=self.frozen_cfg,
            validation_report_path=self.val_report,
            walk_forward_json_path=self.wf_json,
            report_version="2.0.0-revised",
        )
        md = render_canonical_markdown(rep)

        for sec in ["## A.", "## B.", "## C.", "## D.", "## E.", "## F.", "## G.", "## H.", "## I."]:
            self.assertIn(sec, md)

        self.assertIn(self.frozen_hash, md)
        self.assertIn(f"v{REPORT_SCHEMA_VERSION}", md)
        self.assertIn("26017.2", md)
        self.assertIn("25900.6", md)
        self.assertIn("NO TRADE", md)
        for sym in ["LT", "LAURUSLABS", "EICHERMOT", "APOLLOHOSP", "SUNPHARMA"]:
            self.assertIn(sym, md)
        self.assertIn("REJECTED — REGIME_SIDEWAYS", md)
        self.assertIn("Initial / Reference Paper Equity", md)
        self.assertIn("INR 1,000,000.00", md)
        self.assertIn("Separate Historical Backtest — Not Prospective Paper Performance", md)
        self.assertIn("`502` sessions", md)
        self.assertIn("Warm-up `2024-12-02`..`2025-02-27`", md)
        self.assertIn("OOS `2025-02-28`..`2026-12-14`, `440` OOS sessions", md)
        self.assertIn("Max Drawdown:** `8.253%`", md)
        self.assertIn("[-11.58%, +42.64%] (10-day circular block bootstrap, n=2000)", md)
        self.assertNotIn("`None` sessions", md)
        self.assertNotIn("`None%`", md)
        self.assertIn(CONFIDENCE_INTERVAL_DISCLOSURE, md)
        self.assertIn(RESEARCH_ONLY_DISCLOSURE, md)
        self.assertIn("UNAVAILABLE — HTTP 404", md)
        # Zero internal filesystem paths leaked
        self.assertNotIn(str(self.root), md)
        self.assertNotIn("/Users/", md)
        self.assertNotIn("/tmp/", md)

    def test_02_missing_data_explicit_unavailable(self) -> None:
        rep = build_canonical_daily_report(
            session_date="2026-12-20",
            ledger_entry={"session_date": "2026-12-20", "strategy_hash": FROZEN_HASH},
            manifest_session=None,
            indices_csv=self.root / "nonexistent_indices.csv",
            cm_isin_csv=self.root / "nonexistent_cm.csv",
            frozen_config_path=self.frozen_cfg,
            validation_report_path=self.val_report,
            walk_forward_json_path=self.root / "nonexistent_wf.json",
        )
        md = render_canonical_markdown(rep)
        self.assertIn("UNAVAILABLE", md)
        self.assertEqual(rep["market_overview"]["available"], False)
        self.assertEqual(rep["historical_benchmark"]["available"], False)

    def test_03_pdf_zip_eod_copy_and_idempotency(self) -> None:
        svc = self._service()

        md_bytes_1, _, md_name = svc.export_daily_report("2026-12-15", "md")
        md_bytes_2, _, _ = svc.export_daily_report("2026-12-15", "md")
        self.assertEqual(md_name, "tradelens_daily_report_2026-12-15.md")
        # Idempotent except timestamp line
        strip_ts = lambda b: "\n".join(ln for ln in b.decode("utf-8").splitlines() if "Generation Timestamp" not in ln)
        self.assertEqual(strip_ts(md_bytes_1), strip_ts(md_bytes_2))

        pdf_bytes, ctype, pdf_name = svc.export_daily_report("2026-12-15", "pdf")
        self.assertEqual(ctype, "application/pdf")
        self.assertEqual(pdf_name, "tradelens_daily_report_2026-12-15.pdf")
        self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf_bytes.rstrip().endswith(b"%%EOF"))
        self.assertIn(b"TRADELENS-DAILY-2026-12-15", pdf_bytes)
        self.assertIn(b"Page 1 of ", pdf_bytes)

        # Shareable report uses identical canonical report & returns MD for Copy/Preview
        sh_pdf, _, _, sh_md = svc.export_shareable_report("2026-12-15")
        self.assertIn(b"TRADELENS-DAILY-2026-12-15", sh_pdf)
        self.assertIn("## I. Methodology and Disclosures", sh_md)

        # Research ZIP includes both .md and .pdf + manifest hashes
        pkg_bytes, _, _ = svc.export_research_package("2026-12-15")
        with zipfile.ZipFile(io.BytesIO(pkg_bytes)) as zf:
            names = zf.namelist()
            self.assertIn("daily_paper_report_2026-12-15.md", names)
            self.assertIn("daily_paper_report_2026-12-15.pdf", names)
            self.assertIn("export_manifest.json", names)
            em = json.loads(zf.read("export_manifest.json"))
            for inc in em["included"]:
                self.assertEqual(hashlib.sha256(zf.read(inc["file"])).hexdigest(), inc["sha256"])

        # Complete EOD + Research ZIP
        eod_all_bytes, _, _ = svc.export_eod_package("2026-12-15", include_reports=True)
        with zipfile.ZipFile(io.BytesIO(eod_all_bytes)) as zf:
            names = zf.namelist()
            self.assertIn("eod/ind_close_all_15122026.csv", names)
            self.assertIn("eod/BhavCopy_NSE_CM_0_0_0_20261215_F_0000.csv.zip", names)
            self.assertIn("research/tradelens_research_package_2026-12-15.zip", names)
            with zipfile.ZipFile(io.BytesIO(zf.read("research/tradelens_research_package_2026-12-15.zip"))) as rzf:
                rnames = rzf.namelist()
                self.assertIn("daily_paper_report_2026-12-15.md", rnames)
                self.assertIn("daily_paper_report_2026-12-15.pdf", rnames)

        # 2026-12-14 historical report preserved verbatim
        self.assertEqual(self.report_14.read_text(encoding="utf-8"), self.report_14_text)

    def test_04_pdf_emdash_transliteration_and_dynamic_bootstrap_ci(self) -> None:
        svc = self._service()
        md_bytes, _, _ = svc.export_daily_report("2026-12-15", "md")
        pdf_bytes, _, _ = svc.export_daily_report("2026-12-15", "pdf")
        sh_pdf, _, _, sh_md = svc.export_shareable_report("2026-12-15")
        pkg_bytes, _, _ = svc.export_research_package("2026-12-15")

        # 1. Em-dash rendered cleanly as '--' in PDF, never '?'
        self.assertIn(b"TradeLens AI -- Daily Research Report", pdf_bytes)
        self.assertIn(b"UNAVAILABLE -- HTTP 404", pdf_bytes)
        self.assertIn(b"REJECTED --", pdf_bytes)
        self.assertNotIn(b"REJECTED ?", pdf_bytes)
        self.assertNotIn(b"UNAVAILABLE ?", pdf_bytes)
        self.assertNotIn(b"Backtest ?", pdf_bytes)

        # 2. Preview, MD, PDF, Shareable PDF, and ZIP derive from the same canonical report data
        strip_ts = lambda text: "\n".join(
            ln for ln in text.splitlines() if "Generation Timestamp" not in ln
        )
        self.assertEqual(strip_ts(md_bytes.decode("utf-8")), strip_ts(sh_md))
        with zipfile.ZipFile(io.BytesIO(pkg_bytes)) as zf:
            zip_md = zf.read("daily_paper_report_2026-12-15.md").decode("utf-8")
            zip_pdf = zf.read("daily_paper_report_2026-12-15.pdf")
        self.assertEqual(strip_ts(md_bytes.decode("utf-8")), strip_ts(zip_md))
        self.assertIn(b"UNAVAILABLE -- HTTP 404", sh_pdf)
        self.assertIn(b"UNAVAILABLE -- HTTP 404", zip_pdf)

        # 3. Block-bootstrap CI must load dynamically from benchmark JSON, not be hardcoded
        wf_data = json.loads(self.wf_json.read_text(encoding="utf-8"))
        wf_data["bootstrap_95pct_ci"]["C_Baseline_Uptrend"] = {
            "total_return_pct_ci": [-4.25, 19.80],
            "method": "custom-test-bootstrap",
            "iterations": 500,
        }
        self.wf_json.write_text(json.dumps(wf_data), encoding="utf-8")
        md_dyn, _, _ = svc.export_daily_report("2026-12-15", "md")
        md_dyn_txt = md_dyn.decode("utf-8")
        self.assertIn("[-4.25%, +19.80%] (custom-test-bootstrap, n=500)", md_dyn_txt)
        self.assertNotIn("-11.58%", md_dyn_txt)

        # 4. Missing bootstrap CI must render as UNAVAILABLE, never fabricated
        wf_data.pop("bootstrap_95pct_ci", None)
        self.wf_json.write_text(json.dumps(wf_data), encoding="utf-8")
        md_miss_ci, _, _ = svc.export_daily_report("2026-12-15", "md")
        md_miss_txt = md_miss_ci.decode("utf-8")
        self.assertIn("- **Block-Bootstrap 95% CI:** `UNAVAILABLE`", md_miss_txt)
        self.assertNotIn("-11.58%", md_miss_txt)


if __name__ == "__main__":
    unittest.main()
