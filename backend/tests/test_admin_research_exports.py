"""Tests for Admin-Only Research & NSE EOD Export Center."""

import hashlib
import http.client
import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from backend.app.main import ThreadingTradeLensServer, TradeLensAppRuntime, make_api_handler
from backend.app.runtime.research_exports import ResearchExportService
from backend.app.runtime.security import (
    HOME_OWNER_ONLY_ENDPOINTS,
    DeviceKeyCrypto,
)


def _http_call(port: int, path: str, method: str = "GET", headers: dict | None = None, body: bytes | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = {"Host": "localhost:8000"}
    if headers:
        hdrs.update(headers)
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    res_hdrs = {k: v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, res_hdrs, data


class TestAdminResearchExports(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_dir = self.root / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir = self.root / "archive"
        self.paper_dir = self.root / "paper"
        (self.archive_dir / "raw/indices").mkdir(parents=True, exist_ok=True)
        (self.archive_dir / "raw/cm").mkdir(parents=True, exist_ok=True)
        (self.archive_dir / "normalized").mkdir(parents=True, exist_ok=True)
        (self.archive_dir / "benchmark").mkdir(parents=True, exist_ok=True)
        self.paper_dir.mkdir(parents=True, exist_ok=True)

        # Create synthetic original NSE source files
        self.idx_bytes = b"Index Name,Index Date,Closing Index Value\nNifty 50,14-12-2026,25931.5\n"
        self.cm_bytes = b"PK\x03\x04dummy-cm-zip-bytes"
        idx_path = self.archive_dir / "raw/indices/ind_close_all_14122026.csv"
        cm_path = self.archive_dir / "raw/cm/BhavCopy_NSE_CM_0_0_0_20261214_F_0000.csv.zip"
        idx_path.write_bytes(self.idx_bytes)
        cm_path.write_bytes(self.cm_bytes)
        (self.archive_dir / "normalized/indices_daily.csv").write_text("date,index_name,close\n2026-12-14,Nifty 50,25931.5\n")
        (self.archive_dir / "benchmark/cm_eq_isin_502.csv").write_text("date,isin,symbol,close\n2026-12-14,INE002A01018,RELIANCE,1283.7\n")

        manifest = {
            "sessions": [{
                "date": "2026-12-14",
                "datasets": {
                    "nse_indices": {
                        "status": "DOWNLOADED",
                        "file": str(idx_path),
                        "sha256": hashlib.sha256(self.idx_bytes).hexdigest(),
                        "url": "https://nsearchives.nseindia.com/content/indices/ind_close_all_14122026.csv",
                        "retrieved_at": "2026-12-15T07:00:00+00:00",
                    },
                    "nse_cm": {
                        "status": "DOWNLOADED",
                        "file": str(cm_path),
                        "sha256": hashlib.sha256(self.cm_bytes).hexdigest(),
                        "url": "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20261214_F_0000.csv.zip",
                        "retrieved_at": "2026-12-15T07:00:01+00:00",
                    },
                },
            }]
        }
        (self.archive_dir / "dataset_manifest.json").write_text(json.dumps(manifest))

        # Create paper report & ledger for 2026-12-14
        (self.paper_dir / "daily_paper_report_2026-12-14.md").write_text("# Prospective EOD Paper Report — 2026-12-14\nDecision: NO TRADE\n")
        ledger_entry = {
            "session_date": "2026-12-14",
            "strategy_id": "C_Baseline_Uptrend",
            "strategy_version": "1.0.0-frozen",
            "strategy_hash": "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e",
            "market_regime": "SIDEWAYS",
            "trade_decision": "NO TRADE",
            "raw_breakout_signals_count": 4,
            "accepted_signals_count": 0,
            "rejected_by_regime_count": 4,
            "accepted_signals": [],
            "rejected_regime_signals": [{"symbol": "COFORGE", "rejected_reason": "REGIME_SIDEWAYS"}],
            "universe_reconciliation": {"eligible_18_of_20_isins": 2701, "selected_isins_scanned": 100},
            "portfolio_10bps": {"equity_inr": 1000000.0},
            "open_positions": [],
        }
        (self.paper_dir / "paper_signals_ledger.jsonl").write_text(json.dumps(ledger_entry) + "\n")

        self.owner_secret = "OwnerTestSecret!987654"
        self.runtime = TradeLensAppRuntime(
            state_dir=self.state_dir,
            environ={
                "TRADELENS_OWNER_SECRET": self.owner_secret,
                "TRADELENS_STATE_HMAC_SECRET": "HmacTestSecret!1234567890abcdef",
                "TRADELENS_REMOTE_MODE": "0",
                "TRADELENS_REQUIRE_LOCAL_AUTH": "1",
            },
            allow_sample_fallback=True,
        )
        self.runtime.research_exports = ResearchExportService(
            repo_root=self.runtime.research_exports.repo_root,
            archive_dir=self.archive_dir,
            paper_dir=self.paper_dir,
            audit_log_path=self.state_dir / "research_export_audit.jsonl",
            prospective_sessions_dir=self.root / "prospective_sessions",
            prospective_archive_dir=self.root / "prospective_archive",
        )
        self.server = ThreadingTradeLensServer(("127.0.0.1", 0), make_api_handler(self.runtime))
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_01_admin_endpoints_in_home_owner_only(self) -> None:
        for ep in (
            "/api/admin/research/status",
            "/api/admin/research/daily-report",
            "/api/admin/research/package",
            "/api/admin/research/shareable-report",
            "/api/admin/eod/history",
            "/api/admin/eod/file",
            "/api/admin/eod/package",
        ):
            self.assertIn(ep, HOME_OWNER_ONLY_ENDPOINTS)

    def test_02_missing_auth_and_remote_workstation_rejected(self) -> None:
        # Missing owner secret on loopback -> 401
        st1, _, _ = _http_call(self.port, "/api/admin/research/status")
        self.assertEqual(st1, 401)

        # Remote workstation (even with valid bearer token) -> 403 HOME_OWNER_ONLY_OPERATION
        from backend.app.runtime.security import RemoteAccessManager
        rem_mgr = RemoteAccessManager(
            state_path=self.state_dir / "rem_auth.json",
            owner_secret=self.owner_secret,
            state_hmac_secret="HmacTestSecret!1234567890abcdef",
            allowed_peer_ips=["100.64.0.10"],
            remote_mode_enabled=True,
        )
        dec = rem_mgr.authorize_request(
            path="/api/admin/research/status",
            method="GET",
            client_ip="100.64.0.10",
            headers={"Host": "100.94.158.50:8000", "Authorization": "Bearer remote-workstation-token", "X-TradeLens-Owner-Secret": self.owner_secret},
        )
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.status_code, 403)
        self.assertEqual(dec.reason_code, "HOME_OWNER_ONLY_OPERATION")

    def test_03_authorized_exports_sha256_pdf_zip_and_audit(self) -> None:
        hdrs = {"X-TradeLens-Owner-Secret": self.owner_secret}

        # Status
        st, _, raw = _http_call(self.port, "/api/admin/research/status", headers=hdrs)
        self.assertEqual(st, 200)
        status_json = json.loads(raw)
        self.assertEqual(status_json["eod_status"], "EOD_VALIDATED")
        self.assertEqual(status_json["analysis_status"], "ANALYSIS_GENERATED")

        # Original EOD file byte-for-byte SHA-256 preservation
        st_f, _, raw_idx = _http_call(self.port, "/api/admin/eod/file?date=2026-12-14&kind=index_csv", headers=hdrs)
        self.assertEqual(st_f, 200)
        self.assertEqual(hashlib.sha256(raw_idx).hexdigest(), hashlib.sha256(self.idx_bytes).hexdigest())

        # PDF Daily Report & Shareable Report
        st_pdf, _, pdf_bytes = _http_call(self.port, "/api/admin/research/daily-report?date=2026-12-14&format=pdf", headers=hdrs)
        self.assertEqual(st_pdf, 200)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))
        self.assertIn(b"TRADELENS-DAILY-2026-12-14", pdf_bytes)
        self.assertTrue(pdf_bytes.rstrip().endswith(b"%%EOF"))

        st_sh, _, sh_pdf = _http_call(self.port, "/api/admin/research/shareable-report?date=2026-12-14", method="POST", headers=hdrs, body=b"{}")
        self.assertEqual(st_sh, 200)
        self.assertIn(b"TRADELENS-DAILY-2026-12-14", sh_pdf)

        # Research Package ZIP & manifest hashes
        st_pkg, _, pkg_bytes = _http_call(self.port, "/api/admin/research/package?date=2026-12-14", headers=hdrs)
        self.assertEqual(st_pkg, 200)
        with zipfile.ZipFile(io.BytesIO(pkg_bytes)) as zf:
            names = zf.namelist()
            self.assertIn("export_manifest.json", names)
            em = json.loads(zf.read("export_manifest.json"))
            self.assertEqual(em["data_through_date"], "2026-12-14")
            for inc in em["included"]:
                self.assertEqual(hashlib.sha256(zf.read(inc["file"])).hexdigest(), inc["sha256"])

        # Path traversal & missing data checks
        st_trav, _, _ = _http_call(self.port, "/api/admin/eod/file?date=../../etc&kind=index_csv", headers=hdrs)
        self.assertEqual(st_trav, 400)
        st_miss, _, _ = _http_call(self.port, "/api/admin/research/daily-report?date=2026-12-15&format=md", headers=hdrs)
        self.assertEqual(st_miss, 404)

        # Audit log populated without owner secret
        audit_text = (self.state_dir / "research_export_audit.jsonl").read_text()
        self.assertIn("SUCCESS", audit_text)
        self.assertIn("ERROR", audit_text)
        self.assertNotIn(self.owner_secret, audit_text)

        # Existing dashboard HTML still served
        st_html, _, html = _http_call(self.port, "/index.html")
        self.assertEqual(st_html, 200)
        self.assertIn(b"adminResearchExportsPanel", html)

        # Daily EOD + Research combined ZIP
        st_ep, _, ep_bytes = _http_call(self.port, "/api/admin/eod/package?date=2026-12-14&include_reports=1", headers=hdrs)
        self.assertEqual(st_ep, 200)
        with zipfile.ZipFile(io.BytesIO(ep_bytes)) as zf:
            self.assertIn("package_manifest.json", zf.namelist())
            pm = json.loads(zf.read("package_manifest.json"))
            self.assertTrue(pm["include_reports"])

    def test_04_missing_eod_and_missing_analysis_reported_accurately(self) -> None:
        empty_svc = ResearchExportService(
            repo_root=self.runtime.research_exports.repo_root,
            archive_dir=self.root / "empty_arch",
            paper_dir=self.root / "empty_paper",
            audit_log_path=self.state_dir / "empty_audit.jsonl",
            prospective_sessions_dir=self.root / "empty_ps",
            prospective_archive_dir=self.root / "empty_pa",
        )
        st = empty_svc.get_research_status()
        self.assertEqual(st["eod_status"], "EOD_INCOMPLETE_OR_UNAVAILABLE")
        self.assertEqual(st["analysis_status"], "ANALYSIS_NOT_YET_GENERATED")

    def test_05_persistent_data_root_env_override_and_no_tmp_fallback(self) -> None:
        default_svc = ResearchExportService(
            repo_root=self.runtime.research_exports.repo_root,
            environ={},
        )
        self.assertNotIn("/tmp", str(default_svc.archive_dir))
        self.assertNotIn("/tmp", str(default_svc.paper_dir))
        self.assertIn("Library/Application Support/TradeLens AI/research", str(default_svc.data_root))

        custom_root = self.root / "custom_persistent_research"
        svc = ResearchExportService(
            repo_root=self.runtime.research_exports.repo_root,
            environ={"TRADELENS_RESEARCH_DATA_ROOT": str(custom_root)},
        )
        self.assertEqual(svc.archive_dir, custom_root / "archive_502")
        self.assertEqual(svc.paper_dir, custom_root / "prospective" / "paper_tracking_final")
        self.assertEqual(svc.prospective_sessions_dir, custom_root / "prospective" / "sessions")
        self.assertEqual(svc.prospective_archive_dir, custom_root / "prospective" / "archive")

        # Relocated legacy /tmp manifest path resolves strictly inside persistent root
        (svc.archive_dir / "raw/indices").mkdir(parents=True, exist_ok=True)
        (svc.archive_dir / "raw/cm").mkdir(parents=True, exist_ok=True)
        (svc.archive_dir / "normalized").mkdir(parents=True, exist_ok=True)
        (svc.archive_dir / "benchmark").mkdir(parents=True, exist_ok=True)
        (svc.archive_dir / "raw/indices/ind_close_all_14122026.csv").write_bytes(self.idx_bytes)
        (svc.archive_dir / "raw/cm/BhavCopy_NSE_CM_0_0_0_20261214_F_0000.csv.zip").write_bytes(self.cm_bytes)
        (svc.archive_dir / "normalized/indices_daily.csv").write_text("date,index_name,close\n2026-12-14,Nifty 50,25931.5\n")
        (svc.archive_dir / "benchmark/cm_eq_isin_502.csv").write_text("date,isin,symbol,close\n2026-12-14,INE002A01018,RELIANCE,1283.7\n")
        legacy_manifest = {
            "sessions": [{
                "date": "2026-12-14",
                "datasets": {
                    "nse_indices": {
                        "status": "DOWNLOADED",
                        "file": "/tmp/tradelens_public_data/daily_research_500_sessions/raw/indices/ind_close_all_14122026.csv",
                        "sha256": hashlib.sha256(self.idx_bytes).hexdigest(),
                    },
                    "nse_cm": {
                        "status": "DOWNLOADED",
                        "file": "/tmp/tradelens_public_data/daily_research_500_sessions/raw/cm/BhavCopy_NSE_CM_0_0_0_20261214_F_0000.csv.zip",
                        "sha256": hashlib.sha256(self.cm_bytes).hexdigest(),
                    },
                },
            }]
        }
        (svc.archive_dir / "dataset_manifest.json").write_text(json.dumps(legacy_manifest))
        st = svc.get_research_status()
        self.assertEqual(st["eod_status"], "EOD_VALIDATED")
        data, _, fname = svc.export_eod_file("2026-12-14", "index_csv")
        self.assertEqual(fname, "ind_close_all_14122026.csv")
        self.assertEqual(data, self.idx_bytes)

    def _build_prospective_service(self, tmp_root: Path, *, with_hist: bool = False) -> ResearchExportService:
        svc = ResearchExportService(
            repo_root=self.runtime.research_exports.repo_root,
            environ={"TRADELENS_RESEARCH_DATA_ROOT": str(tmp_root)},
        )
        if with_hist:
            (svc.archive_dir / "normalized").mkdir(parents=True, exist_ok=True)
            (svc.archive_dir / "benchmark").mkdir(parents=True, exist_ok=True)
            (svc.archive_dir / "normalized/indices_daily.csv").write_text("date,index_name,close\n2026-12-14,Nifty 50,25931.5\n")
            (svc.archive_dir / "benchmark/cm_eq_isin_502.csv").write_text("date,isin,symbol,close\n2026-12-14,INE002A01018,RELIANCE,1283.7\n")
            (svc.archive_dir / "dataset_manifest.json").write_text(json.dumps({"sessions": []}))

        sess_dir = svc.prospective_sessions_dir / "2026-12-17"
        sess_dir.mkdir(parents=True, exist_ok=True)
        idx_p = sess_dir / "ind_close_all_17122026.csv"
        cm_p = sess_dir / "BhavCopy_NSE_CM_0_0_0_20261217_F_0000.csv.zip"
        deliv_p = sess_dir / "sec_bhavdata_full_17122026.csv"
        idx_p.write_bytes(self.idx_bytes)
        cm_p.write_bytes(self.cm_bytes)
        deliv_p.write_text("SYMBOL,SERIES,DATE1,TTL_TRD_QNTY,DELIV_QTY,DELIV_PER\nRELIANCE,EQ,17-Dec-2026,100,50,50.0\n")

        manifest = {
            "sessions": [{
                "date": "2026-12-17",
                "datasets": {
                    "nse_indices": {"status": "COPIED_PILOT", "file": str(idx_p), "sha256": hashlib.sha256(self.idx_bytes).hexdigest()},
                    "nse_cm": {"status": "COPIED_PILOT", "file": str(cm_p), "sha256": hashlib.sha256(self.cm_bytes).hexdigest()},
                    "nse_delivery": {"status": "COPIED_PILOT", "file": str(deliv_p), "sha256": hashlib.sha256(deliv_p.read_bytes()).hexdigest()},
                },
            }]
        }
        (sess_dir / "dataset_manifest.json").write_text(json.dumps(manifest))

        norm_dir = svc.prospective_archive_dir / "normalized"
        norm_dir.mkdir(parents=True, exist_ok=True)
        (norm_dir / "indices_daily.csv").write_text("date,index_name,close\n2026-12-17,Nifty 50,25931.5\n")
        (norm_dir / "cm_eq_isin_prospective.csv").write_text("date,isin,symbol,close\n2026-12-17,INE002A01018,RELIANCE,1283.7\n")
        (norm_dir / "delivery_prospective.csv").write_text("session_date,symbol,series,traded_qty,deliverable_qty\n2026-12-17,RELIANCE,EQ,100,50\n")
        return svc

    def test_prospective_pilot_valid_without_historical_502_archive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            svc = self._build_prospective_service(Path(td), with_hist=False)
            st = svc.get_research_status()
            self.assertFalse(st["historical_archive_available"])
            self.assertEqual(st["prospective_eod_status"], "EOD_VALIDATED")
            self.assertEqual(st["latest_prospective_eod_through"], "2026-12-17")
            self.assertEqual(st["prospective_normalization_status"], "VALIDATED")
            self.assertEqual(st["eod_status"], "EOD_VALIDATED")
            self.assertEqual(st["fo_oi_unit_status"], "UNAVAILABLE_UNVERIFIED_UNITS")
            self.assertEqual(st["analysis_status"], "ANALYSIS_NOT_YET_GENERATED")

            # Historical + prospective both available
            svc_both = self._build_prospective_service(Path(td) / "both", with_hist=True)
            st_both = svc_both.get_research_status()
            self.assertTrue(st_both["historical_archive_available"])
            self.assertEqual(st_both["prospective_eod_status"], "EOD_VALIDATED")

    def test_prospective_validation_blocks_missing_norm_bad_hash_or_missing_source(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Raw present, normalized absent -> EOD_INCOMPLETE_OR_UNAVAILABLE
            svc = self._build_prospective_service(Path(td) / "no_norm")
            (svc.prospective_archive_dir / "normalized/cm_eq_isin_prospective.csv").unlink()
            st = svc.get_research_status()
            self.assertEqual(st["prospective_eod_status"], "EOD_INCOMPLETE_OR_UNAVAILABLE")
            self.assertEqual(st["eod_status"], "EOD_INCOMPLETE_OR_UNAVAILABLE")

            # 2. Bad manifest SHA-256 -> EOD_INCOMPLETE_OR_UNAVAILABLE
            svc_bad_hash = self._build_prospective_service(Path(td) / "bad_hash")
            (svc_bad_hash.prospective_sessions_dir / "2026-12-17/ind_close_all_17122026.csv").write_bytes(b"tampered")
            st_hash = svc_bad_hash.get_research_status()
            self.assertEqual(st_hash["prospective_eod_status"], "EOD_INCOMPLETE_OR_UNAVAILABLE")

            # 3. Missing CM source -> EOD_INCOMPLETE_OR_UNAVAILABLE
            svc_no_cm = self._build_prospective_service(Path(td) / "no_cm")
            (svc_no_cm.prospective_sessions_dir / "2026-12-17/BhavCopy_NSE_CM_0_0_0_20261217_F_0000.csv.zip").unlink()
            self.assertEqual(svc_no_cm.get_research_status()["prospective_eod_status"], "EOD_INCOMPLETE_OR_UNAVAILABLE")

            # 4. Delivery validation missing normalized delivery -> EOD_INCOMPLETE_OR_UNAVAILABLE
            svc_no_deliv = self._build_prospective_service(Path(td) / "no_deliv")
            (svc_no_deliv.prospective_archive_dir / "normalized/delivery_prospective.csv").unlink()
            self.assertEqual(svc_no_deliv.get_research_status()["prospective_eod_status"], "EOD_INCOMPLETE_OR_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
