"""Explicit allow-list of read-only research tools for the TradeLens AI agent.

Every tool wraps existing read-only `ResearchExportService` methods
(`get_research_status`, `get_canonical_report`) and never executes strategies,
downloads data, mutates state, or places orders.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.app.runtime.research_exports import ResearchExportService

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class ToolSpec:
    """Contract describing an approved, read-only research tool."""

    name: str
    description: str
    input_contract: Dict[str, Any]
    output_contract: Dict[str, Any]
    read_only: bool
    handler: Callable[[Dict[str, Any]], Dict[str, Any]]


def _resolve_target_date(service: ResearchExportService, args: Dict[str, Any]) -> Tuple[Optional[str], Dict[str, Any]]:
    status = service.get_research_status()
    req_date = args.get("date") or status.get("latest_research_date")
    return (str(req_date) if req_date else None), status


def is_valid_calendar_date(date_str: str) -> bool:
    """Return True only if date_str is a real YYYY-MM-DD calendar date."""
    if not isinstance(date_str, str) or not _DATE_RE.fullmatch(date_str.strip()):
        return False
    try:
        datetime.strptime(date_str.strip(), "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _validate_date_arg(args: Dict[str, Any], *, strict_calendar: bool = False) -> Optional[str]:
    if not isinstance(args, dict):
        return "Tool arguments must be a JSON object."
    unknown = set(args.keys()) - {"date"}
    if unknown:
        return f"Unsupported argument(s): {sorted(unknown)}"
    d = args.get("date")
    if d is not None:
        if not isinstance(d, str) or not _DATE_RE.fullmatch(d.strip()):
            return f"Invalid 'date' argument: expected YYYY-MM-DD, got {d!r}"
        if strict_calendar and not is_valid_calendar_date(d):
            return f"Invalid calendar date: {d!r} is not a valid calendar date."
    return None


class ResearchToolRegistry:
    """Allow-list registry of read-only research tools."""

    def __init__(self, service: ResearchExportService, *, is_synthetic: bool = False) -> None:
        self.service = service
        self.is_synthetic = is_synthetic
        self._tools: Dict[str, ToolSpec] = {
            "get_market_regime": ToolSpec(
                name="get_market_regime",
                description=(
                    "Answers questions about market classification (UPTREND, SIDEWAYS, DOWNTREND, TRANSITION) "
                    "and whether the overall trading decision is TRADE or NO TRADE. "
                    "Returns session_date, regime, decision, explanation, and validation_status. "
                    "SELECT ONLY this tool for regime, UPTREND/SIDEWAYS, or TRADE/NO TRADE questions. "
                    "DO NOT select this tool for stock signal counts, rejected symbols, or missing dataset/hash checks. "
                    "Arguments: optional 'date' (YYYY-MM-DD); omit if not explicitly specified."
                ),
                input_contract={"required": [], "optional": ["date (YYYY-MM-DD)"], "allowed_keys": ["date"]},
                output_contract={
                    "session_date": "str",
                    "regime": "str",
                    "decision": "str",
                    "explanation": "str",
                    "validation_status": "str",
                    "read_only": "bool",
                    "synthetic": "bool",
                },
                read_only=True,
                handler=self._get_market_regime,
            ),
            "get_signal_summary": ToolSpec(
                name="get_signal_summary",
                description=(
                    "Answers questions about accepted/rejected breakout signal counts, rejected stock symbols, and rejection reasons. "
                    "Returns session_date, raw_count, accepted_count, rejected_count, accepted, and rejected lists. "
                    "SELECT ONLY this tool for signal counts, symbol lists, or why signals were accepted/rejected. "
                    "DO NOT select this tool for NIFTY regime classification, TRADE/NO TRADE decisions, or file freshness checks. "
                    "Arguments: optional 'date' (YYYY-MM-DD); omit if not explicitly specified."
                ),
                input_contract={"required": [], "optional": ["date (YYYY-MM-DD)"], "allowed_keys": ["date"]},
                output_contract={
                    "session_date": "str",
                    "raw_count": "int|str",
                    "accepted_count": "int",
                    "rejected_count": "int",
                    "accepted": "list",
                    "rejected": "list",
                    "validation_status": "str",
                    "read_only": "bool",
                    "synthetic": "bool",
                },
                read_only=True,
                handler=self._get_signal_summary,
            ),
            "get_data_freshness": ToolSpec(
                name="get_data_freshness",
                description=(
                    "Answers questions about EOD data freshness, latest EOD/research date, validation status, frozen strategy hash, and missing datasets (such as F&O BhavCopy). "
                    "Returns latest_eod_date, latest_research_date, eod_status, analysis_status, strategy_hash, and missing_datasets. "
                    "SELECT ONLY this tool for data availability, freshness, missing files, or strategy hash questions. "
                    "DO NOT select this tool for market regime or signal counts. "
                    "Arguments: optional 'date' (YYYY-MM-DD); omit if not explicitly specified."
                ),
                input_contract={"required": [], "optional": ["date (YYYY-MM-DD)"], "allowed_keys": ["date"]},
                output_contract={
                    "latest_eod_date": "Optional[str]",
                    "latest_research_date": "Optional[str]",
                    "eod_status": "str",
                    "analysis_status": "str",
                    "strategy_hash": "str",
                    "missing_datasets": "list[str]",
                    "read_only": "bool",
                    "synthetic": "bool",
                },
                read_only=True,
                handler=self._get_data_freshness,
            ),
        }

    def list_tools(self) -> List[Dict[str, Any]]:
        """Return metadata for all allow-listed tools."""
        return [
            {
                "name": t.name,
                "description": t.description,
                "input_contract": t.input_contract,
                "output_contract": t.output_contract,
                "read_only": t.read_only,
            }
            for t in self._tools.values()
        ]

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(name)

    def validate_args(self, name: str, args: Dict[str, Any], *, strict_calendar: bool = False) -> Optional[str]:
        if name not in self._tools:
            return f"Tool '{name}' is not in the allow-list."
        return _validate_date_arg(args, strict_calendar=strict_calendar)

    def _get_market_regime(self, args: Dict[str, Any]) -> Dict[str, Any]:
        target_date, _ = _resolve_target_date(self.service, args)
        if not target_date:
            raise FileNotFoundError("No eligible research session date is available.")
        rep = self.service.get_canonical_report(target_date)
        ident = rep.get("identification") or {}
        mkt = rep.get("market_overview") or {}
        return {
            "session_date": ident.get("session_date", target_date),
            "regime": mkt.get("regime", "UNAVAILABLE"),
            "decision": mkt.get("decision", "UNAVAILABLE"),
            "explanation": mkt.get("explanation", "UNAVAILABLE"),
            "validation_status": ident.get("validation_status", "UNAVAILABLE"),
            "read_only": True,
            "synthetic": self.is_synthetic,
        }

    def _get_signal_summary(self, args: Dict[str, Any]) -> Dict[str, Any]:
        target_date, _ = _resolve_target_date(self.service, args)
        if not target_date:
            raise FileNotFoundError("No eligible research session date is available.")
        rep = self.service.get_canonical_report(target_date)
        ident = rep.get("identification") or {}
        sig = rep.get("signal_analysis") or {}
        accepted = list(sig.get("accepted") or [])
        rejected = list(sig.get("rejected") or [])
        return {
            "session_date": ident.get("session_date", target_date),
            "raw_count": sig.get("raw_count", len(accepted) + len(rejected)),
            "accepted_count": len(accepted),
            "rejected_count": len(rejected),
            "accepted": [
                {"symbol": s.get("symbol", "UNAVAILABLE"), "regime": s.get("regime", "UNAVAILABLE")}
                for s in accepted
            ],
            "rejected": [
                {
                    "symbol": s.get("symbol", "UNAVAILABLE"),
                    "rejected_reason": s.get("rejected_reason", "UNAVAILABLE"),
                }
                for s in rejected
            ],
            "validation_status": ident.get("validation_status", "UNAVAILABLE"),
            "read_only": True,
            "synthetic": self.is_synthetic,
        }

    def _get_data_freshness(self, args: Dict[str, Any]) -> Dict[str, Any]:
        target_date, status = _resolve_target_date(self.service, args)
        missing: List[str] = []
        provenance: Dict[str, Any] = {}
        eod_val = status.get("eod_status", "UNAVAILABLE")
        if target_date:
            try:
                rep = self.service.get_canonical_report(target_date)
                ident = rep.get("identification") or {}
                eod_val = ident.get("validation_status", eod_val)
                provenance = rep.get("provenance") or {}
                for k, v in provenance.items():
                    st = str((v or {}).get("status") or "UNAVAILABLE")
                    if st.startswith("UNAVAILABLE"):
                        missing.append(f"{k}: {st}")
            except FileNotFoundError:
                missing.append(f"canonical_report:{target_date} (UNAVAILABLE)")
        else:
            missing.append("latest_research_date (UNAVAILABLE)")

        return {
            "latest_eod_date": status.get("latest_eod_date"),
            "latest_research_date": status.get("latest_research_date"),
            "eod_status": eod_val,
            "analysis_status": status.get("analysis_status", "UNAVAILABLE"),
            "strategy_hash": status.get("strategy_hash", "UNAVAILABLE"),
            "missing_datasets": missing,
            "read_only": True,
            "synthetic": self.is_synthetic,
        }
