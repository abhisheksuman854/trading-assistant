#!/usr/bin/env python3
"""
Isolated Daily Historical Dataset Acquisition & Validation Script (Office Mac).

Acquires official public NSE Index, NSE Cash Market (CM UDiFF BhavCopy), and
NSE F&O (FO UDiFF BhavCopy) daily files into /tmp/tradelens_public_data/daily_research/,
validates data integrity, and emits a machine-readable dataset_manifest.json.

Does NOT modify any production code, database, or repository datasets.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

def _default_research_root() -> Path:
    raw = str(os.environ.get("TRADELENS_RESEARCH_DATA_ROOT", "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "Library" / "Application Support" / "TradeLens AI" / "research"


TRANSFORMATION_VERSION = "1.0.0"
DEFAULT_OUT_DIR = _default_research_root() / "archive_502"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_url(url: str, dest: Path, pacing_sec: float = 0.20, retries: int = 2) -> Dict[str, Any]:
    if dest.exists() and dest.stat().st_size > 0:
        return {
            "status": "CACHED",
            "http_code": 200,
            "bytes": dest.stat().st_size,
            "sha256": sha256_file(dest),
            "retrieved_at": datetime.fromtimestamp(dest.stat().st_mtime, tz=timezone.utc).isoformat(),
        }

    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err = None
    for attempt in range(retries + 1):
        time.sleep(pacing_sec)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
                code = getattr(resp, "status", 200)
                if code == 200 and len(data) > 0:
                    dest.write_bytes(data)
                    return {
                        "status": "DOWNLOADED",
                        "http_code": code,
                        "bytes": len(data),
                        "sha256": sha256_file(dest),
                        "retrieved_at": datetime.now(timezone.utc).isoformat(),
                    }
                last_err = f"HTTP {code}, empty={len(data) == 0}"
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {
                    "status": "NOT_FOUND_404",
                    "http_code": 404,
                    "bytes": 0,
                    "sha256": None,
                    "retrieved_at": datetime.now(timezone.utc).isoformat(),
                }
            last_err = f"HTTPError {e.code}: {e.reason}"
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
        if attempt < retries:
            time.sleep(0.5 * (attempt + 1))

    return {
        "status": "FAILED",
        "http_code": None,
        "bytes": 0,
        "sha256": None,
        "error": last_err,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
    }


def validate_index_csv(path: Path, expected_date: date) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    rows_out: List[Dict[str, Any]] = []
    seen_keys = set()
    dup_keys = 0
    dash_ohlc = 0
    bad_ohlc = 0
    has_nifty50 = False
    has_banknifty = False
    columns: List[str] = []

    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        columns = list(reader.fieldnames or [])
        total = 0
        for row in reader:
            total += 1
            idx_name = (row.get("Index Name") or "").strip()
            idx_date = (row.get("Index Date") or "").strip()
            key = (idx_name, idx_date)
            if key in seen_keys:
                dup_keys += 1
            seen_keys.add(key)

            o_s = (row.get("Open Index Value") or "").strip()
            h_s = (row.get("High Index Value") or "").strip()
            l_s = (row.get("Low Index Value") or "").strip()
            c_s = (row.get("Closing Index Value") or "").strip()

            if o_s in ("", "-") or h_s in ("", "-") or l_s in ("", "-") or c_s in ("", "-"):
                dash_ohlc += 1
                continue

            try:
                o, h, l, c = float(o_s), float(h_s), float(l_s), float(c_s)
            except ValueError:
                bad_ohlc += 1
                continue

            if not (o > 0 and h >= l and l <= o <= h and l <= c <= h):
                bad_ohlc += 1
                continue

            if idx_name == "Nifty 50":
                has_nifty50 = True
            elif idx_name == "Nifty Bank":
                has_banknifty = True

            vol_s = (row.get("Volume") or "").strip()
            turn_s = (row.get("Turnover (Rs. Cr.)") or "").strip()
            pe_s = (row.get("P/E") or "").strip()
            pb_s = (row.get("P/B") or "").strip()
            dy_s = (row.get("Div Yield") or "").strip()

            rows_out.append({
                "date": expected_date.isoformat(),
                "index_name": idx_name,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "points_change": float(row["Points Change"]) if (row.get("Points Change") or "").strip() not in ("", "-") else None,
                "pct_change": float(row["Change(%)"]) if (row.get("Change(%)") or "").strip() not in ("", "-") else None,
                "volume": int(float(vol_s)) if vol_s not in ("", "-") else None,
                "turnover_cr": float(turn_s) if turn_s not in ("", "-") else None,
                "pe": float(pe_s) if pe_s not in ("", "-") else None,
                "pb": float(pb_s) if pb_s not in ("", "-") else None,
                "div_yield": float(dy_s) if dy_s not in ("", "-") else None,
            })

    stats = {
        "columns": columns,
        "total_rows": total,
        "valid_ohlc_rows": len(rows_out),
        "dash_or_missing_ohlc_rows": dash_ohlc,
        "bad_ohlc_rows": bad_ohlc,
        "duplicate_keys": dup_keys,
        "has_nifty50": has_nifty50,
        "has_banknifty": has_banknifty,
    }
    return stats, rows_out


def validate_cm_zip(path: Path, expected_date: date) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    eq_rows: List[Dict[str, Any]] = []
    seen_keys = set()
    dup_keys = 0
    zero_or_neg_ohlc = 0
    bad_ohlc = 0
    zero_vol = 0
    total = 0
    eq_total = 0
    columns: List[str] = []

    with zipfile.ZipFile(path, "r") as zf:
        csv_name = zf.namelist()[0]
        with zf.open(csv_name) as raw_f:
            reader = csv.DictReader(io.TextIOWrapper(raw_f, "utf-8", errors="replace"))
            columns = list(reader.fieldnames or [])
            for row in reader:
                total += 1
                sym = (row.get("TckrSymb") or "").strip()
                srs = (row.get("SctySrs") or "").strip()
                tdt = (row.get("TradDt") or "").strip()
                key = (sym, srs, tdt)
                if key in seen_keys:
                    dup_keys += 1
                seen_keys.add(key)

                o = float(row.get("OpnPric") or 0)
                h = float(row.get("HghPric") or 0)
                l = float(row.get("LwPric") or 0)
                c = float(row.get("ClsPric") or 0)
                vol = int(float(row.get("TtlTradgVol") or 0))
                val = float(row.get("TtlTrfVal") or 0)
                prev_c = float(row.get("PrvsClsgPric") or 0)

                if vol == 0:
                    zero_vol += 1
                if o <= 0 or h <= 0 or l <= 0 or c <= 0:
                    zero_or_neg_ohlc += 1
                elif not (h >= l and l <= o <= h and l <= c <= h):
                    bad_ohlc += 1

                if srs == "EQ":
                    eq_total += 1
                    eq_rows.append({
                        "date": tdt or expected_date.isoformat(),
                        "isin": (row.get("ISIN") or "").strip(),
                        "symbol": sym,
                        "series": srs,
                        "open": o,
                        "high": h,
                        "low": l,
                        "close": c,
                        "prev_close": prev_c,
                        "volume": vol,
                        "turnover": val,
                    })

    stats = {
        "columns": columns,
        "total_rows": total,
        "eq_rows": eq_total,
        "duplicate_keys": dup_keys,
        "zero_or_neg_ohlc": zero_or_neg_ohlc,
        "bad_ohlc_rows": bad_ohlc,
        "zero_volume_rows": zero_vol,
    }
    return stats, eq_rows


def validate_fo_zip(path: Path, expected_date: date) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    focus_rows: List[Dict[str, Any]] = []
    seen_keys = set()
    dup_keys = 0
    total = 0
    untraded_zero_vol = 0
    traded_rows = 0
    traded_bad_ohlc = 0
    traded_zero_open_anomaly = 0
    missing_oi = 0
    by_type: Dict[str, int] = {}
    columns: List[str] = []

    with zipfile.ZipFile(path, "r") as zf:
        csv_name = zf.namelist()[0]
        with zf.open(csv_name) as raw_f:
            reader = csv.DictReader(io.TextIOWrapper(raw_f, "utf-8", errors="replace"))
            columns = list(reader.fieldnames or [])
            for row in reader:
                total += 1
                inst = (row.get("FinInstrmTp") or "").strip()
                sym = (row.get("TckrSymb") or "").strip()
                exp = (row.get("XpryDt") or "").strip()
                strk = (row.get("StrkPric") or "").strip()
                opt = (row.get("OptnTp") or "").strip()
                tdt = (row.get("TradDt") or "").strip()

                by_type[inst] = by_type.get(inst, 0) + 1
                key = (inst, sym, exp, strk, opt, tdt)
                if key in seen_keys:
                    dup_keys += 1
                seen_keys.add(key)

                o = float(row.get("OpnPric") or 0)
                h = float(row.get("HghPric") or 0)
                l = float(row.get("LwPric") or 0)
                c = float(row.get("ClsPric") or 0)
                stl = float(row.get("SttlmPric") or 0)
                und = float(row.get("UndrlygPric") or 0)
                vol = int(float(row.get("TtlTradgVol") or 0))
                oi_s = (row.get("OpnIntrst") or "").strip()
                coi_s = (row.get("ChngInOpnIntrst") or "").strip()

                if oi_s == "":
                    missing_oi += 1
                oi = int(float(oi_s)) if oi_s != "" else 0
                coi = int(float(coi_s)) if coi_s != "" else 0

                if vol == 0:
                    untraded_zero_vol += 1
                else:
                    traded_rows += 1
                    if o <= 0 or h <= 0 or l <= 0:
                        traded_zero_open_anomaly += 1
                    elif not (h >= l and l <= o <= h and l <= c <= h):
                        traded_bad_ohlc += 1

                if sym in ("NIFTY", "BANKNIFTY") and inst in ("IDF", "IDO"):
                    focus_rows.append({
                        "date": tdt or expected_date.isoformat(),
                        "inst_type": inst,
                        "symbol": sym,
                        "expiry": exp,
                        "strike": float(strk) if strk else None,
                        "option_type": opt or None,
                        "open": o,
                        "high": h,
                        "low": l,
                        "close": c,
                        "settle_price": stl,
                        "underlying_price": und,
                        "volume": vol,
                        "oi": oi,
                        "change_in_oi": coi,
                    })

    stats = {
        "columns": columns,
        "total_rows": total,
        "by_instrument_type": by_type,
        "duplicate_keys": dup_keys,
        "untraded_zero_vol_rows": untraded_zero_vol,
        "traded_rows": traded_rows,
        "traded_zero_open_anomaly_rows": traded_zero_open_anomaly,
        "traded_bad_ohlc_rows": traded_bad_ohlc,
        "missing_oi_rows": missing_oi,
        "nifty_banknifty_rows": len(focus_rows),
    }
    return stats, focus_rows


def iter_weekdays(start: date, end: date) -> List[date]:
    days: List[date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def main() -> None:
    parser = argparse.ArgumentParser(description="Acquire and validate official NSE daily datasets.")
    parser.add_argument("--start-date", default="2026-08-03", help="YYYY-MM-DD")
    parser.add_argument("--end-date", default="2026-12-14", help="YYYY-MM-DD")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Output directory outside repo")
    parser.add_argument("--pacing", type=float, default=0.15, help="Seconds between HTTP requests")
    args = parser.parse_args()

    start_d = date.fromisoformat(args.start_date)
    end_d = date.fromisoformat(args.end_date)
    out_dir = Path(args.out_dir)
    raw_dir = out_dir / "raw"
    norm_dir = out_dir / "normalized"
    norm_dir.mkdir(parents=True, exist_ok=True)

    weekdays = iter_weekdays(start_d, end_d)
    manifest: Dict[str, Any] = {
        "manifest_version": TRANSFORMATION_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "date_range": {"start": start_d.isoformat(), "end": end_d.isoformat(), "weekdays_checked": len(weekdays)},
        "sources": {
            "nse_indices": "https://nsearchives.nseindia.com/content/indices/ind_close_all_{DDMMYYYY}.csv",
            "nse_cm": "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip",
            "nse_fo": "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{YYYYMMDD}_F_0000.csv.zip",
        },
        "summary": {},
        "sessions": [],
        "missing_or_holiday_dates": [],
        "failed_downloads": [],
    }

    all_idx_rows: List[Dict[str, Any]] = []
    all_cm_eq_rows: List[Dict[str, Any]] = []
    all_fo_focus_rows: List[Dict[str, Any]] = []

    valid_idx_sessions = 0
    valid_cm_sessions = 0
    valid_fo_sessions = 0
    schema_sets = {"idx": set(), "cm": set(), "fo": set()}

    for d in weekdays:
        ddmmyyyy = d.strftime("%d%m%Y")
        yyyymmdd = d.strftime("%Y%m%d")

        idx_url = f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{ddmmyyyy}.csv"
        cm_url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip"
        fo_url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip"

        idx_dest = raw_dir / "indices" / f"ind_close_all_{ddmmyyyy}.csv"
        cm_dest = raw_dir / "cm" / f"BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip"
        fo_dest = raw_dir / "fo" / f"BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip"

        idx_meta = fetch_url(idx_url, idx_dest, pacing_sec=args.pacing)
        if idx_meta["status"] == "NOT_FOUND_404":
            manifest["missing_or_holiday_dates"].append({"date": d.isoformat(), "reason": "INDEX_404_LIKELY_HOLIDAY"})
            continue
        if idx_meta["status"] == "FAILED":
            manifest["failed_downloads"].append({"date": d.isoformat(), "dataset": "nse_indices", "url": idx_url, "meta": idx_meta})
            continue

        cm_meta = fetch_url(cm_url, cm_dest, pacing_sec=args.pacing)
        fo_meta = fetch_url(fo_url, fo_dest, pacing_sec=args.pacing)

        session_rec: Dict[str, Any] = {"date": d.isoformat(), "datasets": {}}

        # Validate Index
        idx_stats, idx_rows = validate_index_csv(idx_dest, d)
        schema_sets["idx"].add(tuple(idx_stats["columns"]))
        all_idx_rows.extend(idx_rows)
        valid_idx_sessions += 1
        session_rec["datasets"]["nse_indices"] = {
            "url": idx_url,
            "file": str(idx_dest),
            **idx_meta,
            "validation": {k: v for k, v in idx_stats.items() if k != "columns"},
        }

        # Validate CM
        if cm_meta["status"] in ("DOWNLOADED", "CACHED"):
            cm_stats, cm_rows = validate_cm_zip(cm_dest, d)
            schema_sets["cm"].add(tuple(cm_stats["columns"]))
            all_cm_eq_rows.extend(cm_rows)
            valid_cm_sessions += 1
            session_rec["datasets"]["nse_cm"] = {
                "url": cm_url,
                "file": str(cm_dest),
                **cm_meta,
                "validation": {k: v for k, v in cm_stats.items() if k != "columns"},
            }
        else:
            manifest["failed_downloads"].append({"date": d.isoformat(), "dataset": "nse_cm", "url": cm_url, "meta": cm_meta})

        # Validate FO
        if fo_meta["status"] in ("DOWNLOADED", "CACHED"):
            fo_stats, fo_rows = validate_fo_zip(fo_dest, d)
            schema_sets["fo"].add(tuple(fo_stats["columns"]))
            all_fo_focus_rows.extend(fo_rows)
            valid_fo_sessions += 1
            session_rec["datasets"]["nse_fo"] = {
                "url": fo_url,
                "file": str(fo_dest),
                **fo_meta,
                "validation": {k: v for k, v in fo_stats.items() if k != "columns"},
            }
        else:
            manifest["failed_downloads"].append({"date": d.isoformat(), "dataset": "nse_fo", "url": fo_url, "meta": fo_meta})

        manifest["sessions"].append(session_rec)

    # Write normalized CSVs
    if all_idx_rows:
        idx_norm = norm_dir / "indices_daily.csv"
        with idx_norm.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(all_idx_rows[0].keys()))
            w.writeheader()
            w.writerows(all_idx_rows)

    if all_cm_eq_rows:
        cm_norm = norm_dir / "cm_eq_daily.csv"
        with cm_norm.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(all_cm_eq_rows[0].keys()))
            w.writeheader()
            w.writerows(all_cm_eq_rows)

    if all_fo_focus_rows:
        fo_norm = norm_dir / "fo_nifty_banknifty_daily.csv"
        with fo_norm.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(all_fo_focus_rows[0].keys()))
            w.writeheader()
            w.writerows(all_fo_focus_rows)

    manifest["summary"] = {
        "weekdays_checked": len(weekdays),
        "missing_or_holiday_dates_count": len(manifest["missing_or_holiday_dates"]),
        "valid_index_sessions": valid_idx_sessions,
        "valid_cm_sessions": valid_cm_sessions,
        "valid_fo_sessions": valid_fo_sessions,
        "failed_downloads_count": len(manifest["failed_downloads"]),
        "schema_variants": {k: len(v) for k, v in schema_sets.items()},
        "normalized_rows": {
            "indices_daily": len(all_idx_rows),
            "cm_eq_daily": len(all_cm_eq_rows),
            "fo_nifty_banknifty_daily": len(all_fo_focus_rows),
        },
    }

    manifest_path = out_dir / "dataset_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps(manifest["summary"], indent=2))


if __name__ == "__main__":
    main()
