import copy
import io
import json
import unittest
from contextlib import redirect_stdout
from typing import Any, Dict, List
from unittest.mock import patch

from backend.app.runtime import cli
from backend.app.workflows.daily_eod_briefing import (
    DailyEodBriefingState,
    build_operator_briefing,
    load_canonical_report,
    load_research_status,
    run_daily_eod_briefing,
    validate_report_and_provenance,
)

FROZEN_HASH = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


def _sample_canonical_report(
    *,
    session_date: str = "2026-12-15",
    validation_status: str = "EOD_VALIDATED_NO_FO",
    strategy_hash: str = FROZEN_HASH,
    fo_status: str = "UNAVAILABLE — HTTP 404",
) -> Dict[str, Any]:
    return {
        "identification": {
            "report_id": f"TRADELENS-DAILY-{session_date}",
            "session_date": session_date,
            "validation_status": validation_status,
            "strategy_hash": strategy_hash,
        },
        "market_overview": {
            "regime": "SIDEWAYS",
            "decision": "NO TRADE",
            "explanation": "Nifty 50 causal k=2 regime is SIDEWAYS; strategy requires UPTREND.",
        },
        "signal_analysis": {
            "accepted": [],
            "rejected": [{"symbol": "LT"}, {"symbol": "SUNPHARMA"}],
        },
        "provenance": {
            "nse_index_csv": {"status": "AVAILABLE, subject to validation"},
            "nse_cm_bhavcopy": {"status": "AVAILABLE, subject to validation"},
            "nse_fo_bhavcopy": {"status": fo_status},
        },
    }


class _SpyResearchService:
    """Read-only spy double ensuring only status & canonical report getters are called."""

    def __init__(self, status: Dict[str, Any], report: Any = None, status_exc: Exception | None = None, report_exc: Exception | None = None) -> None:
        self._status = status
        self._report = report
        self._status_exc = status_exc
        self._report_exc = report_exc
        self.calls: List[str] = []

    def get_research_status(self) -> Dict[str, Any]:
        self.calls.append("get_research_status")
        if self._status_exc is not None:
            raise self._status_exc
        return copy.deepcopy(self._status)

    def get_canonical_report(self, date_str: str) -> Dict[str, Any]:
        self.calls.append(f"get_canonical_report:{date_str}")
        if self._report_exc is not None:
            raise self._report_exc
        return copy.deepcopy(self._report)


