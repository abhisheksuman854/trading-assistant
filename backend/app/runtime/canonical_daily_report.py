"""
Canonical Daily Research Report Generator for TradeLens AI.

Single source of truth for Markdown, PDF, Shareable PDF, Research ZIP,
Complete EOD + Research ZIP, and dashboard Copy/Preview outputs.
Strictly read-only over persisted paper-ledger and EOD manifest artifacts;
never recalculates signals, returns, or backtest metrics during export.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPORT_SCHEMA_VERSION = "2.0.0"
CONFIDENCE_INTERVAL_DISCLOSURE = (
    "Historical out-of-sample confidence intervals span zero. "
    "Strategy profitability is not statistically validated."
)
RESEARCH_ONLY_DISCLOSURE = "Research-only EOD paper tracking. Order execution is permanently disabled."


def _sha256_file(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _pdf_escape(text: str) -> str:
    safe = (
        text.replace("\u2014", "--")
        .replace("\u2013", "-")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u20b9", "INR ")
    )
    ascii_text = safe.encode("latin-1", "replace").decode("latin-1")
    return ascii_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_line(line: str, width: int = 90) -> List[str]:
    s = line.rstrip("\n")
    if len(s) <= width:
        return [s]
    out: List[str] = []
    while len(s) > width:
        cut = s.rfind(" ", 0, width + 1)
        if cut <= 20:
            cut = width
        out.append(s[:cut].rstrip())
        s = "  " + s[cut:].lstrip()
    if s:
        out.append(s)
    return out


def render_canonical_pdf(report: Dict[str, Any], md_lines: List[str]) -> bytes:
    """
    Pure-Python PDF 1.4 renderer with repeated page headers, footers,
    page numbers, and clean word-wrapping (zero external dependencies).
    """
    wrapped: List[str] = []
    for raw in md_lines:
        wrapped.extend(_wrap_line(raw, width=90))

    per_page = 44
    pages = [wrapped[i : i + per_page] for i in range(0, max(1, len(wrapped)), per_page)]

    ident = report["identification"]
    header_title = f"TradeLens AI | {ident['report_id']} | Data-Through: {ident['data_through_date']}"
    footer_text = f"{RESEARCH_ONLY_DISCLOSURE} | Schema v{ident['report_schema_version']}"

    objects: List[bytes] = []
    page_ids = [5 + idx * 2 for idx in range(len(pages))]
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

        cmds = [
            "BT",
            "/F2 10 Tf",
            "44 760 Td",
            f"({_pdf_escape(header_title)}) Tj",
            "/F1 8.5 Tf",
            "0 -18 Td",
        ]
        for line in page_lines:
            if line.startswith("## ") or line.startswith("# "):
                cmds.append("/F2 9.5 Tf")
                cmds.append(f"({_pdf_escape(line.lstrip('# ').strip())}) Tj")
                cmds.append("/F1 8.5 Tf")
            else:
                cmds.append(f"({_pdf_escape(line)}) Tj")
            cmds.append("0 -14 Td")
        cmds.extend([
            "ET",
            "BT",
            "/F1 8 Tf",
            "44 30 Td",
            f"({_pdf_escape(footer_text)}   |   Page {p_idx + 1} of {len(pages)}) Tj",
            "ET",
        ])
        stream_data = "\n".join(cmds).encode("latin-1")
        objects.append(
            f"<< /Length {len(stream_data)} >>\nstream\n".encode("latin-1")
            + stream_data
            + b"\nendstream"
        )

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


def _load_nifty_day_metrics(indices_csv: Path, session_date: str) -> Dict[str, Any]:
    if not indices_csv.exists():
        return {"available": False}
    rows: List[Dict[str, str]] = []
    with indices_csv.open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("index_name", "").strip() == "Nifty 50":
                rows.append(r)
    rows.sort(key=lambda r: r["date"])
    idx = next((i for i, r in enumerate(rows) if r["date"] == session_date), None)
    if idx is None:
        return {"available": False}
    cur = rows[idx]
    prev_close = float(rows[idx - 1]["close"]) if idx > 0 else None
    cur_close = float(cur["close"])
    pct_chg = cur.get("pct_change")
    if pct_chg in (None, "", "-") and prev_close and prev_close > 0:
        pct_val: Optional[float] = round((cur_close - prev_close) / prev_close * 100.0, 2)
    elif pct_chg not in (None, "", "-"):
        pct_val = float(pct_chg)
    else:
        pct_val = None
    def _opt_float(key: str) -> Any:
        val = cur.get(key)
        if val in (None, "", "-"):
            return "UNAVAILABLE"
        return float(val)

    return {
        "available": True,
        "open": _opt_float("open"),
        "high": _opt_float("high"),
        "low": _opt_float("low"),
        "close": cur_close,
        "pct_change": pct_val,
    }


def _extract_bootstrap_ci(wf: Dict[str, Any], c_oos: Dict[str, Any]) -> str:
    """Loads block-bootstrap CI strictly from benchmark JSON; never fabricates values."""
    candidates = [
        wf.get("bootstrap_95pct_ci", {}).get("C_Baseline_Uptrend")
        if isinstance(wf.get("bootstrap_95pct_ci"), dict)
        else None,
        wf.get("block_bootstrap_ci", {}).get("C_Baseline_Uptrend")
        if isinstance(wf.get("block_bootstrap_ci"), dict)
        else None,
        c_oos.get("bootstrap_95pct_ci"),
        c_oos.get("block_bootstrap_ci"),
    ]
    for entry in candidates:
        if isinstance(entry, str) and entry.strip():
            return entry.strip()
        if isinstance(entry, dict):
            ci = entry.get("total_return_pct_ci") or entry.get("ci_95") or entry.get("interval")
            if (
                isinstance(ci, (list, tuple))
                and len(ci) == 2
                and all(isinstance(v, (int, float)) for v in ci)
            ):
                base = f"[{float(ci[0]):+.2f}%, {float(ci[1]):+.2f}%]"
                details: List[str] = []
                if isinstance(entry.get("method"), str) and entry["method"].strip():
                    details.append(entry["method"].strip())
                if isinstance(entry.get("iterations"), int):
                    details.append(f"n={entry['iterations']}")
                elif isinstance(entry.get("n_bootstrap"), int):
                    details.append(f"n={entry['n_bootstrap']}")
                return f"{base} ({', '.join(details)})" if details else base
    return "UNAVAILABLE"


def _load_historical_benchmark(wf_json_path: Path) -> Dict[str, Any]:
    if not wf_json_path.exists():
        return {"available": False}
    wf = json.loads(wf_json_path.read_text(encoding="utf-8"))
    c_oos = wf.get("continuous_oos", {}).get("C_Baseline_Uptrend")
    cost_sens = wf.get("cost_sensitivity", {}).get("C_Baseline_Uptrend", {})
    if not c_oos:
        return {"available": False}
    warmup = wf.get("warmup") if isinstance(wf.get("warmup"), dict) else {}
    max_dd = c_oos.get("portfolio_max_drawdown_pct")
    return {
        "available": True,
        "sessions_total": wf.get("sessions_total") if wf.get("sessions_total") is not None else "UNAVAILABLE",
        "warmup_start": warmup.get("start_date") or "UNAVAILABLE",
        "warmup_end": warmup.get("end_date") or "UNAVAILABLE",
        "oos_start": c_oos.get("start_date") or "UNAVAILABLE",
        "oos_end": c_oos.get("end_date") or "UNAVAILABLE",
        "oos_sessions": c_oos.get("sessions") if c_oos.get("sessions") is not None else "UNAVAILABLE",
        "closed_trades": c_oos.get("closed_trades") if c_oos.get("closed_trades") is not None else "UNAVAILABLE",
        "win_rate_pct": c_oos.get("win_rate_pct") if c_oos.get("win_rate_pct") is not None else "UNAVAILABLE",
        "profit_factor": c_oos.get("profit_factor") if c_oos.get("profit_factor") is not None else "UNAVAILABLE",
        "portfolio_return_pct": (
            c_oos.get("portfolio_return_pct") if c_oos.get("portfolio_return_pct") is not None else "UNAVAILABLE"
        ),
        "max_drawdown_pct": max_dd if max_dd is not None else "UNAVAILABLE",
        "cost_bps": 10,
        "block_bootstrap_ci": _extract_bootstrap_ci(wf, c_oos),
        "cost_sensitivity": cost_sens,
    }


def build_canonical_daily_report(
    session_date: str,
    ledger_entry: Dict[str, Any],
    manifest_session: Optional[Dict[str, Any]],
    indices_csv: Path,
    cm_isin_csv: Path,
    frozen_config_path: Path,
    validation_report_path: Path,
    walk_forward_json_path: Path,
    report_version: str = "2.0.0",
    generated_at_utc: Optional[str] = None,
) -> Dict[str, Any]:
    """Assembles the single canonical report dict from persisted artifacts only."""
    gen_ts = generated_at_utc or datetime.now(timezone.utc).isoformat()
    s_hash = _sha256_file(frozen_config_path) or ledger_entry.get("strategy_hash") or "UNAVAILABLE"
    cfg = json.loads(frozen_config_path.read_text(encoding="utf-8")) if frozen_config_path.exists() else {}

    ds = (manifest_session or {}).get("datasets", {})
    idx_meta = ds.get("nse_indices", {})
    cm_meta = ds.get("nse_cm", {})
    fo_meta = ds.get("nse_fo", {})

    idx_ok = bool(idx_meta.get("file") and Path(idx_meta["file"]).exists() and idx_meta.get("status") in ("DOWNLOADED", "CACHED"))
    cm_ok = bool(cm_meta.get("file") and Path(cm_meta["file"]).exists() and cm_meta.get("status") in ("DOWNLOADED", "CACHED"))
    fo_ok = bool(fo_meta.get("file") and Path(fo_meta["file"]).exists() and fo_meta.get("status") in ("DOWNLOADED", "CACHED"))

    if idx_ok and cm_ok and fo_ok:
        val_status = "EOD_VALIDATED"
    elif idx_ok and cm_ok and not fo_ok:
        val_status = "EOD_VALIDATED_NO_FO"
    else:
        val_status = "EOD_INCOMPLETE_OR_UNAVAILABLE"

    nifty_day = _load_nifty_day_metrics(indices_csv, session_date)
    hist_bench = _load_historical_benchmark(walk_forward_json_path)

    u = ledger_entry.get("universe_reconciliation", {})
    p10 = ledger_entry.get("portfolio_10bps", {})
    open_pos = ledger_entry.get("open_positions", [])
    closed_today = ledger_entry.get("exits", [])
    ca_flagged = [p for p in open_pos if p.get("ca_flagged")]
    init_cap = cfg.get("portfolio", {}).get("initial_capital_inr", 1000000.0)

    accepted = ledger_entry.get("accepted_signals", [])
    rejected = ledger_entry.get("rejected_regime_signals", [])
    regime = ledger_entry.get("market_regime", "UNAVAILABLE")
    decision = ledger_entry.get("trade_decision", "UNAVAILABLE")

    explanation = (
        f"Nifty 50 causal k=2 regime is {regime}; strategy requires UPTREND, so all {len(rejected)} raw breakout(s) were rejected."
        if decision == "NO TRADE" and rejected
        else f"Nifty 50 causal k=2 regime is {regime}; {len(accepted)} breakout signal(s) qualified."
        if accepted
        else f"Nifty 50 causal k=2 regime is {regime}; no raw breakouts occurred."
    )

    return {
        "identification": {
            "report_id": f"TRADELENS-DAILY-{session_date}",
            "session_date": session_date,
            "generated_at_utc": gen_ts,
            "data_through_date": session_date,
            "strategy_id": ledger_entry.get("strategy_id", "C_Baseline_Uptrend"),
            "strategy_version": ledger_entry.get("strategy_version", "1.0.0-frozen"),
            "strategy_hash": s_hash,
            "report_schema_version": REPORT_SCHEMA_VERSION,
            "report_version": report_version,
            "data_source_provenance": "Official NSE Daily Indices & NSE CM UDiFF BhavCopy",
            "validation_status": val_status,
        },
        "market_overview": {
            **nifty_day,
            "regime": regime,
            "regime_methodology": "Nifty 50 causal k=2 confirmed swing highs/lows (0.1% hysteresis, 2-bar transition window)",
            "decision": decision,
            "explanation": explanation,
        },
        "universe_and_screening": {
            "valid_eq_isins": u.get("total_valid_eq_isins", "UNAVAILABLE"),
            "excluded_insufficient_history": u.get("excluded_insufficient_history", "UNAVAILABLE"),
            "excluded_ca_suspended": u.get("excluded_ca_suspended", "UNAVAILABLE"),
            "eligible_count": u.get("eligible_18_of_20_isins", "UNAVAILABLE"),
            "top_100_scanned": u.get("selected_isins_scanned", "UNAVAILABLE"),
            "methodology": "Top-100 NSE EQ ISINs by trailing 20-session average turnover (>=18/20 sessions, no active CA suspension).",
        },
        "signal_analysis": {
            "raw_count": ledger_entry.get("raw_breakout_signals_count", len(accepted) + len(rejected)),
            "accepted": accepted,
            "rejected": rejected,
        },
        "paper_portfolio": {
            "initial_reference_equity_inr": init_cap,
            "current_equity_inr": p10.get("equity_inr", "UNAVAILABLE"),
            "cash_inr": p10.get("cash_inr", "UNAVAILABLE"),
            "realized_pnl_today_inr": p10.get("realized_pnl_today_inr", "UNAVAILABLE"),
            "unrealized_pnl_inr": "UNRELIABLE_CA_REVIEW_REQUIRED" if ca_flagged else p10.get("unrealized_pnl_inr", "UNAVAILABLE"),
            "open_positions_count": len(open_pos),
            "closed_today_count": len(closed_today),
            "unresolved_ca_positions_count": len(ca_flagged),
            "exposure_pct": p10.get("exposure_pct", "UNAVAILABLE"),
            "drawdown_note": "NOT_CALCULABLE (single-session / insufficient closed-trade series)" if not closed_today else "See cumulative paper state",
        },
        "historical_benchmark": hist_bench,
        "prospective_observations": {
            "session_date": session_date,
            "regime": regime,
            "decision": decision,
            "signals_generated": ledger_entry.get("raw_breakout_signals_count", 0),
            "accepted_count": len(accepted),
            "rejected_count": len(rejected),
            "paper_equity_inr": p10.get("equity_inr", "UNAVAILABLE"),
            "open_count": len(open_pos),
            "closed_today_count": len(closed_today),
        },
        "provenance": {
            "nse_index_csv": {
                "status": "AVAILABLE, subject to validation" if idx_ok else "UNAVAILABLE",
                "sha256": idx_meta.get("sha256"),
                "retrieved_at": idx_meta.get("retrieved_at"),
                "url": idx_meta.get("url"),
            },
            "nse_cm_bhavcopy": {
                "status": "AVAILABLE, subject to validation" if cm_ok else "UNAVAILABLE",
                "sha256": cm_meta.get("sha256"),
                "retrieved_at": cm_meta.get("retrieved_at"),
                "url": cm_meta.get("url"),
            },
            "nse_fo_bhavcopy": {
                "status": "AVAILABLE, subject to validation" if fo_ok else "UNAVAILABLE — HTTP 404",
                "sha256": fo_meta.get("sha256"),
                "retrieved_at": fo_meta.get("retrieved_at"),
                "url": fo_meta.get("url"),
            },
            "normalized_index": {"status": "AVAILABLE" if indices_csv.exists() else "UNAVAILABLE", "sha256": _sha256_file(indices_csv)},
            "normalized_cm_isin": {"status": "AVAILABLE" if cm_isin_csv.exists() else "UNAVAILABLE", "sha256": _sha256_file(cm_isin_csv)},
            "validation_report": {"status": "AVAILABLE" if validation_report_path.exists() else "UNAVAILABLE", "sha256": _sha256_file(validation_report_path)},
            "dataset_manifest": {"status": "AVAILABLE" if manifest_session else "UNAVAILABLE"},
        },
    }


def render_canonical_markdown(rep: Dict[str, Any]) -> str:
    """Renders the canonical 9-section Markdown report (zero internal filesystem paths)."""
    ident = rep["identification"]
    mkt = rep["market_overview"]
    uni = rep["universe_and_screening"]
    sig = rep["signal_analysis"]
    port = rep["paper_portfolio"]
    hist = rep["historical_benchmark"]
    prosp = rep["prospective_observations"]
    prov = rep["provenance"]

    lines: List[str] = [
        f"# TradeLens AI — Daily Research Report ({ident['session_date']})",
        "",
        "## A. Report Identification",
        f"- **Report ID:** `{ident['report_id']}`",
        f"- **Trading Session Date:** `{ident['session_date']}`",
        f"- **Generation Timestamp (UTC):** `{ident['generated_at_utc']}`",
        f"- **Data-Through Date:** `{ident['data_through_date']}`",
        f"- **Strategy:** `{ident['strategy_id']}` (`{ident['strategy_version']}`)",
        f"- **Frozen Configuration SHA-256:** `{ident['strategy_hash']}`",
        f"- **Report Schema / Version:** `v{ident['report_schema_version']}` (`{ident['report_version']}`)",
        f"- **Data-Source Provenance:** {ident['data_source_provenance']}",
        f"- **Validation Status:** `{ident['validation_status']}`",
        "",
        "## B. Market Overview",
    ]
    if mkt.get("available"):
        pct_str = f"{mkt['pct_change']:+.2f}%" if mkt.get("pct_change") is not None else "UNAVAILABLE"
        lines.append(
            f"- **NIFTY 50 OHLC:** Open `{mkt['open']}` | High `{mkt['high']}` | Low `{mkt['low']}` | Close `{mkt['close']}` (Daily Change: `{pct_str}`)"
        )
    else:
        lines.append("- **NIFTY 50 OHLC:** `UNAVAILABLE`")
    lines.extend([
        f"- **Market Regime:** **`{mkt['regime']}`**",
        f"- **Regime Methodology:** {mkt['regime_methodology']}",
        f"- **Trading Decision:** **`{mkt['decision']}`**",
        f"- **Explanation:** {mkt['explanation']}",
        "",
        "## C. Universe and Screening",
        f"- **Valid EQ ISINs:** `{uni['valid_eq_isins']}`",
        f"- **Excluded (Insufficient History <18/20):** `{uni['excluded_insufficient_history']}`",
        f"- **Excluded (Corporate-Action Suspension):** `{uni['excluded_ca_suspended']}`",
        f"- **Eligible Universe Count:** `{uni['eligible_count']}`",
        f"- **Top-100 Scanned Count:** `{uni['top_100_scanned']}`",
        f"- **Eligibility Methodology:** {uni['methodology']}",
        "",
        "## D. Signal Analysis",
        f"- **Raw Breakout Candidates:** `{sig['raw_count']}`",
        "",
        "### Accepted Candidates",
    ])
    if not sig["accepted"]:
        lines.append("- None (`0` accepted).")
    else:
        lines.append("| Symbol | ISIN | Signal Date | Breakout Condition | Regime | Status |")
        lines.append("|---|---|---|---|---|---|")
        for s in sig["accepted"]:
            brk = f"Close {s['close']} > {s['breakout_level']}" if ("close" in s and "breakout_level" in s) else "UNAVAILABLE"
            lines.append(f"| {s.get('symbol', 'UNAVAILABLE')} | {s.get('isin', 'UNAVAILABLE')} | {s.get('signal_date', 'UNAVAILABLE')} | {brk} | {s.get('regime', 'UNAVAILABLE')} | ACCEPTED |")

    lines.extend(["", "### Rejected Candidates"])
    if not sig["rejected"]:
        lines.append("- None (`0` rejected).")
    else:
        lines.append("| Symbol | ISIN | Signal Date | Breakout Condition | Regime | Decision |")
        lines.append("|---|---|---|---|---|---|")
        for s in sig["rejected"]:
            reason = s.get("rejected_reason", "REJECTED")
            brk = f"Close {s['close']} > {s['breakout_level']}" if ("close" in s and "breakout_level" in s) else "UNAVAILABLE"
            lines.append(f"| {s.get('symbol', 'UNAVAILABLE')} | {s.get('isin', 'UNAVAILABLE')} | {s.get('signal_date', 'UNAVAILABLE')} | {brk} | {s.get('regime', 'UNAVAILABLE')} | REJECTED — {reason} |")

    init_eq = f"INR {port['initial_reference_equity_inr']:,.2f}" if isinstance(port["initial_reference_equity_inr"], (int, float)) else str(port["initial_reference_equity_inr"])
    cur_eq = f"INR {port['current_equity_inr']:,.2f}" if isinstance(port["current_equity_inr"], (int, float)) else str(port["current_equity_inr"])
    rz = f"INR {port['realized_pnl_today_inr']:,.2f}" if isinstance(port["realized_pnl_today_inr"], (int, float)) else str(port["realized_pnl_today_inr"])
    urz = f"INR {port['unrealized_pnl_inr']:,.2f}" if isinstance(port["unrealized_pnl_inr"], (int, float)) else str(port["unrealized_pnl_inr"])

    lines.extend([
        "",
        "## E. Paper Portfolio",
        f"- **Initial / Reference Paper Equity:** `{init_eq}` *(baseline reference capital, not daily profit or return)*",
        f"- **Current Paper Equity:** `{cur_eq}`",
        f"- **Realized P&L (Session):** `{rz}` | **Unrealized P&L:** `{urz}`",
        f"- **Open Positions:** `{port['open_positions_count']}` | **Closed Today:** `{port['closed_today_count']}` | **Unresolved CA Positions:** `{port['unresolved_ca_positions_count']}`",
        f"- **Portfolio Exposure:** `{port['exposure_pct']}%` | **Drawdown:** `{port['drawdown_note']}`",
        "",
        "## F. Historical Benchmark (Separate Historical Backtest — Not Prospective Paper Performance)",
    ])
    if hist.get("available"):
        cs = hist.get("cost_sensitivity", {})
        cs_str = ", ".join(f"{k}: {v.get('portfolio_return_pct')}%" for k, v in cs.items()) if cs else "UNAVAILABLE"
        lines.extend([
            f"- **Historical Sample:** `{hist['sessions_total']}` sessions (Warm-up `{hist['warmup_start']}`..`{hist['warmup_end']}`, OOS `{hist['oos_start']}`..`{hist['oos_end']}`, `{hist['oos_sessions']}` OOS sessions)",
            f"- **Closed Trades:** `{hist['closed_trades']}` | **Win Rate:** `{hist['win_rate_pct']}%` | **Profit Factor:** `{hist['profit_factor']}`",
            f"- **Portfolio Return (10 bps):** `{hist['portfolio_return_pct']}%` | **Max Drawdown:** `{hist['max_drawdown_pct']}%`",
            f"- **Block-Bootstrap 95% CI:** `{hist['block_bootstrap_ci']}`",
            f"- **Cost Sensitivity:** `{cs_str}`",
        ])
    else:
        lines.append("- **Historical Benchmark:** `UNAVAILABLE`")
    lines.append(f"- **Statistical Disclosure:** {CONFIDENCE_INTERVAL_DISCLOSURE}")

    lines.extend([
        "",
        "## G. Prospective Paper Observations",
        f"- **Session Date:** `{prosp['session_date']}` | **Market Regime:** `{prosp['regime']}` | **Decision:** `{prosp['decision']}`",
        f"- **Signals Generated:** `{prosp['signals_generated']}` | **Accepted:** `{prosp['accepted_count']}` | **Rejected:** `{prosp['rejected_count']}`",
        f"- **Paper Equity:** `{cur_eq}` | **Open:** `{prosp['open_count']}` | **Closed Today:** `{prosp['closed_today_count']}`",
        "- *Note: A single NO TRADE session does not constitute evidence of strategy profitability or accuracy.*",
        "",
        "## H. Data Provenance and Availability",
        f"- **NSE Index CSV:** `{prov['nse_index_csv']['status']}` | SHA-256: `{prov['nse_index_csv']['sha256']}` | Retrieved: `{prov['nse_index_csv']['retrieved_at']}` | URL: `{prov['nse_index_csv']['url']}`",
        f"- **NSE CM UDiFF BhavCopy:** `{prov['nse_cm_bhavcopy']['status']}` | SHA-256: `{prov['nse_cm_bhavcopy']['sha256']}` | Retrieved: `{prov['nse_cm_bhavcopy']['retrieved_at']}` | URL: `{prov['nse_cm_bhavcopy']['url']}`",
        f"- **NSE F&O UDiFF BhavCopy:** `{prov['nse_fo_bhavcopy']['status']}` | SHA-256: `{prov['nse_fo_bhavcopy']['sha256']}` | Retrieved: `{prov['nse_fo_bhavcopy']['retrieved_at']}` | URL: `{prov['nse_fo_bhavcopy']['url']}`",
        f"- **Normalized Index Data:** `{prov['normalized_index']['status']}` (SHA-256: `{prov['normalized_index']['sha256']}`)",
        f"- **Normalized CM ISIN Data:** `{prov['normalized_cm_isin']['status']}` (SHA-256: `{prov['normalized_cm_isin']['sha256']}`)",
        f"- **Validation Report:** `{prov['validation_report']['status']}` (SHA-256: `{prov['validation_report']['sha256']}`)",
        f"- **Dataset Manifest:** `{prov['dataset_manifest']['status']}`",
        "",
        "## I. Methodology and Disclosures",
        "- **Universe & Breakout:** Top-100 NSE EQ ISINs by trailing 20d turnover (>=18/20 sessions); breakout when `Close[t] > max(High[t-20:t])`.",
        "- **Regime & Execution:** Nifty 50 `k=2` confirmed pivots (`UPTREND` required); entry at next-session `Open[t+1]`, `ATR(14)` SMA, `SL = Entry - 1*ATR`, `Target = Entry + 2*ATR`, `10`-session horizon, gap-through fills at `Open`, stop-first on same-bar touch, `10 bps` base cost.",
        "- **Corporate Actions:** Causal detection (`>35%` overnight jump) suspends new signals for `>=20` clean post-event sessions and flags open positions for manual review without inferring adjustment factors.",
        f"- **Execution Disclosure:** {RESEARCH_ONLY_DISCLOSURE}",
        "- **Performance Disclosure:** Historical results do not guarantee future performance.",
    ])
    return "\n".join(lines) + "\n"
