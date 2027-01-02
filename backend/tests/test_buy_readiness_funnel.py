"""Deterministic tests for Phase 2F BUY Opportunity Readiness Funnel."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.core.buy_readiness_funnel import build_buy_readiness_funnel
from backend.app.core.equity_recommendations import (
    classify_equity_candidate,
    evaluate_nse_equity_recommendations,
)


def _cand(
    symbol: str,
    isin: str,
    *,
    last_price: float | None = 120.0,
    breakout_status: str = "CONFIRMED_20D_HIGH_BREAKOUT",
    category: str = "CONFIRMED_BREAKOUT",
    rs_20d: float | None = 6.0,
    vol_ratio: float | None = 1.5,
    deliv_pct: float | None = 50.0,
    risk_flags: list[str] | None = None,
    missing_flags: list[str] | None = None,
    rej_reasons: list[str] | None = None,
):
    return {
        "symbol": symbol,
        "isin": isin,
        "exchange": "NSE",
        "observation_date": "2027-01-01",
        "data_source": "PUBLIC_NSE_EOD",
        "last_price": last_price,
        "turnover_cr": 15.0,
        "sma_20": 110.0,
        "prior_20d_closing_high": 118.0,
        "breakout_status": breakout_status,
        "category": category,
        "relative_strength": {"vs_nifty_20d_pct": rs_20d} if rs_20d is not None else {},
        "volume_confirmation": {"volume_ratio_20d": vol_ratio} if vol_ratio is not None else {},
        "delivery_participation": {"delivery_pct": deliv_pct} if deliv_pct is not None else {},
        "risk_flags": list(risk_flags or []),
        "missing_data_flags": list(missing_flags or []),
        "rejection_reasons": list(rej_reasons or []),
        "evidence_completeness_pct": 90.0,
    }


def _classify_all(cands, regime: str):
    return [
        classify_equity_candidate(c, market_regime=regime, freshness_status="HISTORICAL_EOD")
        for c in cands
    ]


class TestBuyReadinessFunnel(unittest.TestCase):
    def test_uptrend_with_eligible_buy_stock(self) -> None:
        ev = _classify_all([_cand("BUY1", "INE001")], "UPTREND")
        f = build_buy_readiness_funnel(ev, market_regime="UPTREND", session_date="2027-01-01")
        self.assertEqual(f["status"], "BUY_AVAILABLE")
        self.assertTrue(f["market_gate_open"])
        self.assertEqual(f["stock_buy_ready_count"], 1)
        self.assertEqual(f["final_buy_count"], 1)
        self.assertTrue(f["reconciliation_check"]["is_reconciled"])
        self.assertEqual(f["reconciliation_check"]["mutually_exclusive_sum"], 1)

    def test_sideways_and_downtrend_block_buy_at_market_gate(self) -> None:
        for reg in ("SIDEWAYS", "DOWNTREND", "TRANSITION", "UNAVAILABLE"):
            ev = _classify_all([_cand("GOOD", "INE002")], reg)
            f = build_buy_readiness_funnel(ev, market_regime=reg, session_date="2027-01-01")
            self.assertEqual(f["status"], "NO_BUY_OPPORTUNITIES", reg)
            self.assertFalse(f["market_gate_open"], reg)
            self.assertEqual(f["stock_buy_ready_count"], 1, reg)
            self.assertEqual(f["final_buy_count"], 0, reg)
            self.assertEqual(f["stages"][-1]["blocked_count"], 1, reg)
            self.assertIn("does not override the market-wide UPTREND gate", f["primary_explanation"])
            self.assertTrue(f["reconciliation_check"]["is_reconciled"], reg)

    def test_mixed_universe_reconciliation_and_missing_data_separation(self) -> None:
        cands = [
            _cand("BUYOK", "I1"),                                          # BUY in UPTREND
            _cand("NOVOL", "I2", vol_ratio=None, deliv_pct=None),          # Missing volume (NOT failed!)
            _cand("LOWVOL", "I3", vol_ratio=0.9),                          # Failed supporting evidence
            _cand("LOWRS", "I4", rs_20d=-1.0),                             # Failed supporting evidence
            _cand("NOBRK", "I5", breakout_status="EARLY_STRENGTH"),        # Not confirmed breakout
            _cand("RISK", "I6", category="REJECTED", risk_flags=["LOW_LIQUIDITY"]),  # Risk/NO_TRADE
            _cand("INSUFF", "I7", missing_flags=["INSUFFICIENT_20D_HISTORY"]),       # Insufficient history
            _cand("UNAVAIL", "I8", last_price=None),                       # Missing price/UNAVAILABLE
        ]
        ev = _classify_all(cands, "UPTREND")
        # Append duplicate ISIN to ensure deduplication
        ev.append(ev[0])
        f = build_buy_readiness_funnel(ev, market_regime="UPTREND", session_date="2027-01-01")
        self.assertEqual(f["universe_count"], 8)
        self.assertTrue(f["reconciliation_check"]["is_reconciled"])
        self.assertEqual(f["reconciliation_check"]["mutually_exclusive_sum"], 8)
        self.assertEqual(f["final_buy_count"], 1)

        by_id = {s["stage_id"]: s for s in f["stages"]}
        self.assertEqual(by_id["valid_historical_data"]["missing_data_count"], 1)
        self.assertEqual(by_id["valid_historical_data"]["insufficient_history_count"], 1)
        self.assertEqual(by_id["valid_historical_data"]["passed_count"], 6)
        self.assertEqual(by_id["risk_and_quality_checks"]["blocked_count"], 1)
        self.assertEqual(by_id["breakout_confirmation"]["blocked_count"], 1)
        self.assertEqual(by_id["supporting_evidence"]["missing_or_insufficient_count"], 1)
        self.assertEqual(by_id["supporting_evidence"]["blocked_count"], 2)
        self.assertEqual(by_id["market_regime_gate"]["passed_count"], 1)

        ov = f["overlapping_secondary_diagnostics"]
        self.assertEqual(ov["label"], "OVERLAPPING_DIAGNOSTICS_DO_NOT_SUM")
        self.assertGreaterEqual(ov["missing_volume_evidence"], 1)
        self.assertGreaterEqual(ov["missing_delivery_evidence"], 1)

    def test_empty_universe_returns_unavailable(self) -> None:
        f = build_buy_readiness_funnel(
            [],
            market_regime="UNAVAILABLE",
            session_date=None,
            data_freshness="UNAVAILABLE",
        )
        self.assertEqual(f["status"], "UNAVAILABLE")
        self.assertEqual(f["universe_count"], 0)
        self.assertTrue(f["reconciliation_check"]["is_reconciled"])

    def test_uptrend_zero_buy_reports_primary_stock_blocker(self) -> None:
        ev = _classify_all(
            [
                _cand("NOVOL1", "I1", vol_ratio=None),
                _cand("NOVOL2", "I2", vol_ratio=None),
            ],
            "UPTREND",
        )
        f = build_buy_readiness_funnel(ev, market_regime="UPTREND", session_date="2027-01-01")
        self.assertEqual(f["status"], "NO_BUY_OPPORTUNITIES")
        self.assertEqual(f["primary_reason_code"], "MISSING_VOLUME_EVIDENCE")
        self.assertIn("volume evidence is missing", f["primary_explanation"].lower())

    def test_api_payload_backward_compatible_with_funnel(self) -> None:
        fake_scan = {
            "status": "AVAILABLE",
            "session_date": "2027-01-01",
            "freshness_status": "HISTORICAL_EOD",
            "data_source": "PUBLIC_NSE_EOD",
            "market_overview": {"regime": {"regime": "DOWNTREND"}},
            "breadth": {
                "breadth_regime": "WEAK_RISK_OFF_BREADTH",
                "pct_above_20_sma": 22.81,
                "advance_decline_ratio": 1.8207,
                "provenance": "CALCULATED",
            },
            "summary_counts": {
                "total_instruments": 1,
                "eligible_evaluated": 1,
                "confirmed_breakouts": 1,
                "approaching_breakouts": 0,
                "rejected_or_insufficient": 0,
            },
            "candidates": [_cand("CNT1", "INE999")],
            "early_strength_candidates": [],
            "failure_risk_candidates": [],
            "weak_or_deteriorating_candidates": [],
            "rejected_candidates": [],
        }
        with patch("backend.app.core.equity_recommendations.scan_public_nse_eod", return_value=fake_scan):
            payload = evaluate_nse_equity_recommendations(Path("/nonexistent"), archive_source="candidate_34")

        self.assertEqual(payload["status"], "AVAILABLE")
        self.assertEqual(payload["decision_counts"]["BUY"], 0)
        self.assertEqual(payload["decision_counts"]["WATCH"], 1)
        self.assertIn("buy_readiness_funnel", payload)
        funnel = payload["buy_readiness_funnel"]
        self.assertEqual(funnel["session_date"], "2027-01-01")
        self.assertEqual(funnel["final_buy_count"], payload["decision_counts"]["BUY"])
        self.assertTrue(funnel["reconciliation_check"]["is_reconciled"])
        self.assertFalse(payload["order_execution_enabled"])


if __name__ == "__main__":
    unittest.main()
