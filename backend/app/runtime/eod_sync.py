"""Automated Zero-Cost NSE EOD Synchronization & macOS LaunchAgent Service."""

from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import fcntl
import hashlib
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
import urllib.error
import urllib.request
from xml.sax.saxutils import escape as xml_escape
import zipfile

from app.data.session_clock import IST_ZONE, IndianMarketSessionClock
from backend.app.config.paths import resolve_research_data_root
from backend.app.core.public_nse_eod import PublicNseEodService

REPO_ROOT = Path(__file__).resolve().parents[3]
LAUNCHD_LABEL = "com.tradelens.eod-sync"
LAUNCHD_PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"

Fetcher = Callable[[str, Path], Dict[str, Any]]


def _build_sync_logger(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"tradelens.eod_sync.{log_path}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
    handler = RotatingFileHandler(str(log_path), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    return logger


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _default_nse_fetch(url: str, dest: Path) -> Dict[str, Any]:
    """Fetch a single public NSE EOD file with zero credentials and bounded timeout."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
        "Referer": "https://www.nseindia.com/",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = resp.read()
            code = int(getattr(resp, "status", 200))
            if code == 200 and len(data) > 0:
                tmp = dest.with_suffix(dest.suffix + ".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, dest)
                return {
                    "url": url,
                    "file": str(dest),
                    "status": "DOWNLOADED",
                    "http_code": code,
                    "bytes": len(data),
                    "sha256": _sha256_file(dest),
                }
            return {"url": url, "status": "FAILED", "http_code": code, "error": f"Empty response (HTTP {code})"}
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return {"url": url, "status": "NOT_FOUND_404", "http_code": 404, "error": "HTTP 404 Not Found"}
        return {"url": url, "status": "FAILED", "http_code": int(err.code), "error": f"HTTP {err.code}: {err.reason}"}
    except Exception as exc:
        return {"url": url, "status": "FAILED", "http_code": 0, "error": str(exc)}


def _parse_iso_date_flexible(raw: str) -> Optional[str]:
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:11], fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _normalize_index_csv(raw_csv: Path, session_date: str) -> List[Dict[str, str]]:
    text = raw_csv.read_text(encoding="utf-8", errors="replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        raise ValueError(f"Index CSV is empty for {session_date}.")

    out: List[Dict[str, str]] = []
    has_nifty50 = False
    for r in rows:
        norm = {str(k).strip().lower(): str(v or "").strip() for k, v in r.items() if k is not None}
        name = norm.get("index name") or norm.get("index_name") or ""
        if not name:
            continue
        raw_dt = norm.get("index date") or norm.get("date") or ""
        parsed_dt = _parse_iso_date_flexible(raw_dt)
        if parsed_dt and parsed_dt != session_date:
            raise ValueError(f"Index CSV date mismatch: expected {session_date}, got {parsed_dt}.")
        close_val = norm.get("closing index value") or norm.get("close") or ""
        if not close_val or close_val == "-":
            continue
        if name.lower() == "nifty 50":
            has_nifty50 = True
        out.append(
            {
                "date": session_date,
                "index_name": name,
                "open": "" if (norm.get("open index value") or norm.get("open") or "") == "-" else (norm.get("open index value") or norm.get("open") or ""),
                "high": "" if (norm.get("high index value") or norm.get("high") or "") == "-" else (norm.get("high index value") or norm.get("high") or ""),
                "low": "" if (norm.get("low index value") or norm.get("low") or "") == "-" else (norm.get("low index value") or norm.get("low") or ""),
                "close": close_val,
                "volume": "" if (norm.get("volume") or "") == "-" else (norm.get("volume") or ""),
                "turnover_cr": "" if (norm.get("turnover (rs. cr.)") or norm.get("turnover_cr") or "") == "-" else (norm.get("turnover (rs. cr.)") or norm.get("turnover_cr") or ""),
                "source_file": raw_csv.name,
            }
        )
    if not has_nifty50 or len(out) < 5:
        raise ValueError(f"Index CSV incomplete for {session_date} (rows={len(out)}, has_nifty50={has_nifty50}).")
    return out


def _normalize_cm_zip(cm_zip: Path, session_date: str) -> List[Dict[str, str]]:
    with zipfile.ZipFile(cm_zip, "r") as zf:
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csv_names:
            raise ValueError(f"CM BhavCopy ZIP contains no CSV for {session_date}.")
        text = zf.read(csv_names[0]).decode("utf-8", errors="replace")

    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        raise ValueError(f"CM BhavCopy CSV is empty for {session_date}.")

    out: List[Dict[str, str]] = []
    for r in rows:
        norm = {str(k).strip().lower(): str(v or "").strip() for k, v in r.items() if k is not None}
        series = (norm.get("sctysrs") or norm.get("series") or "").upper()
        if series != "EQ":
            continue
        isin = (norm.get("isin") or "").upper()
        sym = (norm.get("tckrsymb") or norm.get("symbol") or "").upper()
        if not isin or not sym:
            continue
        trad_dt = _parse_iso_date_flexible(norm.get("traddt") or norm.get("date") or "")
        if trad_dt and trad_dt != session_date:
            raise ValueError(f"CM BhavCopy date mismatch: expected {session_date}, got {trad_dt}.")
        out.append(
            {
                "date": session_date,
                "isin": isin,
                "symbol": sym,
                "series": series,
                "open": norm.get("opnpric") or norm.get("open") or "",
                "high": norm.get("hghpric") or norm.get("high") or "",
                "low": norm.get("lwpric") or norm.get("low") or "",
                "close": norm.get("clspric") or norm.get("close") or "",
                "prev_close": norm.get("prvsclsgpric") or norm.get("prev_close") or "",
                "volume": norm.get("ttltradgvol") or norm.get("volume") or "",
                "turnover": norm.get("ttltrfval") or norm.get("turnover") or "",
                "source_file": cm_zip.name,
            }
        )
    if len(out) < 100:
        raise ValueError(f"CM BhavCopy EQ rows unexpectedly low ({len(out)}) for {session_date}.")
    return out


def _normalize_delivery_csv(deliv_csv: Path, session_date: str) -> List[Dict[str, str]]:
    text = deliv_csv.read_text(encoding="utf-8", errors="replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        raise ValueError(f"Delivery CSV is empty for {session_date}.")

    out: List[Dict[str, str]] = []
    for r in rows:
        norm = {str(k).strip().lower(): str(v or "").strip() for k, v in r.items() if k is not None}
        sym = (norm.get("symbol") or "").upper()
        ser = (norm.get("series") or "").upper()
        if not sym or not ser:
            continue
        raw_dt = _parse_iso_date_flexible(norm.get("date1") or norm.get("session_date") or "")
        if raw_dt and raw_dt != session_date:
            raise ValueError(f"Delivery CSV date mismatch: expected {session_date}, got {raw_dt}.")
        try:
            ttl = float(norm.get("ttl_trd_qnty") or norm.get("traded_qty") or 0)
            deliv = float(norm.get("deliv_qty") or norm.get("deliverable_qty") or 0)
        except ValueError:
            continue
        if ttl <= 0 or deliv < 0 or deliv > ttl:
            val_status = "INVALID"
            pct_str = ""
        else:
            val_status = "VALID"
            pct_str = f"{(deliv / ttl) * 100.0:.4f}"
        out.append(
            {
                "session_date": session_date,
                "symbol": sym,
                "series": ser,
                "traded_qty": str(int(ttl)) if ttl.is_integer() else str(ttl),
                "deliverable_qty": str(int(deliv)) if deliv.is_integer() else str(deliv),
                "delivery_pct": pct_str,
                "source_delivery_pct": norm.get("deliv_per") or "",
                "validation_status": val_status,
                "source_file": deliv_csv.name,
                "source_format": "NSE_SEC_BHAVDATA_FULL_CSV",
            }
        )
    if len(out) < 100:
        raise ValueError(f"Delivery CSV rows unexpectedly low ({len(out)}) for {session_date}.")
    return out


def _atomic_append_dedup_csv(
    csv_path: Path,
    fieldnames: Sequence[str],
    new_rows: Sequence[Mapping[str, str]],
    *,
    date_col: str,
    session_date: str,
) -> int:
    existing: List[Dict[str, str]] = []
    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            for row in csv.DictReader(f):
                if str(row.get(date_col) or "").strip() != session_date:
                    existing.append(dict(row))
    combined = existing + [dict(r) for r in new_rows]
    tmp_path = csv_path.with_suffix(".csv.tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(fieldnames), extrasaction="ignore")
        w.writeheader()
        w.writerows(combined)
    os.replace(tmp_path, csv_path)
    return len(combined)


def _resolve_target_archive_dir(data_root: Path) -> Tuple[str, Path]:
    """
    Use normalized_candidate_34 as the isolated recovery archive without overwriting
    original_10, candidate_30, or candidate_32. Seed from candidate_32 if new.
    """
    arch_root = data_root / "prospective" / "archive"
    base_dir = arch_root / "normalized_candidate_32"
    cand34_dir = arch_root / "normalized_candidate_34"

    if cand34_dir.exists():
        return "candidate_34", cand34_dir

    cand34_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("indices_daily.csv", "cm_eq_isin_prospective.csv", "delivery_prospective.csv", "normalization_diagnostics.json"):
        src = base_dir / fname
        if src.exists():
            shutil.copy2(src, cand34_dir / fname)
    return "candidate_34", cand34_dir


def build_eod_sync_plist(
    *,
    repo_root: Path = REPO_ROOT,
    python_exe: Optional[Path] = None,
    log_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build LaunchAgent plist dictionary for Mon-Fri 18:30 IST automated NSE EOD sync."""
    resolved_root = Path(repo_root).resolve()
    py = str(python_exe or (resolved_root / "backend" / ".venv" / "bin" / "python3.12"))
    logs = Path(log_dir or (resolved_root / "runtime_logs")).resolve()
    return {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [py, "-m", "backend.app.runtime.eod_sync", "run"],
        "WorkingDirectory": str(resolved_root),
        "EnvironmentVariables": {
            "PYTHONPATH": f"{resolved_root}:{resolved_root / 'backend'}",
        },
        "StartCalendarInterval": [
            {"Weekday": wd, "Hour": 18, "Minute": 30}
            for wd in (1, 2, 3, 4, 5)
        ],
        "RunAtLoad": False,
        "Nice": 10,
        "StandardOutPath": str(logs / "eod_sync.stdout.log"),
        "StandardErrorPath": str(logs / "eod_sync.stderr.log"),
    }


def inspect_scheduler_status(plist_path: Path = LAUNCHD_PLIST_PATH) -> Dict[str, Any]:
    installed = plist_path.is_file()
    enabled = False
    if installed:
        try:
            uid = os.getuid()
            res = subprocess.run(
                ["launchctl", "print", f"gui/{uid}/{LAUNCHD_LABEL}"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            enabled = res.returncode == 0
        except Exception:
            enabled = False
    return {
        "scheduler_label": LAUNCHD_LABEL,
        "scheduler_installed": installed,
        "scheduler_enabled": enabled,
        "schedule": "Mon-Fri 18:30 IST",
        "plist_path": str(plist_path),
    }


def _render_plist_xml(plist_dict: Mapping[str, Any]) -> bytes:
    """Render macOS LaunchAgent XML plist without requiring pyexpat/plistlib."""
    def _render_val(v: Any, indent: str = "  ") -> str:
        if isinstance(v, bool):
            return f"{indent}<{'true' if v else 'false'}/>"
        if isinstance(v, int):
            return f"{indent}<integer>{v}</integer>"
        if isinstance(v, str):
            return f"{indent}<string>{xml_escape(v)}</string>"
        if isinstance(v, list):
            inner = "\n".join(_render_val(item, indent + "  ") for item in v)
            return f"{indent}<array>\n{inner}\n{indent}</array>"
        if isinstance(v, Mapping):
            lines = [f"{indent}<dict>"]
            for k, val in v.items():
                lines.append(f"{indent}  <key>{xml_escape(str(k))}</key>")
                lines.append(_render_val(val, indent + "  "))
            lines.append(f"{indent}</dict>")
            return "\n".join(lines)
        raise TypeError(f"Unsupported plist value type: {type(v)}")

    body = _render_val(plist_dict, "")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        f"{body}\n"
        "</plist>\n"
    )
    return xml.encode("utf-8")


def install_scheduler(
    *,
    repo_root: Path = REPO_ROOT,
    plist_path: Path = LAUNCHD_PLIST_PATH,
    bootstrap: bool = True,
) -> Dict[str, Any]:
    resolved_root = Path(repo_root).resolve()
    (resolved_root / "runtime_logs").mkdir(parents=True, exist_ok=True)
    plist_dict = build_eod_sync_plist(repo_root=resolved_root)
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = plist_path.with_suffix(".plist.tmp")
    tmp.write_bytes(_render_plist_xml(plist_dict))
    os.replace(tmp, plist_path)

    lint_res = subprocess.run(["plutil", "-lint", str(plist_path)], capture_output=True, text=True, check=False)
    bootstrapped = False
    if bootstrap and lint_res.returncode == 0:
        uid = os.getuid()
        subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist_path)], capture_output=True, check=False)
        bs = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)], capture_output=True, text=True, check=False)
        bootstrapped = bs.returncode == 0
    return {
        "installed": plist_path.is_file(),
        "lint_ok": lint_res.returncode == 0,
        "bootstrapped": bootstrapped,
        "plist_path": str(plist_path),
    }