class TestDailyEodBriefingWorkflow(unittest.TestCase):
    def test_01_valid_eod_report_produces_validated_briefing(self) -> None:
        svc = _SpyResearchService(
            status={
                "latest_research_date": "2026-12-15",
                "eod_status": "EOD_VALIDATED",
                "strategy_hash": FROZEN_HASH,
            },
            report=_sample_canonical_report(),
        )
        state = run_daily_eod_briefing(svc)
        self.assertEqual(state["workflow_status"], "VALIDATED_BRIEFING")
        self.assertEqual(state["session_date"], "2026-12-15")
        briefing = state["briefing"]
        self.assertIsNotNone(briefing)
        assert briefing is not None
        self.assertEqual(briefing["source_values"]["nifty_regime"], "SIDEWAYS")
        self.assertEqual(briefing["source_values"]["market_decision"], "NO TRADE")
        self.assertEqual(briefing["source_values"]["accepted_signals_count"], 0)
        self.assertEqual(briefing["source_values"]["rejected_signals_count"], 2)
        self.assertEqual(briefing["provenance_status"], "VERIFIED")
        self.assertIn("provenance.nse_fo_bhavcopy (UNAVAILABLE — HTTP 404)", briefing["missing_fields"])
        self.assertEqual(svc.calls, ["get_research_status", "get_canonical_report:2026-12-15"])

    def test_02_incomplete_eod_report_is_marked_incomplete(self) -> None:
        svc = _SpyResearchService(
            status={
                "latest_research_date": "2026-12-15",
                "eod_status": "EOD_INCOMPLETE_OR_UNAVAILABLE",
                "strategy_hash": FROZEN_HASH,
            },
            report=_sample_canonical_report(validation_status="EOD_INCOMPLETE_OR_UNAVAILABLE"),
        )
        state = run_daily_eod_briefing(svc)
        self.assertEqual(state["workflow_status"], "INCOMPLETE_OR_UNAVAILABLE")
        self.assertIn("NOT fully validated", state["briefing"]["rendered_text"])

    def test_03_no_eligible_report_available(self) -> None:
        svc = _SpyResearchService(
            status={
                "latest_research_date": None,
                "eod_status": "EOD_INCOMPLETE_OR_UNAVAILABLE",
                "strategy_hash": FROZEN_HASH,
            },
        )
        state = run_daily_eod_briefing(svc)
        self.assertEqual(state["workflow_status"], "INCOMPLETE_OR_UNAVAILABLE")
        self.assertEqual(svc.calls, ["get_research_status"])
        self.assertEqual(state["briefing"]["source_values"]["nifty_regime"], "UNAVAILABLE")
        self.assertEqual(state["briefing"]["source_values"]["accepted_signals_count"], "UNAVAILABLE")

    def test_04_missing_canonical_fields_never_fabricated(self) -> None:
        bad_report = _sample_canonical_report()
        del bad_report["market_overview"]["regime"]
        bad_report["signal_analysis"]["rejected"] = None
        svc = _SpyResearchService(
            status={"latest_research_date": "2026-12-15", "eod_status": "EOD_VALIDATED", "strategy_hash": FROZEN_HASH},
            report=bad_report,
        )
        state = run_daily_eod_briefing(svc)
        self.assertEqual(state["workflow_status"], "INCOMPLETE_OR_UNAVAILABLE")
        self.assertIn("market_overview.regime", state["missing_fields"])
        self.assertIn("signal_analysis.rejected", state["missing_fields"])
        self.assertEqual(state["briefing"]["source_values"]["nifty_regime"], "UNAVAILABLE")
        self.assertEqual(state["briefing"]["source_values"]["rejected_signals_count"], "UNAVAILABLE")

    def test_05_missing_or_mismatched_strategy_hash_invalidates_provenance(self) -> None:
        svc_mismatch = _SpyResearchService(
            status={"latest_research_date": "2026-12-15", "eod_status": "EOD_VALIDATED", "strategy_hash": FROZEN_HASH},
            report=_sample_canonical_report(strategy_hash="0" * 64),
        )
        st_mismatch = run_daily_eod_briefing(svc_mismatch)
        self.assertEqual(st_mismatch["workflow_status"], "PROVENANCE_INVALID")
        self.assertEqual(st_mismatch["briefing"]["provenance_status"], "INVALID_OR_MISMATCH")

        svc_missing = _SpyResearchService(
            status={"latest_research_date": "2026-12-15", "eod_status": "EOD_VALIDATED", "strategy_hash": FROZEN_HASH},
            report=_sample_canonical_report(strategy_hash="UNAVAILABLE"),
        )
        st_missing = run_daily_eod_briefing(svc_missing)
        self.assertEqual(st_missing["workflow_status"], "PROVENANCE_INVALID")

    def test_06_service_exceptions_return_safe_failed_state(self) -> None:
        svc_status_err = _SpyResearchService(status={}, status_exc=RuntimeError("disk read failed"))
        st1 = run_daily_eod_briefing(svc_status_err)
        self.assertEqual(st1["workflow_status"], "FAILED")
        self.assertIn("disk read failed", " ".join(st1["validation_errors"]))

        svc_rep_err = _SpyResearchService(
            status={"latest_research_date": "2026-12-15", "eod_status": "EOD_VALIDATED", "strategy_hash": FROZEN_HASH},
            report_exc=RuntimeError("corrupt json"),
        )
        st2 = run_daily_eod_briefing(svc_rep_err)
        self.assertEqual(st2["workflow_status"], "FAILED")
        self.assertIn("corrupt json", " ".join(st2["validation_errors"]))

    def test_07_individual_nodes_and_cli_exit_codes(self) -> None:
        # Independent node unit check
        init_state: DailyEodBriefingState = {
            "requested_date": "2026-12-15",
            "session_date": None,
            "eod_status": "UNKNOWN",
            "canonical_report": None,
            "strategy_hash": None,
            "missing_fields": [],
            "validation_errors": [],
            "briefing": None,
            "workflow_status": "PENDING",
            "trace": [],
        }
        svc = _SpyResearchService(
            status={"latest_research_date": "2026-12-15", "eod_status": "EOD_VALIDATED", "strategy_hash": FROZEN_HASH},
            report=_sample_canonical_report(),
        )
        init_state.update(load_research_status(init_state, svc))  # type: ignore[arg-type]
        init_state.update(load_canonical_report(init_state, svc))  # type: ignore[arg-type]
        init_state.update(validate_report_and_provenance(init_state))
        init_state.update(build_operator_briefing(init_state))
        self.assertEqual(init_state["workflow_status"], "VALIDATED_BRIEFING")

        # CLI exit codes: 0 for validated, 2 for incomplete, 1 for failure
        with patch("backend.app.runtime.research_exports.ResearchExportService", return_value=svc):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_ok = cli.main(["daily-briefing", "--json"])
            self.assertEqual(rc_ok, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["workflow_status"], "VALIDATED_BRIEFING")

        incomplete_svc = _SpyResearchService(
            status={"latest_research_date": None, "eod_status": "EOD_INCOMPLETE_OR_UNAVAILABLE", "strategy_hash": FROZEN_HASH},
        )
        with patch("backend.app.runtime.research_exports.ResearchExportService", return_value=incomplete_svc):
            with redirect_stdout(io.StringIO()):
                rc_inc = cli.main(["daily-briefing"])
            self.assertEqual(rc_inc, 2)

        fail_svc = _SpyResearchService(status={}, status_exc=RuntimeError("boom"))
        with patch("backend.app.runtime.research_exports.ResearchExportService", return_value=fail_svc):
            with redirect_stdout(io.StringIO()):
                rc_fail = cli.main(["daily-briefing"])
            self.assertEqual(rc_fail, 1)


if __name__ == "__main__":
    unittest.main()
