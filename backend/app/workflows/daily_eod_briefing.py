"""Read-only Daily EOD Research Briefing Workflow.

Demonstrates explicit workflow state, single-purpose nodes, deterministic
validation before synthesis, conditional transitions, and safe error handling
using existing TradeLens services (zero external frameworks, $0 cost).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, TypedDict

from backend.app.runtime.research_exports import ResearchExportService
from backend.app.workflows.local_narrator import LocalResearchNarrator
from backend.app.workflows.narration_evaluator import NarrationEvaluationResult, evaluate_narration


class DailyEodBriefingState(TypedDict):
    """Shared typed state passed across workflow nodes."""

    requested_date: Optional[str]
    session_date: Optional[str]
    eod_status: str
    canonical_report: Optional[Dict[str, Any]]
    strategy_hash: Optional[str]
    missing_fields: List[str]
    validation_errors: List[str]
    briefing: Optional[Dict[str, Any]]
    narration_status: str
    llm_narrative: Optional[str]
    structured_narrative: Optional[Dict[str, Any]]
    narration_error: Optional[str]
    narration_model: Optional[str]
    narration_latency_ms: Optional[float]
    narration_evaluation: Optional[NarrationEvaluationResult]
    workflow_status: str
    trace: List[Dict[str, Any]]


def _append_trace(state: DailyEodBriefingState, node: str, outcome: str, detail: str = "") -> List[Dict[str, Any]]:
    trace = list(state.get("trace") or [])
    trace.append({"node": node, "outcome": outcome, "detail": detail})
    return trace


def load_research_status(
    state: DailyEodBriefingState,
    service: ResearchExportService,
) -> Dict[str, Any]:
    """Node 1: Read persisted EOD & paper-research status without running strategies."""
    try:
        status = service.get_research_status()
        target_date = state.get("requested_date") or status.get("latest_research_date")
        eod_status = str(status.get("eod_status") or "UNAVAILABLE")
        expected_hash = status.get("strategy_hash")

        if not target_date:
            errors = list(state.get("validation_errors") or [])
            errors.append("No eligible EOD research report date is available in the ledger.")
            return {
                "session_date": None,
                "eod_status": eod_status,
                "strategy_hash": expected_hash,
                "validation_errors": errors,
                "workflow_status": "INCOMPLETE_OR_UNAVAILABLE",
                "trace": _append_trace(state, "load_research_status", "NO_ELIGIBLE_DATE", eod_status),
            }

        return {
            "session_date": str(target_date),
            "eod_status": eod_status,
            "strategy_hash": expected_hash,
            "workflow_status": "STATUS_LOADED",
            "trace": _append_trace(
                state,
                "load_research_status",
                "OK",
                f"session_date={target_date}, eod_status={eod_status}",
            ),
        }
    except Exception as exc:
        errors = list(state.get("validation_errors") or [])
        errors.append(f"Failed to load research status: {exc}")
        return {
            "eod_status": "UNAVAILABLE",
            "validation_errors": errors,
            "workflow_status": "FAILED",
            "trace": _append_trace(state, "load_research_status", "FAILED", str(exc)),
        }


def load_canonical_report(
    state: DailyEodBriefingState,
    service: ResearchExportService,
) -> Dict[str, Any]:
    """Node 2: Load the read-only canonical report for the target session date."""
    session_date = state.get("session_date")
    if state.get("workflow_status") in ("FAILED", "INCOMPLETE_OR_UNAVAILABLE") or not session_date:
        return {
            "trace": _append_trace(state, "load_canonical_report", "SKIPPED", "No eligible session_date"),
        }

    try:
        canonical = service.get_canonical_report(session_date)
        return {
            "canonical_report": canonical,
            "workflow_status": "REPORT_LOADED",
            "trace": _append_trace(state, "load_canonical_report", "OK", f"loaded {session_date}"),
        }
    except (FileNotFoundError, ValueError) as exc:
        errors = list(state.get("validation_errors") or [])
        errors.append(str(exc))
        return {
            "canonical_report": None,
            "validation_errors": errors,
            "workflow_status": "INCOMPLETE_OR_UNAVAILABLE",
            "trace": _append_trace(state, "load_canonical_report", "UNAVAILABLE", str(exc)),
        }
    except Exception as exc:
        errors = list(state.get("validation_errors") or [])
        errors.append(f"Unexpected error loading canonical report: {exc}")
        return {
            "canonical_report": None,
            "validation_errors": errors,
            "workflow_status": "FAILED",
            "trace": _append_trace(state, "load_canonical_report", "FAILED", str(exc)),
        }


def validate_report_and_provenance(
    state: DailyEodBriefingState,
    expected_strategy_hash: Optional[str] = None,
) -> Dict[str, Any]:
    """Node 3: Deterministically validate required canonical fields and strategy provenance."""
    if state.get("workflow_status") == "FAILED":
        return {
            "trace": _append_trace(state, "validate_report_and_provenance", "SKIPPED", "Prior failure"),
        }

    report = state.get("canonical_report")
    if not isinstance(report, dict):
        errors = list(state.get("validation_errors") or [])
        if "Canonical report is unavailable." not in errors:
            errors.append("Canonical report is unavailable.")
        return {
            "validation_errors": errors,
            "workflow_status": "INCOMPLETE_OR_UNAVAILABLE",
            "trace": _append_trace(state, "validate_report_and_provenance", "UNAVAILABLE", "Missing report"),
        }

    missing: List[str] = list(state.get("missing_fields") or [])
    errors: List[str] = list(state.get("validation_errors") or [])

    ident = report.get("identification") or {}
    mkt = report.get("market_overview") or {}
    sig = report.get("signal_analysis") or {}
    prov = report.get("provenance") or {}

    def _check_field(container: Dict[str, Any], key: str, label: str) -> None:
        val = container.get(key)
        if val is None or val == "" or val == "UNAVAILABLE":
            missing.append(label)

    _check_field(ident, "session_date", "identification.session_date")
    _check_field(ident, "validation_status", "identification.validation_status")
    _check_field(ident, "strategy_hash", "identification.strategy_hash")
    _check_field(mkt, "regime", "market_overview.regime")
    _check_field(mkt, "decision", "market_overview.decision")

    if "accepted" not in sig or sig.get("accepted") is None:
        missing.append("signal_analysis.accepted")
    if "rejected" not in sig or sig.get("rejected") is None:
        missing.append("signal_analysis.rejected")

    for ds_key in ("nse_index_csv", "nse_cm_bhavcopy", "nse_fo_bhavcopy"):
        ds_status = str((prov.get(ds_key) or {}).get("status") or "UNAVAILABLE")
        if ds_status.startswith("UNAVAILABLE"):
            missing.append(f"provenance.{ds_key} ({ds_status})")

    # Provenance / frozen strategy hash verification
    expected_hash = expected_strategy_hash or state.get("strategy_hash")
    report_hash = ident.get("strategy_hash")
    if not report_hash or report_hash == "UNAVAILABLE":
        errors.append("Missing strategy_hash in canonical report identification.")
        return {
            "missing_fields": missing,
            "validation_errors": errors,
            "workflow_status": "PROVENANCE_INVALID",
            "trace": _append_trace(state, "validate_report_and_provenance", "PROVENANCE_INVALID", "Missing hash"),
        }
    if expected_hash and report_hash != expected_hash:
        errors.append(
            f"Strategy hash mismatch: report={report_hash} expected={expected_hash}."
        )
        return {
            "missing_fields": missing,
            "validation_errors": errors,
            "workflow_status": "PROVENANCE_INVALID",
            "trace": _append_trace(
                state,
                "validate_report_and_provenance",
                "PROVENANCE_INVALID",
                "Strategy hash mismatch",
            ),
        }

    report_val_status = str(ident.get("validation_status") or "EOD_INCOMPLETE_OR_UNAVAILABLE")
    core_missing = [
        f
        for f in missing
        if not f.startswith("provenance.nse_fo_bhavcopy")
    ]
    if report_val_status not in ("EOD_VALIDATED", "EOD_VALIDATED_NO_FO") or core_missing:
        if report_val_status not in ("EOD_VALIDATED", "EOD_VALIDATED_NO_FO"):
            errors.append(f"EOD validation status is {report_val_status}.")
        if core_missing:
            errors.append(f"Required canonical fields missing/unavailable: {', '.join(core_missing)}")
        return {
            "eod_status": report_val_status,
            "missing_fields": missing,
            "validation_errors": errors,
            "workflow_status": "INCOMPLETE_OR_UNAVAILABLE",
            "trace": _append_trace(
                state,
                "validate_report_and_provenance",
                "INCOMPLETE",
                f"status={report_val_status}, core_missing={len(core_missing)}",
            ),
        }

    return {
        "eod_status": report_val_status,
        "missing_fields": missing,
        "validation_errors": errors,
        "workflow_status": "VALIDATED_BRIEFING",
        "trace": _append_trace(
            state,
            "validate_report_and_provenance",
            "VALIDATED",
            f"status={report_val_status}, missing_optional={len(missing)}",
        ),
    }


def build_operator_briefing(state: DailyEodBriefingState) -> Dict[str, Any]:
    """Node 4: Format a deterministic, read-only operator briefing from validated state."""
    report = state.get("canonical_report") or {}
    ident = report.get("identification") or {}
    mkt = report.get("market_overview") or {}
    sig = report.get("signal_analysis") or {}

    workflow_status = state.get("workflow_status", "INCOMPLETE_OR_UNAVAILABLE")
    session_date = ident.get("session_date") or state.get("session_date") or "UNAVAILABLE"
    validation_status = ident.get("validation_status") or state.get("eod_status") or "UNAVAILABLE"

    nifty_regime = mkt.get("regime") if mkt.get("regime") not in (None, "") else "UNAVAILABLE"
    market_decision = mkt.get("decision") if mkt.get("decision") not in (None, "") else "UNAVAILABLE"

    accepted_list = sig.get("accepted")
    rejected_list = sig.get("rejected")
    accepted_count: Any = len(accepted_list) if isinstance(accepted_list, list) else "UNAVAILABLE"
    rejected_count: Any = len(rejected_list) if isinstance(rejected_list, list) else "UNAVAILABLE"

    report_hash = ident.get("strategy_hash") or "UNAVAILABLE"
    expected_hash = state.get("strategy_hash") or "UNAVAILABLE"
    if workflow_status == "PROVENANCE_INVALID":
        provenance_status = "INVALID_OR_MISMATCH"
    elif report_hash != "UNAVAILABLE":
        provenance_status = "VERIFIED"
    else:
        provenance_status = "UNAVAILABLE"

    missing_fields = list(state.get("missing_fields") or [])
    validation_errors = list(state.get("validation_errors") or [])

    limitations = [
        "Read-only summary of persisted EOD artifacts; no strategy execution or live broker calls performed.",
        "Research-only paper tracking; order execution remains permanently disabled.",
    ]
    if workflow_status != "VALIDATED_BRIEFING":
        limitations.append(
            "Briefing is NOT fully validated; review missing fields and validation errors before relying on it."
        )

    explanatory_note = (
        str(mkt.get("explanation"))
        if mkt.get("explanation") not in (None, "")
        else "No canonical explanation available."
    )

    lines = [
        f"TradeLens AI — Daily EOD Operator Briefing ({session_date})",
        f"Workflow Status      : {workflow_status}",
        f"EOD Validation       : {validation_status}",
        f"NIFTY Regime         : {nifty_regime}",
        f"Market Decision      : {market_decision}",
        f"Signals (Acc / Rej)  : {accepted_count} / {rejected_count}",
        f"Provenance Status    : {provenance_status} (report_hash={report_hash})",
        f"Source Explanation   : {explanatory_note}",
    ]
    if missing_fields:
        lines.append(f"Missing / Unavailable: {', '.join(missing_fields)}")
    else:
        lines.append("Missing / Unavailable: None")
    if validation_errors:
        lines.append(f"Validation Errors    : {' | '.join(validation_errors)}")
    lines.append("Limitations          :")
    for item in limitations:
        lines.append(f"  - {item}")

    briefing = {
        "session_date": session_date,
        "workflow_status": workflow_status,
        "eod_validation_status": validation_status,
        "source_values": {
            "nifty_regime": nifty_regime,
            "market_decision": market_decision,
            "accepted_signals_count": accepted_count,
            "rejected_signals_count": rejected_count,
            "report_strategy_hash": report_hash,
            "expected_strategy_hash": expected_hash,
        },
        "provenance_status": provenance_status,
        "explanatory_note": explanatory_note,
        "missing_fields": missing_fields,
        "validation_errors": validation_errors,
        "limitations": limitations,
        "rendered_text": "\n".join(lines),
    }

    return {
        "briefing": briefing,
        "trace": _append_trace(state, "build_operator_briefing", workflow_status, f"date={session_date}"),
    }


def narrate_operator_briefing(
    state: DailyEodBriefingState,
    narrator: Optional[LocalResearchNarrator] = None,
    *,
    structured_narration: bool = False,
) -> Dict[str, Any]:
    """Node 5 (Optional): Generate local LLM commentary without altering deterministic briefing."""
    wf_status = state.get("workflow_status")
    briefing = state.get("briefing")
    if wf_status != "VALIDATED_BRIEFING" or not isinstance(briefing, dict):
        reason = f"Narration skipped because workflow_status={wf_status}"
        return {
            "narration_status": "SKIPPED_UNVALIDATED",
            "llm_narrative": None,
            "structured_narrative": None,
            "narration_error": reason,
            "narration_model": narrator.model if narrator else None,
            "narration_latency_ms": None,
            "trace": _append_trace(state, "narrate_operator_briefing", "SKIPPED_UNVALIDATED", str(wf_status)),
        }

    active_narrator = narrator if narrator is not None else LocalResearchNarrator()
    res = active_narrator.narrate_structured(briefing) if structured_narration else active_narrator.narrate(briefing)
    return {
        "narration_status": res["narration_status"],
        "llm_narrative": res.get("narrative"),
        "structured_narrative": res.get("structured_narrative"),
        "narration_error": res.get("error"),
        "narration_model": res.get("model"),
        "narration_latency_ms": res.get("latency_ms"),
        "trace": _append_trace(
            state,
            "narrate_operator_briefing",
            res["narration_status"],
            res.get("error") or f"model={res.get('model')}",
        ),
    }


def evaluate_narration_output(state: DailyEodBriefingState) -> Dict[str, Any]:
    """Node 6 (Optional): Deterministically evaluate generated narration without altering briefing."""
    if state.get("narration_status") != "GENERATED" or not isinstance(state.get("briefing"), dict) or (
        not state.get("llm_narrative") and state.get("structured_narrative") is None
    ):
        return {
            "narration_evaluation": None,
            "trace": _append_trace(
                state,
                "evaluate_narration_output",
                "SKIPPED",
                f"narration_status={state.get('narration_status')}",
            ),
        }

    eval_res = evaluate_narration(
        state["briefing"],
        state.get("llm_narrative"),
        structured_output=state.get("structured_narrative"),
    )
    return {
        "narration_evaluation": eval_res,
        "trace": _append_trace(
            state,
            "evaluate_narration_output",
            eval_res["evaluation_status"],
            f"review_required={eval_res['review_required']}",
        ),
    }


def run_daily_eod_briefing(
    service: ResearchExportService,
    requested_date: Optional[str] = None,
    expected_strategy_hash: Optional[str] = None,
    narrator: Optional[LocalResearchNarrator] = None,
    structured_narration: bool = False,
) -> DailyEodBriefingState:
    """Execute the read-only Daily EOD Research Briefing workflow end-to-end."""
    state: DailyEodBriefingState = {
        "requested_date": requested_date,
        "session_date": None,
        "eod_status": "UNKNOWN",
        "canonical_report": None,
        "strategy_hash": None,
        "missing_fields": [],
        "validation_errors": [],
        "briefing": None,
        "narration_status": "PENDING",
        "llm_narrative": None,
        "structured_narrative": None,
        "narration_error": None,
        "narration_model": None,
        "narration_latency_ms": None,
        "narration_evaluation": None,
        "workflow_status": "PENDING",
        "trace": [],
    }

    state.update(load_research_status(state, service))

    if state["workflow_status"] not in ("FAILED", "INCOMPLETE_OR_UNAVAILABLE"):
        state.update(load_canonical_report(state, service))

    if state["workflow_status"] == "REPORT_LOADED":
        state.update(validate_report_and_provenance(state, expected_strategy_hash=expected_strategy_hash))
    elif state["workflow_status"] != "FAILED":
        # Preserve INCOMPLETE_OR_UNAVAILABLE when no report could be loaded
        state["trace"] = _append_trace(
            state,
            "validate_report_and_provenance",
            "SKIPPED",
            f"status={state['workflow_status']}",
        )

    state.update(build_operator_briefing(state))
    state.update(narrate_operator_briefing(state, narrator=narrator, structured_narration=structured_narration))
    state.update(evaluate_narration_output(state))
    return state