def run_eod_sync(
    *,
    data_root: Optional[Path] = None,
    state_dir: Optional[Path] = None,
    log_dir: Optional[Path] = None,
    fetcher: Fetcher = _default_nse_fetch,
    max_retries: int = 2,
    backoff_seconds: float = 0.5,
    now_ist: Optional[datetime] = None,
    from_scheduler: bool = False,
    on_sync_complete: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Execute locked, bounded-retry, idempotent NSE EOD catch-up & validation.
    Writes into isolated candidate_34 without modifying original_10, candidate_30, or candidate_32.
    """
    root = Path(data_root) if data_root else resolve_research_data_root()
    sdir = Path(state_dir) if state_dir else (REPO_ROOT / "runtime_state")
    ldir = Path(log_dir) if log_dir else (REPO_ROOT / "runtime_logs")
    sdir.mkdir(parents=True, exist_ok=True)
    logger = _build_sync_logger(ldir / "eod_sync.log")

    lock_path = sdir / "eod_sync.lock"
    lock_fh = lock_path.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fh.close()
        return {"ok": False, "sync_state": "SYNCING", "reason": "Another EOD sync execution is already active."}

    try:
        archive_source, target_dir = _resolve_target_archive_dir(root)
        svc = PublicNseEodService(data_root=root, archive_subdir=target_dir.name)
        sync_state_path = sdir / "eod_sync_status.json"
        pre = svc.get_sync_status(archive_source=archive_source, sync_state_path=sync_state_path, now_ist=now_ist)
        missing = list(pre["missing_sessions"])

        attempt_ts = datetime.now(timezone.utc).isoformat()
        watermark = pre.get("last_validated_session_date")
        last_success_ts = pre.get("last_successful_fetch_at")
        last_error: Optional[str] = None
        sync_state = "UP TO DATE"
        requests_made = 0
        imported: List[str] = []
        pending_sessions: List[str] = []
        had_hard_failure = False
        had_not_published = False

        if not missing:
            logger.info("EOD sync check: archive %s is UP TO DATE through %s.", archive_source, watermark)
        else:
            sess_base = root / "prospective" / "sessions"
            for dt_str in missing:
                d_obj = date.fromisoformat(dt_str)
                ddmmyyyy = d_obj.strftime("%d%m%Y")
                yyyymmdd = d_obj.strftime("%Y%m%d")
                sess_dir = sess_base / dt_str
                sess_dir.mkdir(parents=True, exist_ok=True)

                urls = {
                    "idx": (
                        f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{ddmmyyyy}.csv",
                        sess_dir / f"ind_close_all_{ddmmyyyy}.csv",
                    ),
                    "cm": (
                        f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip",
                        sess_dir / f"BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip",
                    ),
                    "deliv": (
                        f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv",
                        sess_dir / f"sec_bhavdata_full_{ddmmyyyy}.csv",
                    ),
                }

                session_ok = False
                session_404 = False
                for attempt in range(max_retries + 1):
                    try:
                        metas: Dict[str, Dict[str, Any]] = {}
                        not_published = False
                        for kind, (u, dest) in urls.items():
                            requests_made += 1
                            meta = fetcher(u, dest)
                            metas[kind] = meta
                            if meta.get("status") == "NOT_FOUND_404":
                                not_published = True
                                session_404 = True
                                had_not_published = True
                                last_error = f"NSE EOD file not published yet (404) for {dt_str} ({kind})."
                                break
                            if meta.get("status") not in {"DOWNLOADED", "CACHED"}:
                                raise RuntimeError(meta.get("error") or f"Download failed for {kind} on {dt_str}")
                        if not_published:
                            break

                        idx_rows = _normalize_index_csv(Path(metas["idx"]["file"]), dt_str)
                        cm_rows = _normalize_cm_zip(Path(metas["cm"]["file"]), dt_str)
                        deliv_rows = _normalize_delivery_csv(Path(metas["deliv"]["file"]), dt_str)

                        _atomic_append_dedup_csv(
                            target_dir / "indices_daily.csv",
                            ["date", "index_name", "open", "high", "low", "close", "volume", "turnover_cr", "source_file"],
                            idx_rows,
                            date_col="date",
                            session_date=dt_str,
                        )
                        _atomic_append_dedup_csv(
                            target_dir / "cm_eq_isin_prospective.csv",
                            ["date", "isin", "symbol", "series", "open", "high", "low", "close", "prev_close", "volume", "turnover", "source_file"],
                            cm_rows,
                            date_col="date",
                            session_date=dt_str,
                        )
                        _atomic_append_dedup_csv(
                            target_dir / "delivery_prospective.csv",
                            ["session_date", "symbol", "series", "traded_qty", "deliverable_qty", "delivery_pct", "source_delivery_pct", "validation_status", "source_file", "source_format"],
                            deliv_rows,
                            date_col="session_date",
                            session_date=dt_str,
                        )

                        # Only advance contiguous watermark if no earlier session is still pending.
                        if not pending_sessions:
                            watermark = dt_str
                        last_success_ts = datetime.now(timezone.utc).isoformat()
                        imported.append(dt_str)
                        session_ok = True
                        logger.info("Synchronized & validated NSE EOD session %s into %s.", dt_str, target_dir.name)
                        break
                    except Exception as exc:
                        last_error = str(exc)
                        logger.warning("EOD sync attempt %d failed for %s: %s", attempt + 1, dt_str, exc)
                        if attempt < max_retries and backoff_seconds > 0:
                            time.sleep(backoff_seconds * (2 ** attempt))
                if not session_ok:
                    pending_sessions.append(dt_str)
                    if not session_404:
                        had_hard_failure = True

            if not pending_sessions and last_error is None:
                sync_state = "UP TO DATE"
            elif had_hard_failure:
                sync_state = "SYNC FAILED"
            elif had_not_published:
                sync_state = "WAITING FOR NSE PUBLICATION"
            else:
                sync_state = "MISSING SESSIONS"

        state_payload: Dict[str, Any] = {
            "last_fetch_attempt_at": attempt_ts,
            "last_successful_fetch_at": last_success_ts,
            "last_validated_session_date": watermark,
            "pending_sessions": pending_sessions,
            "last_error": last_error,
            "sync_state": sync_state,
        }
        if from_scheduler:
            state_payload["last_scheduler_execution"] = attempt_ts
        elif sync_state_path.exists():
            try:
                prev = json.loads(sync_state_path.read_text(encoding="utf-8"))
                if isinstance(prev, dict) and prev.get("last_scheduler_execution"):
                    state_payload["last_scheduler_execution"] = prev["last_scheduler_execution"]
            except Exception:
                pass

        tmp_state = sync_state_path.with_suffix(".json.tmp")
        tmp_state.write_text(json.dumps(state_payload, indent=2), encoding="utf-8")
        os.replace(tmp_state, sync_state_path)

        partial_recovery = bool(imported and pending_sessions)
        result: Dict[str, Any] = {
            "ok": sync_state == "UP TO DATE",
            "partial_recovery": partial_recovery,
            "sync_state": sync_state,
            "archive_source": archive_source,
            "archive_dir": str(target_dir),
            "imported_sessions": imported,
            "pending_sessions": pending_sessions,
            "remaining_missing_sessions": list(pending_sessions),
            "last_validated_session_date": watermark,
            "latest_imported_session_date": imported[-1] if imported else watermark,
            "requests_made": requests_made,
            "last_error": last_error,
        }
        should_capture = (
            on_sync_complete is not None
            and (len(imported) > 0 or (result["ok"] and last_error is None and watermark is not None))
        )
        if should_capture:
            try:
                cap = on_sync_complete(result)
                if isinstance(cap, dict) and partial_recovery:
                    cap = {
                        **cap,
                        "partial_recovery": True,
                        "pending_sessions": list(pending_sessions),
                    }
                result["journal_capture"] = cap
            except Exception as exc:
                logger.warning("Post-EOD recommendation capture failed: %s", exc)
                result["journal_capture"] = {"ok": False, "status": "FAILED", "error": str(exc)}
        return result
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fh.close()


def _run_standalone_post_sync_capture(
    sync_res: Dict[str, Any],
    *,
    state_dir: Path,
) -> Dict[str, Any]:
    """Instantiate TradeLensAppRuntime safely in standalone CLI mode and capture snapshots."""
    from backend.app.main import TradeLensAppRuntime

    archive_src = str(sync_res.get("archive_source") or "candidate_34")
    watermark = str(sync_res.get("last_validated_session_date") or "none")
    rt = TradeLensAppRuntime(state_dir=state_dir)
    return rt.capture_recommendation_snapshots(
        archive_source=archive_src,
        event_source="SCHEDULED_EOD_SYNC",
        generation_event_id=f"eod:{archive_src}:{watermark}",
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="TradeLens Automated NSE EOD Sync")
    parser.add_argument("action", choices=("run", "status", "install-scheduler"))
    args = parser.parse_args(argv)

    if args.action == "install-scheduler":
        print(json.dumps(install_scheduler(), indent=2))
        return 0
    if args.action == "status":
        root = resolve_research_data_root()
        src = "candidate_34" if (root / "prospective" / "archive" / "normalized_candidate_34").exists() else "candidate_32"
        sub = "normalized_candidate_34" if src == "candidate_34" else "normalized_candidate_32"
        svc = PublicNseEodService(data_root=root, archive_subdir=sub)
        st = svc.get_sync_status(archive_source=src, sync_state_path=REPO_ROOT / "runtime_state" / "eod_sync_status.json")
        st.update(inspect_scheduler_status())
        print(json.dumps(st, indent=2))
        return 0
    state_dir = REPO_ROOT / "runtime_state"
    res = run_eod_sync(
        from_scheduler=True,
        state_dir=state_dir,
        on_sync_complete=lambda sync_res: _run_standalone_post_sync_capture(
            sync_res, state_dir=state_dir
        ),
    )
    print(json.dumps(res, indent=2))
    cap_ok = (res.get("journal_capture") or {}).get("ok", True) if res.get("ok") else False
    return 0 if (res.get("ok") and cap_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
