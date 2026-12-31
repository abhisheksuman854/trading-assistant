"""Tests for Phase 1.4A: Actionable Equity Entry, Invalidation & Strategy Version."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.app.core.equity_recommendations import (
    EQUITY_STRATEGY_VERSION,
    classify_equity_candidate,
    evaluate_nse_equity_recommendations,
)
from backend.app.core.recommendation_journal import (
    RecommendationJournal,
    adapt_equity_recommendations,
    adapt_nifty_recommendations,
)
from backend.app.core.recommendation_outcomes import evaluate_journal_eod_outcomes
from backend.app.core.trade_recommendations import (
    evaluate_nifty_intraday_recommendation,
    evaluate_nifty_swing_recommendation,
)
from backend.tests.test_recommendation_outcomes import _seed_eod_archive


def _base_cand(**overrides):
    cand = {
        "symbol": "TESTCO",
        "isin": "INE000A01011",
        "exchange": "NSE",
        "observation_date": "2026-12-30",
        "last_price": 105.0,
        "sma_20": 98.5,
        "prior_20d_closing_high": 102.0,
        "turnover_cr": 15.0,
        "evidence_completeness_pct": 100.0,
        "breakout_status": "CONFIRMED_20D_HIGH_BREAKOUT",
        "relative_strength": {"vs_nifty_20d_pct": 12.5, "vs_nifty_5d_pct": 4.2},
        "volume_confirmation": {"volume_ratio_20d": 1.8},
        "delivery_participation": {"delivery_pct": 52.0},
        "risk_flags": [],
        "missing_data_flags": [],
        "qualification_reasons": ["Close ₹105.00 above 20D SMA ₹98.50"],
        "rejection_reasons": [],
        "component_scores": {"trend_breakout_score": 80.0, "relative_strength_score": 75.0},
    }
    cand.update(overrides)
    return cand


class TestEquityActionableDetails(unittest.TestCase):
    def test_01_watch_downtrend_populates_upgrade_invalidation_and_strategy_version(self) -> None:
        rec = classify_equity_candidate(_base_cand(), market_regime="DOWNTREND")
        self.assertEqual(rec["decision"], "WATCH")
        self.assertEqual(rec["strategy_version"], EQUITY_STRATEGY_VERSION)
        self.assertIsNone(rec["target_reference"])
        self.assertIsNone(rec["stop_loss_reference"])
        self.assertIsNone(rec["risk_reward_ratio"])
        self.assertIn("DOWNTREND to UPTREND or RANGE", rec["entry_condition"])
        self.assertIn("20-day SMA ₹98.50", rec["invalidation_condition"])
        swing = rec["decision_timing"]["swing"]
        self.assertTrue(any("DOWNTREND" in x for x in swing["next_upgrade_requirements"]))
        self.assertTrue(any("98.50" in x for x in swing["invalidation_conditions"]))

    def test_02_approaching_watch_volume_condition_only_when_available_and_required(self) -> None:
        # Volume < 1.2x -> volume condition included
        rec_low_vol = classify_equity_candidate(
            _base_cand(
                breakout_status="APPROACHING_BREAKOUT",
                volume_confirmation={"volume_ratio_20d": 0.9},
            ),
            market_regime="UPTREND",
        )
        self.assertEqual(rec_low_vol["decision"], "WATCH")
        self.assertIn("₹102.00", rec_low_vol["entry_condition"])
        self.assertIn("1.20x", rec_low_vol["entry_condition"])

        # Volume unavailable -> volume condition NOT fabricated
        rec_no_vol = classify_equity_candidate(
            _base_cand(
                breakout_status="APPROACHING_BREAKOUT",
                volume_confirmation={"volume_ratio_20d": None},
            ),
            market_regime="UPTREND",
        )
        self.assertNotIn("1.20x", rec_no_vol["entry_condition"])

    def test_03_missing_structural_levels_emit_explicit_missing_evidence(self) -> None:
        rec = classify_equity_candidate(
            _base_cand(sma_20=None, prior_20d_closing_high=None, breakout_status="APPROACHING_BREAKOUT"),
            market_regime="DOWNTREND",
        )
        self.assertEqual(rec["decision"], "WATCH")
        self.assertIn("MISSING_20D_HIGH_ENTRY_REFERENCE", rec["missing_evidence"])
        self.assertIn("MISSING_20D_SMA_INVALIDATION_LEVEL", rec["missing_evidence"])
        self.assertIsNone(rec["invalidation_condition"])

    def test_04_buy_uptrend_and_journal_outcome_compatibility(self) -> None:
        rec = classify_equity_candidate(_base_cand(), market_regime="UPTREND")
        self.assertEqual(rec["decision"], "BUY")
        self.assertEqual(rec["strategy_version"], EQUITY_STRATEGY_VERSION)
        self.assertIn("₹105.00", rec["entry_condition"])
        self.assertIn("₹98.50", rec["invalidation_condition"])
        self.assertIsNone(rec["target_reference"])
        self.assertIsNone(rec["risk_reward_ratio"])

        # Survives journal adaptation and satisfies Phase 1.3 BUY eligibility
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_eod_archive(
                root,
                dates=["2026-12-21", "2026-12-22"],
                eq_bars={
                    "TESTCO": [
                        {"date": "2026-12-21", "open": "100", "high": "106", "low": "99", "close": "105"},
                        {"date": "2026-12-22", "open": "105", "high": "108", "low": "104", "close": "107"},
                    ]
                },
                idx_bars=[
                    {"date": "2026-12-21", "index_name": "Nifty 50", "open": "25000", "high": "25100", "low": "24900", "close": "25000"},
                    {"date": "2026-12-22", "index_name": "Nifty 50", "open": "25000", "high": "25100", "low": "24900", "close": "25000"},
                ],
            )
            snaps = adapt_equity_recommendations({
                "generated_at": "2026-12-21T18:30:00+05:30",
                "session_date": "2026-12-21",
                "market_regime": "UPTREND",
                "data_source": "PUBLIC_NSE_EOD",
                "data_freshness": "HISTORICAL_EOD",
                "strategy_version": EQUITY_STRATEGY_VERSION,
                "buy_candidates": [{**rec, "observation_date": "2026-12-21"}],
            })
            self.assertEqual(snaps[0].strategy_version, EQUITY_STRATEGY_VERSION)
            self.assertIsNotNone(snaps[0].entry_condition)
            self.assertIsNotNone(snaps[0].invalidation_condition)

            j = RecommendationJournal(root / "j.sqlite3")
            j.capture_batch(source_type="COMBINED", snapshots=snaps)
            ev = evaluate_journal_eod_outcomes(journal=j, data_root=root, horizons=("1D",))
            self.assertEqual(ev["persisted_count"], 1)
            out = j.query_outcomes(horizon="1D")["outcomes"][0]
            self.assertEqual(out["eligibility_status"], "ELIGIBLE")

    def test_05_nifty_strategy_versions_preserved(self) -> None:
        sw = evaluate_nifty_swing_recommendation([], data_freshness="UNAVAILABLE")
        intra = evaluate_nifty_intraday_recommendation([], data_freshness="UNAVAILABLE", in_trading_hours=False)
        self.assertEqual(sw["strategy_version"], "nifty_swing_v1")
        self.assertEqual(intra["strategy_version"], "nifty_intraday_v1")
        snaps = adapt_nifty_recommendations({"instrument": "NIFTY 50", "recommendations": [sw, intra]})
        self.assertEqual([s.strategy_version for s in snaps], ["nifty_swing_v1", "nifty_intraday_v1"])

    def test_06_production_archive_decision_counts_unchanged(self) -> None:
        research_root = Path.home() / "Library" / "Application Support" / "TradeLens AI" / "research"
        if not (research_root / "prospective" / "archive" / "normalized_candidate_34").exists():
            self.skipTest("candidate_34 archive not present")
        res = evaluate_nse_equity_recommendations(research_root, archive_source="candidate_34", limit=None)
        self.assertEqual(res["strategy_version"], EQUITY_STRATEGY_VERSION)
        self.assertEqual(
            res["decision_counts"],
            {"BUY": 0, "WATCH": 74, "NO_TRADE": 96, "INSUFFICIENT_HISTORY": 3, "UNAVAILABLE": 2},
        )


if __name__ == "__main__":
    unittest.main()
