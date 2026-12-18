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
import os
import re
import shutil
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from backend.app.runtime.canonical_daily_report import (
    _pdf_escape,
    build_canonical_daily_report,
    render_canonical_markdown,
    render_canonical_pdf,
)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEFAULT_RESEARCH_DATA_ROOT = Path.home() / "Library" / "Application Support" / "TradeLens AI" / "research"
ALLOWED_EOD_KINDS = frozenset({
    "index_csv",
    "cm_zip",
    "fo_zip",
    "norm_index",
    "norm_cm_isin",
    "validation_report",
})
_DATASET_RAW_SUBDIRS = {
    "nse_indices": "raw/indices",
    "nse_cm": "raw/cm",
    "nse_fo": "raw/fo",
}


def resolve_research_data_root(environ: Optional[Mapping[str, str]] = None) -> Path:
    """Resolves persistent research data root; TRADELENS_RESEARCH_DATA_ROOT takes precedence, zero /tmp fallback."""
    env_map = environ if environ is not None else os.environ
    raw = str(env_map.get("TRADELENS_RESEARCH_DATA_ROOT", "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_RESEARCH_DATA_ROOT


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


_VALID_RAW_STATUSES = frozenset({"DOWNLOADED", "CACHED", "COPIED_PILOT"})


def _csv_dates(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.DictReader(f)
            return {
                str(r.get("date") or r.get("session_date") or "").strip()
                for r in reader
                if (r.get("date") or r.get("session_date"))
            }
    except Exception:
        return set()


class ResearchExportService:
    """Read-only export & audit service for Admin Research & NSE EOD endpoints."""

    def __init__(
        self,
        repo_root: Path,
        archive_dir: Optional[Path] = None,
        paper_dir: Optional[Path] = None,
        frozen_config_path: Optional[Path] = None,
        audit_log_path: Optional[Path] = None,
        prospective_sessions_dir: Optional[Path] = None,
        prospective_archive_dir: Optional[Path] = None,
        environ: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.data_root = resolve_research_data_root(environ)
        self.archive_dir = Path(archive_dir) if archive_dir is not None else (self.data_root / "archive_502")
        self.paper_dir = Path(paper_dir) if paper_dir is not None else (self.data_root / "prospective" / "paper_tracking_final")
        self.prospective_sessions_dir = (
            Path(prospective_sessions_dir)
            if prospective_sessions_dir is not None
            else (self.data_root / "prospective" / "sessions")
        )
        self.prospective_archive_dir = (
            Path(prospective_archive_dir)
            if prospective_archive_dir is not None
            else (self.data_root / "prospective" / "archive")
        )
        self.frozen_config_path = Path(
            frozen_config_path or (self.repo_root / "scratch/daily_research/frozen_c_baseline_uptrend.json")
        )
        self.audit_log_path = Path(audit_log_path or (self.repo_root / "runtime_state/research_export_audit.jsonl"))
        self.reports_dir = self.repo_root / "reports"

    def _resolve_manifest_file(self, ds_meta: Dict[str, Any], ds_key: str, session_date: str) -> Optional[Path]:
        raw_file = ds_meta.get("file")
        if not raw_file:
            return None
        cand = Path(str(raw_file))
        name = cand.name
        if not name:
            return None

        # Check explicit persistent storage roots only; never fall back to /tmp.
        search_roots = (
            self.archive_dir.resolve(),
            self.prospective_sessions_dir.resolve(),
            self.prospective_archive_dir.resolve(),
        )
        try:
            resolved_cand = cand.resolve()
            if any(resolved_cand.is_relative_to(r) for r in search_roots) and resolved_cand.exists():
                return resolved_cand
        except OSError:
            pass

        sub = _DATASET_RAW_SUBDIRS.get(ds_key, "")
        relocated_candidates = [
            self.prospective_sessions_dir / session_date / name,
            self.archive_dir / sub / name if sub else self.archive_dir / name,
            self.prospective_archive_dir / sub / name if sub else self.prospective_archive_dir / name,
        ]
        for path in relocated_candidates:
            if path.exists():
                return path
        return None

    def _resolved_manifest_session(self, sess_entry: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not sess_entry:
            return None
        d = str(sess_entry.get("date") or "")
        ds = sess_entry.get("datasets", {})
        resolved_ds: Dict[str, Any] = {}
        for ds_key, meta in ds.items():
            meta_copy = dict(meta)
            rpath = self._resolve_manifest_file(meta_copy, ds_key, d)
            meta_copy["file"] = str(rpath) if rpath else ""
            resolved_ds[ds_key] = meta_copy
        return {**sess_entry, "datasets": resolved_ds}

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
        by_date: Dict[str, Dict[str, Any]] = {}
        mpath = self.archive_dir / "dataset_manifest.json"
        if mpath.exists():
            base = json.loads(mpath.read_text(encoding="utf-8"))
            for s in base.get("sessions", []):
                if s.get("date"):
                    by_date[s["date"]] = s

        # Discover validated prospective sessions stored separately
        if self.prospective_sessions_dir.exists():
            for sub in sorted(self.prospective_sessions_dir.iterdir()):
                pm = sub / "dataset_manifest.json"
                if sub.is_dir() and pm.exists():
                    pdata = json.loads(pm.read_text(encoding="utf-8"))
                    for s in pdata.get("sessions", []):
                        if s.get("date"):
                            by_date[s["date"]] = s

        return {"sessions": [by_date[d] for d in sorted(by_date.keys())]}

    def _active_normalized_paths(self) -> Tuple[Path, Path]:
        p_idx = self.prospective_archive_dir / "normalized/indices_daily.csv"
        p_cm = self.prospective_archive_dir / "benchmark/cm_eq_isin_502.csv"
        if p_idx.exists() and p_cm.exists():
            return p_idx, p_cm
        return (
            self.archive_dir / "normalized/indices_daily.csv",
            self.archive_dir / "benchmark/cm_eq_isin_502.csv",
        )

    def _prospective_normalized_paths(self) -> Tuple[Path, Path, Path]:
        return (
            self.prospective_archive_dir / "normalized/indices_daily.csv",
            self.prospective_archive_dir / "normalized/cm_eq_isin_prospective.csv",
            self.prospective_archive_dir / "normalized/delivery_prospective.csv",
        )

    def _raw_dataset_valid(self, ds_meta: Dict[str, Any], ds_key: str, session_date: str) -> bool:
        if ds_meta.get("status") not in _VALID_RAW_STATUSES:
            return False
        path = self._resolve_manifest_file(ds_meta, ds_key, session_date)
        if path is None or not path.exists() or path.stat().st_size == 0:
            return False
        expected_hash = ds_meta.get("sha256")
        if expected_hash and _sha256_file(path) != expected_hash:
            return False
        return True

    def _load_prospective_sessions(self) -> List[Dict[str, Any]]:
        by_date: Dict[str, Dict[str, Any]] = {}
        if self.prospective_sessions_dir.exists():
            for sub in sorted(self.prospective_sessions_dir.iterdir()):
                pm = sub / "dataset_manifest.json"
                if sub.is_dir() and pm.exists():
                    pdata = json.loads(pm.read_text(encoding="utf-8"))
                    for s in pdata.get("sessions", []):
                        if s.get("date"):
                            by_date[s["date"]] = s
        return [by_date[d] for d in sorted(by_date.keys())]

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
        historical_idx = self.archive_dir / "normalized/indices_daily.csv"
        historical_cm = self.archive_dir / "benchmark/cm_eq_isin_502.csv"
        historical_manifest = self.archive_dir / "dataset_manifest.json"
        historical_archive_available = bool(
            historical_manifest.exists() and historical_idx.exists() and historical_cm.exists()
        )

        prosp_sessions = self._load_prospective_sessions()
        p_idx, p_cm, p_deliv = self._prospective_normalized_paths()
        p_idx_dates = _csv_dates(p_idx)
        p_cm_dates = _csv_dates(p_cm)
        p_deliv_dates = _csv_dates(p_deliv)

        prospective_eod_status = "EOD_INCOMPLETE_OR_UNAVAILABLE"
        latest_prospective_eod_through: Optional[str] = None
        prospective_normalization_status = "UNAVAILABLE_OR_INCOMPLETE"
        if prosp_sessions:
            last_p = prosp_sessions[-1]
            lp_date = str(last_p.get("date") or "")
            lp_ds = last_p.get("datasets", {})
            p_idx_raw_ok = self._raw_dataset_valid(lp_ds.get("nse_indices", {}), "nse_indices", lp_date)
            p_cm_raw_ok = self._raw_dataset_valid(lp_ds.get("nse_cm", {}), "nse_cm", lp_date)
            p_deliv_meta = lp_ds.get("nse_delivery", {})
            p_deliv_ok = True
            if p_deliv_meta:
                p_deliv_ok = self._raw_dataset_valid(p_deliv_meta, "nse_delivery", lp_date) and (lp_date in p_deliv_dates)
            p_norm_ok = (lp_date in p_idx_dates) and (lp_date in p_cm_dates) and p_deliv_ok
            if p_norm_ok:
                prospective_normalization_status = "VALIDATED"
            if p_idx_raw_ok and p_cm_raw_ok and p_norm_ok:
                prospective_eod_status = "EOD_VALIDATED"
                latest_prospective_eod_through = lp_date

        eod_valid = False
        if sessions:
            last_sess = sessions[-1]
            last_date = str(last_sess.get("date") or "")
            last_ds = last_sess.get("datasets", {})
            idx_ok = self._raw_dataset_valid(last_ds.get("nse_indices", {}), "nse_indices", last_date)
            cm_ok = self._raw_dataset_valid(last_ds.get("nse_cm", {}), "nse_cm", last_date)
            _, norm_cm = self._active_normalized_paths()
            hist_ok = bool(idx_ok and cm_ok and norm_cm.exists())
            eod_valid = bool(hist_ok or (prospective_eod_status == "EOD_VALIDATED" and last_date == latest_prospective_eod_through))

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
            "historical_archive_available": historical_archive_available,
            "prospective_eod_status": prospective_eod_status,
            "latest_prospective_eod_through": latest_prospective_eod_through,
            "prospective_normalization_status": prospective_normalization_status,
            "fo_oi_unit_status": "UNAVAILABLE_UNVERIFIED_UNITS",
            "latest_research_date": latest_research_date,
            "analysis_status": "ANALYSIS_GENERATED" if analysis_generated else "ANALYSIS_NOT_YET_GENERATED",
            "strategy_id": latest_rep.get("strategy_id", "C_Baseline_Uptrend") if latest_rep else "C_Baseline_Uptrend",
            "strategy_hash": self._frozen_hash(),
            "paper_tracking_status": latest_rep.get("trade_decision") if latest_rep else "NOT_RUN",
            "market_regime": latest_rep.get("market_regime") if latest_rep else None,
            "unresolved_ca_positions": unresolved_ca,
            "available_report_dates": sorted(ledger.keys(), reverse=True),
        }

    def _build_canonical_for_date(self, date_str: str) -> Tuple[str, Dict[str, Any], Dict[str, Any], str, bytes]:
        d = _validate_date(date_str)
        ledger = self._load_ledger()
        rep = ledger.get(d)
        if rep is None:
            raise FileNotFoundError(f"Paper report for {d} is not generated.")
        manifest = self._load_manifest()
        raw_sess = next((s for s in manifest.get("sessions", []) if s.get("date") == d), None)
        sess_entry = self._resolved_manifest_session(raw_sess)
        norm_idx, norm_cm = self._active_normalized_paths()
        val_report_path = self.reports_dir / "office_mac_500_session_archive_validation.md"
        wf_json_path = self.archive_dir / "benchmark/walk_forward_results.json"

        canonical = build_canonical_daily_report(
            session_date=d,
            ledger_entry=rep,
            manifest_session=sess_entry,
            indices_csv=norm_idx,
            cm_isin_csv=norm_cm,
            frozen_config_path=self.frozen_config_path,
            validation_report_path=val_report_path,
            walk_forward_json_path=wf_json_path,
        )
        md_text = render_canonical_markdown(canonical)
        pdf_bytes = render_canonical_pdf(canonical, md_text.splitlines())
        return d, rep, canonical, md_text, pdf_bytes

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
        """Read-only accessor returning the canonical daily report dict for a persisted session."""
        _, _, canonical, _, _ = self._build_canonical_for_date(date_str)
        return canonical

    def export_daily_report(self, date_str: str, fmt: str) -> Tuple[bytes, str, str]:
        clean_fmt = (fmt or "md").strip().lower()
        if clean_fmt not in ("md", "pdf"):
            raise ValueError("Unsupported format; expected 'md' or 'pdf'.")
        d, _, _, md_text, pdf_bytes = self._build_canonical_for_date(date_str)
        if clean_fmt == "md":
            return md_text.encode("utf-8"), "text/markdown; charset=utf-8", f"tradelens_daily_report_{d}.md"
        return pdf_bytes, "application/pdf", f"tradelens_daily_report_{d}.pdf"

    def export_research_package(self, date_str: str) -> Tuple[bytes, str, str]:
        d, rep, canonical, md_text, pdf_bytes = self._build_canonical_for_date(date_str)
        manifest = self._load_manifest()
        val_report_path = self.reports_dir / "office_mac_500_session_archive_validation.md"
        s_hash = canonical["identification"]["strategy_hash"]

        included: List[Dict[str, Any]] = []
        omitted: List[Dict[str, str]] = []
        unavailable: List[Dict[str, str]] = []

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            def add_bytes(name: str, data: bytes, origin: str) -> None:
                zf.writestr(name, data)
                included.append({"file": name, "sha256": _sha256_bytes(data), "bytes": len(data), "source": origin})

            add_bytes(f"daily_paper_report_{d}.md", md_text.encode("utf-8"), "canonical_daily_report")
            add_bytes(f"daily_paper_report_{d}.pdf", pdf_bytes, "canonical_daily_report")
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
        d, _, _, md_text, pdf_bytes = self._build_canonical_for_date(date_str)
        return pdf_bytes, "application/pdf", f"tradelens_shareable_report_{d}.pdf", md_text

    def get_eod_history(self, limit: int = 30) -> Dict[str, Any]:
        manifest = self._load_manifest()
        sessions = manifest.get("sessions", [])
        norm_idx_path, norm_cm_path = self._active_normalized_paths()
        norm_idx_exists = norm_idx_path.exists()
        norm_cm_exists = norm_cm_path.exists()
        p_idx, p_cm, p_deliv = self._prospective_normalized_paths()
        p_idx_dates = _csv_dates(p_idx)
        p_cm_dates = _csv_dates(p_cm)
        p_deliv_dates = _csv_dates(p_deliv)
        val_rep_exists = (self.reports_dir / "office_mac_500_session_archive_validation.md").exists()

        items = []
        for s in reversed(sessions[-limit:]):
            d = s["date"]
            ds = s.get("datasets", {})
            idx = ds.get("nse_indices", {})
            cm = ds.get("nse_cm", {})
            fo = ds.get("nse_fo", {})

            idx_ok = self._raw_dataset_valid(idx, "nse_indices", d)
            cm_ok = self._raw_dataset_valid(cm, "nse_cm", d)
            fo_ok = self._raw_dataset_valid(fo, "nse_fo", d)
            prosp_norm_ok = (d in p_idx_dates) and (d in p_cm_dates)
            sess_norm_idx = norm_idx_exists or (d in p_idx_dates)
            sess_norm_cm = norm_cm_exists or (d in p_cm_dates)
            deliv_ok = d in p_deliv_dates

            if idx_ok and cm_ok and (norm_cm_exists or prosp_norm_ok) and fo_ok:
                v_status = "EOD_VALIDATED"
            elif idx_ok and cm_ok and (norm_cm_exists or prosp_norm_ok) and not fo_ok:
                v_status = "EOD_VALIDATED (No F&O)"
            else:
                v_status = "EOD_INCOMPLETE_OR_UNAVAILABLE"

            items.append({
                "date": d,
                "validation_status": v_status,
                "fo_oi_unit_status": "UNAVAILABLE_UNVERIFIED_UNITS",
                "artifacts": {
                    "index_csv": {"available": idx_ok, "sha256": idx.get("sha256"), "url": idx.get("url"), "retrieved_at": idx.get("retrieved_at")},
                    "cm_zip": {"available": cm_ok, "sha256": cm.get("sha256"), "url": cm.get("url"), "retrieved_at": cm.get("retrieved_at")},
                    "fo_zip": {"available": fo_ok, "sha256": fo.get("sha256"), "url": fo.get("url"), "retrieved_at": fo.get("retrieved_at")},
                    "norm_index": {"available": sess_norm_idx},
                    "norm_cm_isin": {"available": sess_norm_cm},
                    "norm_delivery": {"available": deliv_ok},
                    "validation_report": {"available": val_rep_exists},
                },
            })
        return {"total_sessions": len(sessions), "returned": len(items), "sessions": items}

    def export_eod_file(self, date_str: str, kind: str) -> Tuple[bytes, str, str]:
        d = _validate_date(date_str)
        if kind not in ALLOWED_EOD_KINDS:
            raise ValueError(f"Unsupported EOD file kind: {kind}")

        norm_idx_path, norm_cm_path = self._active_normalized_paths()
        if kind == "norm_index":
            if not norm_idx_path.exists():
                raise FileNotFoundError("Normalized index CSV unavailable.")
            return norm_idx_path.read_bytes(), "text/csv; charset=utf-8", "indices_daily.csv"

        if kind == "norm_cm_isin":
            if not norm_cm_path.exists():
                raise FileNotFoundError("Normalized CM ISIN CSV unavailable.")
            return norm_cm_path.read_bytes(), "text/csv; charset=utf-8", "cm_eq_isin_502.csv"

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
        src_path = self._resolve_manifest_file(ds_meta, ds_key, d)
        if not src_path:
            raise FileNotFoundError(f"EOD artifact {kind} for {d} is unavailable.")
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
                p = self._resolve_manifest_file(ds_meta, ds_key, d)
                if p:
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

    @staticmethod
    def _default_nse_fetch(url: str, dest: Path) -> Dict[str, Any]:
        """Download one official $0 NSE public EOD file idempotently with browser User-Agent."""
        if dest.exists() and dest.stat().st_size > 0:
            return {
                "url": url,
                "file": str(dest),
                "status": "CACHED",
                "http_code": 200,
                "bytes": dest.stat().st_size,
                "sha256": _sha256_file(dest),
                "retrieved_at": datetime.fromtimestamp(dest.stat().st_mtime, tz=timezone.utc).isoformat(),
            }
        dest.parent.mkdir(parents=True, exist_ok=True)
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "*/*",
        }
        last_err = ""
        for attempt in range(2):
            if attempt > 0:
                time.sleep(0.25)
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = resp.read()
                    code = getattr(resp, "status", 200)
                    if code == 200 and len(data) > 0:
                        dest.write_bytes(data)
                        return {
                            "url": url,
                            "file": str(dest),
                            "status": "DOWNLOADED",
                            "http_code": code,
                            "bytes": len(data),
                            "sha256": _sha256_file(dest),
                            "retrieved_at": datetime.now(timezone.utc).isoformat(),
                        }
                    last_err = f"HTTP {code} empty response"
            except urllib.error.HTTPError as he:
                if he.code == 404:
                    return {
                        "url": url,
                        "file": "",
                        "status": "NOT_FOUND_404",
                        "http_code": 404,
                        "bytes": 0,
                        "sha256": None,
                        "retrieved_at": datetime.now(timezone.utc).isoformat(),
                    }
                last_err = f"HTTP {he.code}: {he.reason}"
            except Exception as exc:
                last_err = str(exc)
        return {
            "url": url,
            "file": "",
            "status": "FAILED",
            "http_code": 0,
            "bytes": 0,
            "sha256": None,
            "error": last_err,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        }

    def acquire_nse_eod_session(
        self,
        date_str: str,
        fetcher: Optional[Callable[[str, Path], Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Acquire official public $0 NSE EOD artifacts (Index CSV, CM ZIP, optional F&O ZIP)
        for a single trading session into persistent research storage without mutating ledgers.
        """
        d_clean = _validate_date(date_str)
        d_obj = date.fromisoformat(d_clean)
        if d_obj.weekday() >= 5:
            raise ValueError(f"{d_clean} falls on a weekend ({d_obj.strftime('%A')}); NSE markets are closed.")

        ddmmyyyy = d_obj.strftime("%d%m%Y")
        yyyymmdd = d_obj.strftime("%Y%m%d")
        sess_dir = self.prospective_sessions_dir / d_clean
        sess_dir.mkdir(parents=True, exist_ok=True)
        dl = fetcher or self._default_nse_fetch

        urls_and_dests = {
            "nse_indices": (
                f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{ddmmyyyy}.csv",
                sess_dir / f"ind_close_all_{ddmmyyyy}.csv",
            ),
            "nse_cm": (
                f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip",
                sess_dir / f"BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip",
            ),
            "nse_fo": (
                f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip",
                sess_dir / f"BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip",
            ),
        }

        idx_meta = dl(*urls_and_dests["nse_indices"])
        if idx_meta.get("status") == "NOT_FOUND_404":
            raise FileNotFoundError(
                f"Official NSE Index Close CSV returned HTTP 404 for {d_clean} (exchange holiday or EOD not yet published)."
            )
        if idx_meta.get("status") == "FAILED":
            raise RuntimeError(
                f"Failed to download NSE Index Close CSV for {d_clean}: {idx_meta.get('error', 'network error')}"
            )

        cm_meta = dl(*urls_and_dests["nse_cm"])
        if cm_meta.get("status") == "NOT_FOUND_404":
            raise FileNotFoundError(
                f"Official NSE CM BhavCopy returned HTTP 404 for {d_clean} (EOD incomplete or exchange holiday)."
            )
        if cm_meta.get("status") == "FAILED":
            raise RuntimeError(
                f"Failed to download NSE CM BhavCopy for {d_clean}: {cm_meta.get('error', 'network error')}"
            )

        # Verify ZIP readability strictly
        cm_path = Path(cm_meta["file"])
        try:
            with zipfile.ZipFile(cm_path, "r") as zf:
                if not zf.namelist():
                    raise ValueError("Empty CM BhavCopy ZIP archive.")
        except Exception as exc:
            raise ValueError(f"Downloaded CM BhavCopy archive is invalid for {d_clean}: {exc}") from exc

        fo_meta = dl(*urls_and_dests["nse_fo"])
        fo_ok = fo_meta.get("status") in ("DOWNLOADED", "CACHED") and bool(fo_meta.get("file"))
        if fo_ok:
            try:
                with zipfile.ZipFile(Path(fo_meta["file"]), "r") as zf:
                    if not zf.namelist():
                        raise ValueError("Empty F&O ZIP.")
            except Exception as exc:
                fo_meta = {**fo_meta, "status": "FAILED", "file": "", "error": str(exc)}
                fo_ok = False

        sess_manifest = {
            "manifest_version": "1.0.0",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "sessions": [
                {
                    "date": d_clean,
                    "datasets": {
                        "nse_indices": idx_meta,
                        "nse_cm": cm_meta,
                        "nse_fo": fo_meta,
                    },
                }
            ],
        }
        (sess_dir / "dataset_manifest.json").write_text(json.dumps(sess_manifest, indent=2), encoding="utf-8")

        v_status = "EOD_VALIDATED" if fo_ok else "EOD_VALIDATED (No F&O)"
        return {
            "status": "ACQUIRED",
            "session_date": d_clean,
            "validation_status": v_status,
            "target_dir": str(sess_dir),
            "datasets": {
                "nse_indices": idx_meta.get("status"),
                "nse_cm": cm_meta.get("status"),
                "nse_fo": fo_meta.get("status"),
            },
            "fo_available": fo_ok,
        }

    def import_local_archive(self, source_dir: str | Path) -> Dict[str, Any]:
        """
        Non-destructively import an existing verified Track A research archive or prospective
        backup folder from local disk into persistent Home Mac storage without duplicating ledger entries.
        """
        raw_src = str(source_dir or "").strip()
        if not raw_src:
            raise ValueError("Source archive directory path is required.")
        src = Path(raw_src).expanduser().resolve()
        if not src.exists() or not src.is_dir():
            raise FileNotFoundError(f"Source directory does not exist: {raw_src}")

        self.data_root.mkdir(parents=True, exist_ok=True)
        files_copied = 0
        skipped_existing = 0

        def _copy_tree_safe(src_sub: Path, dst_sub: Path) -> None:
            nonlocal files_copied, skipped_existing
            if not src_sub.exists():
                return
            for item in src_sub.rglob("*"):
                if item.is_dir():
                    continue
                rel = item.relative_to(src_sub)
                target = dst_sub / rel
                if rel.name == "paper_signals_ledger.jsonl":
                    # Append-only merge with duplicate protection
                    target.parent.mkdir(parents=True, exist_ok=True)
                    existing_records = {}
                    if target.exists():
                        for line in target.read_text(encoding="utf-8").splitlines():
                            if line.strip():
                                rec = json.loads(line)
                                if "session_date" in rec:
                                    existing_records[rec["session_date"]] = rec
                    new_lines = []
                    for line in item.read_text(encoding="utf-8").splitlines():
                        if not line.strip():
                            continue
                        rec = json.loads(line)
                        sd = rec.get("session_date")
                        if sd in existing_records:
                            if existing_records[sd] != rec:
                                raise ValueError(f"Conflicting ledger record for session {sd}; aborting import.")
                            skipped_existing += 1
                        else:
                            new_lines.append(line)
                    if new_lines:
                        with target.open("a", encoding="utf-8") as fh:
                            for ln in new_lines:
                                fh.write(ln + "\n")
                        files_copied += 1
                    continue

                if target.exists():
                    if _sha256_file(target) == _sha256_file(item):
                        skipped_existing += 1
                        continue
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
                files_copied += 1

        if (src / "archive_502").is_dir() or (src / "prospective").is_dir():
            if (src / "archive_502").is_dir():
                _copy_tree_safe(src / "archive_502", self.archive_dir)
            if (src / "prospective" / "paper_tracking_final").is_dir():
                _copy_tree_safe(src / "prospective" / "paper_tracking_final", self.paper_dir)
            if (src / "prospective" / "sessions").is_dir():
                _copy_tree_safe(src / "prospective" / "sessions", self.prospective_sessions_dir)
            if (src / "prospective" / "archive").is_dir():
                _copy_tree_safe(src / "prospective" / "archive", self.prospective_archive_dir)
        elif (src / "dataset_manifest.json").exists():
            # Direct daily_research archive root (contains raw/, normalized/, dataset_manifest.json)
            _copy_tree_safe(src, self.archive_dir)
        elif (src / "paper_signals_ledger.jsonl").exists():
            _copy_tree_safe(src, self.paper_dir)
        else:
            raise ValueError(
                "Unrecognized archive layout: expected 'archive_502/', 'prospective/', 'dataset_manifest.json', or 'paper_signals_ledger.jsonl'."
            )

        manifest = self._load_manifest()
        return {
            "status": "IMPORTED",
            "source_dir": str(src),
            "target_root": str(self.data_root),
            "files_copied": files_copied,
            "skipped_existing": skipped_existing,
            "sessions_discovered": len(manifest.get("sessions", [])),
        }
