"""
Read-only Admin Research & NSE EOD Export Service.

Strictly read-only over existing validated paper reports, frozen strategy config,
and acquired NSE EOD archives. Never re-runs strategy logic or mutates source data.
Uses Python standard library only ($0 cost, zero external PDF dependencies).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ALLOWED_EOD_KINDS = frozenset({
    "index_csv",
    "cm_zip",
    "fo_zip",
    "norm_index",
    "norm_cm_isin",
    "validation_report",
})


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_date(date_str: str) -> str:
    clean = (date_str or "").strip()
    if not DATE_RE.match(clean):
        raise ValueError("Invalid date format; expected YYYY-MM-DD.")
    date.fromisoformat(clean)
    return clean


def _pdf_escape(text: str) -> str:
    ascii_text = text.encode("latin-1", "replace").decode("latin-1")
    return ascii_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_minimal_pdf(title: str, lines: List[str]) -> bytes:
    """
    Pure-Python PDF 1.4 generator using standard Helvetica fonts (zero dependencies).
    Paginates automatically at 46 lines per page.
    """
    wrapped: List[str] = []
    for raw in lines:
        s = raw.rstrip("\n")
        if len(s) <= 92:
            wrapped.append(s)
        else:
            while len(s) > 92:
                wrapped.append(s[:92])
                s = "  " + s[92:]
            if s:
                wrapped.append(s)

    per_page = 46
    pages = [wrapped[i : i + per_page] for i in range(0, max(1, len(wrapped)), per_page)]

    objects: List[bytes] = []
    # 1: Catalog, 2: Pages, 3: Font Regular, 4: Font Bold
    # Page objects start at 5: each page has (page_obj, content_obj)
    page_ids = []
    for idx in range(len(pages)):
        page_ids.append(5 + idx * 2)

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(f"<< /Type /Pages /Kids [ {kids} ] /Count {len(page_ids)} >>".encode("latin-1"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

    for p_idx, page_lines in enumerate(pages):
        content_id = 6 + p_idx * 2
        page_obj = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("latin-1")
        objects.append(page_obj)

        cmds = ["BT", "/F2 12 Tf", "48 748 Td", f"({_pdf_escape(title)}) Tj", "/F1 9 Tf", "0 -22 Td"]
        for line in page_lines:
            cmds.append(f"({_pdf_escape(line)}) Tj")
            cmds.append("0 -14 Td")
        cmds.append(f"0 -10 Td (Page {p_idx + 1} of {len(pages)}) Tj")
        cmds.append("ET")
        stream_data = "\n".join(cmds).encode("latin-1")
        stream_obj = (
            f"<< /Length {len(stream_data)} >>\nstream\n".encode("latin-1")
            + stream_data
            + b"\nendstream"
        )
        objects.append(stream_obj)

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj_num, obj_body in enumerate(objects, 1):
        offsets.append(buf.tell())
        buf.write(f"{obj_num} 0 obj\n".encode("latin-1"))
        buf.write(obj_body)
        buf.write(b"\nendobj\n")

    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )
    return buf.getvalue()


class ResearchExportService:
    """Read-only export & audit service for Admin Research & NSE EOD endpoints."""

    def __init__(
        self,
        repo_root: Path,
        archive_dir: Optional[Path] = None,
        paper_dir: Optional[Path] = None,
        frozen_config_path: Optional[Path] = None,
        audit_log_path: Optional[Path] = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.archive_dir = Path(archive_dir or "/tmp/tradelens_public_data/daily_research_500_sessions")
        self.paper_dir = Path(paper_dir or (self.archive_dir / "paper_tracking_final"))
        self.frozen_config_path = Path(
            frozen_config_path or (self.repo_root / "scratch/daily_research/frozen_c_baseline_uptrend.json")
        )
        self.audit_log_path = Path(audit_log_path or (self.repo_root / "runtime_state/research_export_audit.jsonl"))
        self.reports_dir = self.repo_root / "reports"

    def record_audit(
        self,
        admin_principal: str,
        action_type: str,
        report_id: str,
        export_format: str,
        result: str,
        reason_code: str = "OK",
    ) -> None:
        self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "admin_principal": admin_principal,
            "action_type": action_type,
            "report_id": report_id,
            "export_format": export_format,
            "result": result,
            "reason_code": reason_code,
        }
        with self.audit_log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def _load_manifest(self) -> Dict[str, Any]:
        mpath = self.archive_dir / "dataset_manifest.json"
        if not mpath.exists():
            return {}
        return json.loads(mpath.read_text(encoding="utf-8"))

    def _load_ledger(self) -> Dict[str, Dict[str, Any]]:
        lpath = self.paper_dir / "paper_signals_ledger.jsonl"
        out: Dict[str, Dict[str, Any]] = {}
        if not lpath.exists():
            return out
        for line in lpath.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                if "session_date" in rec:
                    out[rec["session_date"]] = rec
        return out

    def _frozen_hash(self) -> Optional[str]:
        if not self.frozen_config_path.exists():
            return None
        return _sha256_file(self.frozen_config_path)

    def get_research_status(self) -> Dict[str, Any]:
        manifest = self._load_manifest()
        sessions = manifest.get("sessions", [])
        earliest_eod_date = sessions[0]["date"] if sessions else None
        latest_eod_date = sessions[-1]["date"] if sessions else None
        eod_valid = False
        if sessions:
            last_ds = sessions[-1].get("datasets", {})
            idx_ok = last_ds.get("nse_indices", {}).get("status") in ("DOWNLOADED", "CACHED")
            cm_ok = last_ds.get("nse_cm", {}).get("status") in ("DOWNLOADED", "CACHED")
            eod_valid = bool(idx_ok and cm_ok and (self.archive_dir / "benchmark/cm_eq_isin_502.csv").exists())

        ledger = self._load_ledger()
        latest_research_date = max(ledger.keys()) if ledger else None
        latest_rep = ledger.get(latest_research_date) if latest_research_date else None

        md_exists = bool(
            latest_research_date and (self.paper_dir / f"daily_paper_report_{latest_research_date}.md").exists()
        )
        analysis_generated = bool(latest_rep is not None and md_exists)
        unresolved_ca = len(latest_rep.get("ca_flagged_open_positions", [])) if latest_rep else 0
        if latest_rep:
            unresolved_ca = sum(1 for p in latest_rep.get("open_positions", []) if p.get("ca_flagged"))

        return {
            "earliest_eod_date": earliest_eod_date,
            "latest_eod_date": latest_eod_date,
            "eod_status": "EOD_VALIDATED" if eod_valid else "EOD_INCOMPLETE_OR_UNAVAILABLE",
            "latest_research_date": latest_research_date,
            "analysis_status": "ANALYSIS_GENERATED" if analysis_generated else "ANALYSIS_NOT_YET_GENERATED",
            "strategy_id": latest_rep.get("strategy_id", "C_Baseline_Uptrend") if latest_rep else "C_Baseline_Uptrend",
            "strategy_hash": self._frozen_hash(),
            "paper_tracking_status": latest_rep.get("trade_decision") if latest_rep else "NOT_RUN",
            "market_regime": latest_rep.get("market_regime") if latest_rep else None,
            "unresolved_ca_positions": unresolved_ca,
            "available_report_dates": sorted(ledger.keys(), reverse=True),
        }

    def _require_report_artifacts(self, date_str: str) -> Tuple[str, Dict[str, Any], str]:
        d = _validate_date(date_str)
        ledger = self._load_ledger()
        rep = ledger.get(d)
        md_path = self.paper_dir / f"daily_paper_report_{d}.md"
        if rep is None or not md_path.exists():
            raise FileNotFoundError(f"Paper report for {d} is not generated.")
        return d, rep, md_path.read_text(encoding="utf-8")

    def export_daily_report(self, date_str: str, fmt: str) -> Tuple[bytes, str, str]:
        d, rep, md_text = self._require_report_artifacts(date_str)
        clean_fmt = (fmt or "md").strip().lower()
        if clean_fmt not in ("md", "pdf"):
            raise ValueError("Unsupported format; expected 'md' or 'pdf'.")

        gen_ts = datetime.now(timezone.utc).isoformat()
        report_id = f"TRADELENS-DAILY-{d}"
        s_hash = self._frozen_hash() or rep.get("strategy_hash", "UNAVAILABLE")

        if clean_fmt == "md":
            header = (
                f"<!-- Report-ID: {report_id} | Generated-UTC: {gen_ts} "
                f"| Data-Through: {d} | Strategy-SHA256: {s_hash} -->\n\n"
            )
            return (header + md_text).encode("utf-8"), "text/markdown; charset=utf-8", f"tradelens_daily_report_{d}.md"

        lines = [
            f"Report ID: {report_id}",
            f"Generated UTC: {gen_ts}",
            f"Data-Through Date: {d}",
            f"Frozen Strategy SHA-256: {s_hash}",
            "------------------------------------------------------------------------",
            "HISTORICAL BENCHMARK REFERENCE (502 Sessions / 440 OOS, Separate from Paper):",
            "  C_Baseline_Uptrend: 281 closed trades, +10.649% portfolio return (10 bps),",
            "  max DD 8.253%, 95% block-bootstrap CI [-11.58%, +42.64%] (not statistically significant).",
            "------------------------------------------------------------------------",
            "PROSPECTIVE PAPER OBSERVATION:",
        ]
        lines.extend(md_text.splitlines())
        lines.extend([
            "------------------------------------------------------------------------",
            "DISCLOSURES: Research-only EOD paper tracking. Order execution disabled.",
            f"CA-Flagged Unresolved Positions: {sum(1 for p in rep.get('open_positions', []) if p.get('ca_flagged'))}",
        ])
        pdf_bytes = build_minimal_pdf(f"TradeLens AI Daily Paper Report - {d}", lines)
        return pdf_bytes, "application/pdf", f"tradelens_daily_report_{d}.pdf"

    def export_research_package(self, date_str: str) -> Tuple[bytes, str, str]:
        d, rep, md_text = self._require_report_artifacts(date_str)
        manifest = self._load_manifest()
        val_report_path = self.reports_dir / "office_mac_500_session_archive_validation.md"
        s_hash = self._frozen_hash()

        included: List[Dict[str, Any]] = []
        omitted: List[Dict[str, str]] = []
        unavailable: List[Dict[str, str]] = []

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            def add_bytes(name: str, data: bytes, origin: str) -> None:
                zf.writestr(name, data)
                included.append({"file": name, "sha256": _sha256_bytes(data), "bytes": len(data), "source": origin})

            add_bytes(f"daily_paper_report_{d}.md", md_text.encode("utf-8"), "prospective_paper_tracker")
            add_bytes(
                f"signals_and_rejections_{d}.json",
                json.dumps({
                    "session_date": d,
                    "trade_decision": rep.get("trade_decision"),
                    "market_regime": rep.get("market_regime"),
                    "accepted_signals": rep.get("accepted_signals", []),
                    "rejected_regime_signals": rep.get("rejected_regime_signals", []),
                    "universe_reconciliation": {
                        k: v for k, v in rep.get("universe_reconciliation", {}).items() if k != "top_100_isins"
                    },
                }, indent=2).encode("utf-8"),
                "paper_signals_ledger",
            )
            add_bytes(
                f"portfolio_and_unresolved_{d}.json",
                json.dumps({
                    "session_date": d,
                    "portfolio_10bps": rep.get("portfolio_10bps", {}),
                    "open_positions": rep.get("open_positions", []),
                    "ca_flagged_open_positions": rep.get("ca_flagged_open_positions", []),
                    "suspended_or_missing_alerts": rep.get("suspended_or_missing_alerts", []),
                }, indent=2).encode("utf-8"),
                "paper_signals_ledger",
            )
            if s_hash and self.frozen_config_path.exists():
                cfg_bytes = self.frozen_config_path.read_bytes()
                add_bytes("frozen_c_baseline_uptrend.json", cfg_bytes, "frozen_strategy_config")
            else:
                unavailable.append({"artifact": "frozen_c_baseline_uptrend.json", "reason": "NOT_FOUND"})

            if val_report_path.exists():
                add_bytes("data_validation_report.md", val_report_path.read_bytes(), "archive_validation_report")
            else:
                unavailable.append({"artifact": "data_validation_report.md", "reason": "NOT_FOUND"})

            sess_entry = next((s for s in manifest.get("sessions", []) if s.get("date") == d), None)
            if sess_entry:
                clean_sess = {
                    "date": d,
                    "datasets": {
                        k: {fk: fv for fk, fv in v.items() if fk != "file"}
                        for k, v in sess_entry.get("datasets", {}).items()
                    },
                }
                add_bytes(f"source_manifest_{d}.json", json.dumps(clean_sess, indent=2).encode("utf-8"), "dataset_manifest")
            else:
                unavailable.append({"artifact": f"source_manifest_{d}.json", "reason": "DATE_NOT_IN_MANIFEST"})

            exp_manifest = {
                "report_id": f"TRADELENS-PKG-{d}",
                "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                "data_through_date": d,
                "strategy_hash": s_hash,
                "included": included,
                "omitted": omitted,
                "unavailable": unavailable,
            }
            zf.writestr("export_manifest.json", json.dumps(exp_manifest, indent=2))

        return buf.getvalue(), "application/zip", f"tradelens_research_package_{d}.zip"

    def export_shareable_report(self, date_str: str) -> Tuple[bytes, str, str, str]:
        d, rep, _ = self._require_report_artifacts(date_str)
        gen_ts = datetime.now(timezone.utc).isoformat()
        report_id = f"TRADELENS-SHARE-{d}"
        s_hash = self._frozen_hash() or rep.get("strategy_hash", "UNAVAILABLE")
        u = rep.get("universe_reconciliation", {})

        lines = [
            f"Report ID: {report_id}",
            f"Generated UTC: {gen_ts}",
            f"Data-Through Date: {d}",
            f"Strategy ID: {rep.get('strategy_id')} ({rep.get('strategy_version')})",
            f"Frozen Configuration SHA-256: {s_hash}",
            "",
            "1. STRATEGY DESCRIPTION & METHODOLOGY",
            "  - Universe: Top-100 NSE EQ ISINs by trailing 20-session average turnover (>=18/20 days).",
            "  - Signal: 20-session closing high breakout (Close[t] > max(High[t-20:t])).",
            "  - Regime Gate: Nifty 50 UPTREND via causal k=2 confirmed pivots.",
            "  - Execution: Next-session Open, SL = Entry - 1*ATR(14), Target = Entry + 2*ATR(14),",
            "    10-session horizon, gap-through-stop/target at Open, stop-first on same-bar touch.",
            "",
            "2. HISTORICAL BENCHMARK RESULTS (502 Sessions / 440 OOS: 2025-02-28 to 2026-12-14)",
            "  - C_Baseline_Uptrend (10 bps): 281 closed trades, Win Rate 41.28%, PF 1.213,",
            "    Portfolio Return +10.649%, Max Drawdown 8.253%, 95% Block CI [-11.58%, +42.64%].",
            "  - Sensitivity: +7.58% (20 bps), +4.60% (30 bps), -1.13% (50 bps).",
            "",
            f"3. PROSPECTIVE PAPER RESULTS (Session: {d})",
            f"  - Nifty 50 Regime: {rep.get('market_regime')} | Decision: {rep.get('trade_decision')}",
            f"  - Eligible EQ ISINs: {u.get('eligible_18_of_20_isins')} | Top-100 Scanned: {u.get('selected_isins_scanned')}",
            f"  - Raw Breakouts: {rep.get('raw_breakout_signals_count')} | Accepted: {rep.get('accepted_signals_count')} | Rejected: {rep.get('rejected_by_regime_count')}",
            f"  - Paper Equity (10 bps): INR {rep.get('portfolio_10bps', {}).get('equity_inr'):,.2f}",
            "",
            "4. RISK DISCLOSURES & VALIDATION LIMITATIONS",
            "  - Research-only EOD paper tracking. Order execution is permanently disabled.",
            "  - Historical OOS 95% confidence intervals span zero; not statistically validated.",
            f"  - Unresolved CA-Flagged Positions: {sum(1 for p in rep.get('open_positions', []) if p.get('ca_flagged'))}",
        ]
        copyable_text = "\n".join(lines)
        pdf_bytes = build_minimal_pdf(f"TradeLens AI Shareable Research Report - {d}", lines)
        return pdf_bytes, "application/pdf", f"tradelens_shareable_report_{d}.pdf", copyable_text

    def get_eod_history(self, limit: int = 30) -> Dict[str, Any]:
        manifest = self._load_manifest()
        sessions = manifest.get("sessions", [])
        norm_idx_exists = (self.archive_dir / "normalized/indices_daily.csv").exists()
        norm_cm_exists = (self.archive_dir / "benchmark/cm_eq_isin_502.csv").exists()
        val_rep_exists = (self.reports_dir / "office_mac_500_session_archive_validation.md").exists()

        items = []
        for s in reversed(sessions[-limit:]):
            d = s["date"]
            ds = s.get("datasets", {})
            idx = ds.get("nse_indices", {})
            cm = ds.get("nse_cm", {})
            fo = ds.get("nse_fo", {})

            idx_ok = bool(idx.get("file") and Path(idx["file"]).exists() and idx.get("status") in ("DOWNLOADED", "CACHED"))
            cm_ok = bool(cm.get("file") and Path(cm["file"]).exists() and cm.get("status") in ("DOWNLOADED", "CACHED"))
            fo_ok = bool(fo.get("file") and Path(fo["file"]).exists() and fo.get("status") in ("DOWNLOADED", "CACHED"))

            items.append({
                "date": d,
                "validation_status": "EOD_VALIDATED" if (idx_ok and cm_ok) else "EOD_INCOMPLETE_OR_UNAVAILABLE",
                "artifacts": {
                    "index_csv": {"available": idx_ok, "sha256": idx.get("sha256"), "url": idx.get("url"), "retrieved_at": idx.get("retrieved_at")},
                    "cm_zip": {"available": cm_ok, "sha256": cm.get("sha256"), "url": cm.get("url"), "retrieved_at": cm.get("retrieved_at")},
                    "fo_zip": {"available": fo_ok, "sha256": fo.get("sha256"), "url": fo.get("url"), "retrieved_at": fo.get("retrieved_at")},
                    "norm_index": {"available": norm_idx_exists},
                    "norm_cm_isin": {"available": norm_cm_exists},
                    "validation_report": {"available": val_rep_exists},
                },
            })
        return {"total_sessions": len(sessions), "returned": len(items), "sessions": items}

    def export_eod_file(self, date_str: str, kind: str) -> Tuple[bytes, str, str]:
        d = _validate_date(date_str)
        if kind not in ALLOWED_EOD_KINDS:
            raise ValueError(f"Unsupported EOD file kind: {kind}")

        if kind == "norm_index":
            p = self.archive_dir / "normalized/indices_daily.csv"
            if not p.exists():
                raise FileNotFoundError("Normalized index CSV unavailable.")
            return p.read_bytes(), "text/csv; charset=utf-8", "indices_daily.csv"

        if kind == "norm_cm_isin":
            p = self.archive_dir / "benchmark/cm_eq_isin_502.csv"
            if not p.exists():
                raise FileNotFoundError("Normalized CM ISIN CSV unavailable.")
            return p.read_bytes(), "text/csv; charset=utf-8", "cm_eq_isin_502.csv"

        if kind == "validation_report":
            p = self.reports_dir / "office_mac_500_session_archive_validation.md"
            if not p.exists():
                raise FileNotFoundError("EOD validation report unavailable.")
            return p.read_bytes(), "text/markdown; charset=utf-8", "office_mac_500_session_archive_validation.md"

        manifest = self._load_manifest()
        sess = next((s for s in manifest.get("sessions", []) if s.get("date") == d), None)
        if not sess:
            raise FileNotFoundError(f"No EOD session found for {d}.")

        key_map = {
            "index_csv": ("nse_indices", "text/csv; charset=utf-8"),
            "cm_zip": ("nse_cm", "application/zip"),
            "fo_zip": ("nse_fo", "application/zip"),
        }
        ds_key, ctype = key_map[kind]
        ds_meta = sess.get("datasets", {}).get(ds_key, {})
        file_str = ds_meta.get("file")
        if not file_str or not Path(file_str).exists():
            raise FileNotFoundError(f"EOD artifact {kind} for {d} is unavailable.")
        src_path = Path(file_str)
        # Serve exact byte-for-byte original NSE file without modification
        return src_path.read_bytes(), ctype, src_path.name

    def export_eod_package(self, date_str: str, include_reports: bool = False) -> Tuple[bytes, str, str]:
        d = _validate_date(date_str)
        manifest = self._load_manifest()
        sess = next((s for s in manifest.get("sessions", []) if s.get("date") == d), None)
        if not sess:
            raise FileNotFoundError(f"No EOD session found for {d}.")

        included: List[Dict[str, Any]] = []
        unavailable: List[Dict[str, str]] = []
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for kind, ds_key in (("index_csv", "nse_indices"), ("cm_zip", "nse_cm"), ("fo_zip", "nse_fo")):
                ds_meta = sess.get("datasets", {}).get(ds_key, {})
                fstr = ds_meta.get("file")
                if fstr and Path(fstr).exists():
                    p = Path(fstr)
                    raw = p.read_bytes()
                    zf.writestr(f"eod/{p.name}", raw)
                    included.append({
                        "file": f"eod/{p.name}",
                        "sha256": _sha256_bytes(raw),
                        "bytes": len(raw),
                        "source_url": ds_meta.get("url"),
                        "retrieved_at": ds_meta.get("retrieved_at"),
                    })
                else:
                    unavailable.append({"kind": kind, "reason": "NOT_FOUND"})

            val_path = self.reports_dir / "office_mac_500_session_archive_validation.md"
            if val_path.exists():
                vraw = val_path.read_bytes()
                zf.writestr("eod/data_validation_report.md", vraw)
                included.append({"file": "eod/data_validation_report.md", "sha256": _sha256_bytes(vraw), "source": "archive_validation"})

            if include_reports:
                try:
                    pkg_bytes, _, pkg_name = self.export_research_package(d)
                    zf.writestr(f"research/{pkg_name}", pkg_bytes)
                    included.append({"file": f"research/{pkg_name}", "sha256": _sha256_bytes(pkg_bytes), "source": "tradelens_research_package"})
                except FileNotFoundError:
                    unavailable.append({"artifact": f"tradelens_research_package_{d}.zip", "reason": "ANALYSIS_NOT_YET_GENERATED"})

            pkg_manifest = {
                "package_date": d,
                "include_reports": include_reports,
                "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                "included": included,
                "unavailable": unavailable,
            }
            zf.writestr("package_manifest.json", json.dumps(pkg_manifest, indent=2))

        suffix = "complete_research_eod" if include_reports else "daily_eod"
        return buf.getvalue(), "application/zip", f"tradelens_{suffix}_{d}.zip"
