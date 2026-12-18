import hashlib
import json
import unittest
from pathlib import Path

from backend.app.core.fo_oi_walkforward_harness import (
    _fit_simple_linear_score,
    _predict_simple_linear_score,
    _summarize_fold_deltas,
    build_matched_samples,
    compute_forward_labels,
    evaluate_predictions,
    generate_synthetic_research_dataset,
    generate_walk_forward_splits,
    prepare_features_for_session,
    run_synthetic_walkforward_experiment,
)
from backend.app.core.udiff_fo_adapter import adapt_udiff_fo_row


EXPECTED_FROZEN_SHA256 = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


class TestFoOiWalkforwardHarness(unittest.TestCase):
    def test_01_deterministic_same_seed_and_different_seed_differs(self) -> None:
        r1 = run_synthetic_walkforward_experiment(seed=42, num_sessions=40)
        r2 = run_synthetic_walkforward_experiment(seed=42, num_sessions=40)
        r3 = run_synthetic_walkforward_experiment(seed=99, num_sessions=40)

        self.assertEqual(json.dumps(r1, sort_keys=True), json.dumps(r2, sort_keys=True))
        self.assertNotEqual(json.dumps(r1, sort_keys=True), json.dumps(r3, sort_keys=True))
        self.assertEqual(r1["data_kind"], "SYNTHETIC")
        self.assertEqual(r1["predictive_validity"], "NOT_ESTABLISHED")
        self.assertEqual(r1["real_market_research"], "NOT_PERFORMED")

    def test_02_no_lookahead_and_no_future_oi_inclusion(self) -> None:
        ds = generate_synthetic_research_dataset(seed=7, num_sessions=25)
        target_dt = ds["sessions"][10]
        bars = ds["equity_bars"]["NIFTY"]
        regimes = ds["market_regimes"]

        base_feats = prepare_features_for_session("NIFTY", target_dt, bars, regimes, ds["fo_records"])
        # Mutate future equity bar & add extreme future F&O OI after target_dt
        mutated_bars = [dict(b) for b in bars]
        mutated_bars[15]["close"] = 999999.0
        mutated_bars[15]["volume"] = 9999999
        future_fo = list(ds["fo_records"]) + [
            adapt_udiff_fo_row(
                {
                    "TradDt": ds["sessions"][15],
                    "FinInstrmTp": "IDF",
                    "TckrSymb": "NIFTY",
                    "XpryDt": ds["sessions"][20],
                    "ClsPric": "99999",
                    "SttlmPric": "99999",
                    "UndrlygPric": "99999",
                    "TtlTradgVol": "99999",
                    "OpnIntrst": "9999999",
                    "ChngInOpnIntrst": "9999999",
                },
                source_exchange="NSE",
                source_oi_unit="SHARES",
            )
        ]
        mutated_feats = prepare_features_for_session("NIFTY", target_dt, mutated_bars, regimes, future_fo)
        self.assertEqual(json.dumps(base_feats, sort_keys=True), json.dumps(mutated_feats, sort_keys=True))

    def test_03_missing_oi_mixed_unknown_units_and_missing_exchange_safety(self) -> None:
        ds = generate_synthetic_research_dataset(seed=42, num_sessions=30)
        bars = ds["equity_bars"]["NIFTY"]
        regimes = ds["market_regimes"]

        # idx 12 -> missing OI
        miss_oi = prepare_features_for_session("NIFTY", ds["sessions"][12], bars, regimes, ds["fo_records"])
        self.assertFalse(miss_oi["fo_oi_verified"])
        self.assertIsNone(miss_oi["features"]["futures_oi_pct_change"])
        self.assertEqual(miss_oi["fo_exclusion_reason"], "MISSING_OI")

        # idx 15 -> unverified unit (None)
        unver_unit = prepare_features_for_session("NIFTY", ds["sessions"][15], bars, regimes, ds["fo_records"])
        self.assertFalse(unver_unit["fo_oi_verified"])
        self.assertIsNone(unver_unit["features"]["options_pcr"])
        self.assertEqual(unver_unit["fo_exclusion_reason"], "UNVERIFIED_OI_UNIT")

        # idx 18 -> mixed SHARES and LOTS
        mixed_unit = prepare_features_for_session("NIFTY", ds["sessions"][18], bars, regimes, ds["fo_records"])
        self.assertFalse(mixed_unit["fo_oi_verified"])
        self.assertIsNone(mixed_unit["features"]["options_pcr"])
        self.assertEqual(mixed_unit["fo_exclusion_reason"], "MIXED_OI_UNITS")
        self.assertEqual(mixed_unit["provenance"]["options_pcr_status"], "UNAVAILABLE_MIXED_UNITS")

        # idx 21 -> missing exchange rejected (never becomes NSE)
        miss_exch = prepare_features_for_session("NIFTY", ds["sessions"][21], bars, regimes, ds["fo_records"])
        self.assertFalse(miss_exch["fo_oi_verified"])
        self.assertIsNone(miss_exch["features"]["futures_oi_pct_change"])
        self.assertIsNone(miss_exch["features"]["options_pcr"])
        self.assertEqual(miss_exch["fo_exclusion_reason"], "MISSING_EXCHANGE")

    def test_04_hand_calculated_forward_labels_and_incomplete_horizons(self) -> None:
        bars = [
            {"session_date": "2026-10-01", "open": 100.0, "high": 105.0, "low": 98.0, "close": 102.0},
            {"session_date": "2026-10-02", "open": 100.0, "high": 110.0, "low": 95.0, "close": 105.0},   # T+1
            {"session_date": "2026-10-05", "open": 105.0, "high": 112.0, "low": 90.0, "close": 108.0},   # T+2
            {"session_date": "2026-10-06", "open": 108.0, "high": 115.0, "low": 101.0, "close": 110.0},  # T+3
            {"session_date": "2026-10-07", "open": 110.0, "high": 114.0, "low": 104.0, "close": 112.0},  # T+4
            {"session_date": "2026-10-08", "open": 112.0, "high": 120.0, "low": 106.0, "close": 120.0},  # T+5
        ]
        lbl = compute_forward_labels(bars, 0, horizons=(1, 3, 5))
        self.assertAlmostEqual(lbl["R_1"], 0.05, places=6)
        self.assertAlmostEqual(lbl["R_3"], 0.10, places=6)
        self.assertAlmostEqual(lbl["R_5"], 0.20, places=6)
        self.assertAlmostEqual(lbl["MAE_1"], -0.05, places=6)
        self.assertAlmostEqual(lbl["MAE_3"], -0.10, places=6)
        self.assertAlmostEqual(lbl["MAE_5"], -0.10, places=6)

        # Incomplete horizon at index 3 (only T+1 and T+2 exist -> R_3, R_5 must be None)
        inc = compute_forward_labels(bars, 3, horizons=(1, 3, 5))
        self.assertIsNotNone(inc["R_1"])
        self.assertIsNone(inc["R_3"])
        self.assertIsNone(inc["R_5"])
        self.assertIsNone(inc["MAE_3"])
        self.assertIsNone(inc["MAE_5"])

    def test_05_purging_and_embargo_prevent_train_test_overlap(self) -> None:
        sessions = [f"2026-10-{d:02d}" for d in range(1, 31)]
        splits = generate_walk_forward_splits(
            sessions, train_window=10, test_window=5, step=5, max_horizon=5, embargo_sessions=5
        )
        self.assertGreaterEqual(len(splits), 2)
        sess_to_idx = {s: i for i, s in enumerate(sessions)}

        for sp in splits:
            test_start_idx = sess_to_idx[sp["test_sessions"][0]]
            self.assertEqual(len(sp["embargoed_sessions"]) + len(sp["purged_overlap_sessions"]), 5)
            for tr_s in sp["train_sessions"]:
                tr_idx = sess_to_idx[tr_s]
                # Label interval [tr_idx + 1, tr_idx + max_horizon] must end strictly before test_start_idx
                self.assertLess(tr_idx + sp["max_horizon"], test_start_idx)
                self.assertLessEqual(tr_idx, test_start_idx - sp["embargo_sessions"] - 1)

    def test_06_matched_samples_and_coverage_counts(self) -> None:
        obs = [
            {"symbol": "NIFTY", "session_date": "2026-10-10", "baseline_eligible": True, "fo_oi_verified": True, "fo_exclusion_reason": None, "labels": {"R_1": 0.01}},
            {"symbol": "NIFTY", "session_date": "2026-10-11", "baseline_eligible": True, "fo_oi_verified": False, "fo_exclusion_reason": "MISSING_OI", "labels": {"R_1": -0.01}},
            {"symbol": "NIFTY", "session_date": "2026-10-12", "baseline_eligible": True, "fo_oi_verified": False, "fo_exclusion_reason": "UNVERIFIED_OR_MIXED_OI_UNITS", "labels": {"R_1": 0.02}},
            {"symbol": "NIFTY", "session_date": "2026-10-13", "baseline_eligible": False, "fo_oi_verified": True, "fo_exclusion_reason": None, "labels": {"R_1": 0.03}},
        ]
        matched = build_matched_samples(obs, target_key="R_1")
        self.assertEqual(matched["coverage"], {
            "total_baseline_coverage": 3,
            "verified_oi_coverage": 1,
            "excluded_missing_oi": 1,
            "excluded_unverified_units": 1,
            "excluded_missing_exchange": 0,
            "matched_sample_count": 1,
        })
        self.assertEqual(
            [(o["symbol"], o["session_date"]) for o in matched["group_b_matched_baseline"]],
            [(o["symbol"], o["session_date"]) for o in matched["group_c_matched_enhanced"]],
        )

    def test_07_costs_slippage_and_empty_or_zero_variance_metrics(self) -> None:
        empty = evaluate_predictions([], [], [])
        self.assertEqual(empty["status"], "INSUFFICIENT_SAMPLES")
        self.assertEqual(empty["r2_status"], "UNAVAILABLE_INSUFFICIENT_SAMPLES")
        self.assertIsNone(empty["oos_r2"])

        zero_var = evaluate_predictions([0.01, 0.01, 0.01], [0.02, 0.02, 0.02], [-0.01, -0.02, -0.01])
        self.assertEqual(zero_var["r2_status"], "UNAVAILABLE_ZERO_VARIANCE")
        self.assertIsNone(zero_var["oos_r2"])
        self.assertGreater(zero_var["mean_return"], zero_var["cost_scenarios"]["10bps"]["mean_net_return"])
        self.assertGreater(
            zero_var["cost_scenarios"]["10bps"]["mean_net_return"],
            zero_var["cost_scenarios"]["50bps"]["mean_net_return"],
        )

    def test_08_frozen_c_baseline_uptrend_unchanged(self) -> None:
        cfg_path = Path(__file__).resolve().parents[2] / "scratch" / "daily_research" / "frozen_c_baseline_uptrend.json"
        self.assertEqual(hashlib.sha256(cfg_path.read_bytes()).hexdigest(), EXPECTED_FROZEN_SHA256)

    def test_09_multi_symbol_drawdown_order_invariance_and_unavailable_portfolio(self) -> None:
        # Single symbol chronological drawdown remains OK and invariant to input ordering
        single_ordered = evaluate_predictions(
            [0.10, -0.20, 0.05],
            [0.01, 0.01, 0.01],
            [-0.01, -0.20, -0.01],
            symbols=["NIFTY", "NIFTY", "NIFTY"],
            session_dates=["2026-10-01", "2026-10-02", "2026-10-03"],
        )
        single_shuffled = evaluate_predictions(
            [0.05, 0.10, -0.20],
            [0.01, 0.01, 0.01],
            [-0.01, -0.01, -0.20],
            symbols=["NIFTY", "NIFTY", "NIFTY"],
            session_dates=["2026-10-03", "2026-10-01", "2026-10-02"],
        )
        self.assertEqual(single_ordered["hypothetical_drawdown_status"], "OK")
        self.assertAlmostEqual(single_ordered["hypothetical_max_drawdown"], 0.20, places=6)
        self.assertEqual(single_ordered["hypothetical_max_drawdown"], single_shuffled["hypothetical_max_drawdown"])

        # Multi-symbol: symbol-major vs interleaved produce identical per-symbol drawdown, combined is unavailable
        sym_major = evaluate_predictions(
            [0.10, -0.20, -0.10, 0.20],
            [0.01, 0.01, 0.01, 0.01],
            [-0.01, -0.20, -0.10, -0.01],
            symbols=["NIFTY", "NIFTY", "RELIANCE", "RELIANCE"],
            session_dates=["2026-10-01", "2026-10-02", "2026-10-01", "2026-10-02"],
        )
        interleaved = evaluate_predictions(
            [-0.10, 0.10, 0.20, -0.20],
            [0.01, 0.01, 0.01, 0.01],
            [-0.10, -0.01, -0.01, -0.20],
            symbols=["RELIANCE", "NIFTY", "RELIANCE", "NIFTY"],
            session_dates=["2026-10-01", "2026-10-01", "2026-10-02", "2026-10-02"],
        )
        self.assertIsNone(sym_major["hypothetical_max_drawdown"])
        self.assertEqual(sym_major["hypothetical_drawdown_status"], "UNAVAILABLE_PORTFOLIO_AGGREGATION_UNDEFINED")
        self.assertEqual(sym_major["per_symbol_hypothetical_max_drawdown"], {"NIFTY": 0.2, "RELIANCE": 0.1})
        self.assertEqual(
            sym_major["per_symbol_hypothetical_max_drawdown"],
            interleaved["per_symbol_hypothetical_max_drawdown"],
        )

    def test_10_multiple_simultaneous_exclusion_reasons_preserved(self) -> None:
        bars = [
            {"session_date": f"2026-10-{d:02d}", "open": 100.0, "high": 105.0, "low": 98.0, "close": 100.0 + d, "volume": 1000, "delivery_pct": 50.0}
            for d in range(1, 8)
        ]
        regimes = {b["session_date"]: "UPTREND" for b in bars}
        fo = [
            # Missing exchange AND missing OI on same symbol/date
            adapt_udiff_fo_row(
                {"TradDt": "2026-10-07", "FinInstrmTp": "IDF", "TckrSymb": "NIFTY", "XpryDt": "2026-10-29", "OpnIntrst": ""},
                source_exchange=None,
                source_oi_unit="SHARES",
            ),
            adapt_udiff_fo_row(
                {"TradDt": "2026-10-07", "FinInstrmTp": "IDO", "TckrSymb": "NIFTY", "XpryDt": "2026-10-29", "StrkPric": "100", "OptnTp": "CE", "OpnIntrst": ""},
                source_exchange="NSE",
                source_oi_unit="SHARES",
            ),
        ]
        feats = prepare_features_for_session("NIFTY", "2026-10-07", bars, regimes, fo)
        self.assertFalse(feats["fo_oi_verified"])
        self.assertEqual(feats["fo_exclusion_reason"], "MISSING_EXCHANGE")
        self.assertIn("MISSING_EXCHANGE", feats["fo_exclusion_reasons"])
        self.assertIn("MISSING_OI", feats["fo_exclusion_reasons"])
        self.assertEqual(feats["fo_exclusion_reason_counts"]["MISSING_EXCHANGE"], 1)
        self.assertEqual(feats["fo_exclusion_reason_counts"]["MISSING_OI"], 1)

    def test_11_length_mismatch_and_empty_matched_samples(self) -> None:
        mismatch = evaluate_predictions([0.01, 0.02], [0.01], [-0.01, -0.01])
        self.assertEqual(mismatch["status"], "INVALID_LENGTH_MISMATCH")
        self.assertEqual(mismatch["r2_status"], "UNAVAILABLE_INVALID_INPUT")
        self.assertEqual(mismatch["hypothetical_drawdown_status"], "UNAVAILABLE_INVALID_INPUT")
        self.assertIsNone(mismatch["hypothetical_max_drawdown"])

        # Empty matched samples -> explicit INSUFFICIENT_SAMPLES, no crash or zero-fabrication
        empty_exp = run_synthetic_walkforward_experiment(
            observations_override=[],
            sessions_override=[f"2026-10-{d:02d}" for d in range(1, 31)],
        )
        self.assertEqual(empty_exp["coverage"]["matched_sample_count"], 0)
        self.assertEqual(empty_exp["evaluations"]["B_matched_baseline"]["status"], "INSUFFICIENT_SAMPLES")
        self.assertEqual(empty_exp["evaluations"]["C_matched_enhanced"]["hypothetical_drawdown_status"], "UNAVAILABLE_INSUFFICIENT_SAMPLES")
        self.assertIsNone(empty_exp["incremental_b_vs_c"]["delta_oos_r2"])

    def test_12_missing_feature_values_excluded_training_only(self) -> None:
        train_obs = [
            {"features": {"ret_1d": 0.01, "futures_oi_pct_change": None}, "labels": {"R_1": 0.02}},
            {"features": {"ret_1d": 0.03, "futures_oi_pct_change": 0.10}, "labels": {"R_1": 0.04}},
        ]
        y_mean, weights, tr_means = _fit_simple_linear_score(train_obs, ("ret_1d", "futures_oi_pct_change"), "R_1")
        self.assertEqual(weights["futures_oi_pct_change"], 0.0)
        self.assertNotEqual(weights["ret_1d"], 0.0)

        # Test observation with None OI must not crash or impute zero
        pred = _predict_simple_linear_score(
            {"features": {"ret_1d": 0.02, "futures_oi_pct_change": None}},
            y_mean,
            weights,
            tr_means,
        )
        self.assertAlmostEqual(pred, y_mean, places=6)

    def test_13_fold_level_outputs_matched_counts_and_limitations(self) -> None:
        exp = run_synthetic_walkforward_experiment(seed=42, num_sessions=45)
        self.assertEqual(exp["data_kind"], "SYNTHETIC")
        self.assertEqual(exp["predictive_validity"], "NOT_ESTABLISHED")
        self.assertEqual(exp["real_market_research"], "NOT_PERFORMED")

        # Pooled metrics remain available
        self.assertEqual(exp["evaluations"]["B_matched_baseline"]["status"], "OK")
        self.assertEqual(exp["evaluations"]["C_matched_enhanced"]["status"], "OK")

        folds = exp["fold_results"]
        self.assertEqual(len(folds), exp["splits_count"])
        for idx, f in enumerate(folds):
            self.assertEqual(f["fold_index"], idx)
            self.assertEqual(f["baseline_train_obs_count"], f["enhanced_train_obs_count"])
            self.assertEqual(f["baseline_test_obs_count"], f["enhanced_test_obs_count"])
            self.assertEqual(f["matched_observation_count"], f["baseline_test_obs_count"])
            self.assertIn("oos_r2_delta", f["deltas"])
            self.assertIn("directional_accuracy_delta", f["deltas"])

        fs = exp["fold_summary"]
        self.assertEqual(fs["total_folds_count"], len(folds))
        self.assertFalse(fs["oos_r2_delta_summary"]["is_statistical_significance"])
        self.assertGreaterEqual(len(fs["statistical_limitations"]), 4)

    def test_14_fold_delta_summary_and_unavailable_folds(self) -> None:
        summary = _summarize_fold_deltas([0.10, -0.05, 0.0, 0.20, None])
        self.assertEqual(summary["evaluated_folds_count"], 4)
        self.assertEqual(summary["unavailable_folds_count"], 1)
        self.assertEqual(summary["summary_status"], "OK")
        self.assertFalse(summary["is_statistical_significance"])
        self.assertAlmostEqual(summary["mean_fold_delta"], 0.0625, places=6)
        self.assertAlmostEqual(summary["median_fold_delta"], 0.05, places=6)
        self.assertAlmostEqual(summary["min_fold_delta"], -0.05, places=6)
        self.assertAlmostEqual(summary["max_fold_delta"], 0.20, places=6)
        self.assertEqual(summary["positive_deltas_count"], 2)
        self.assertEqual(summary["negative_deltas_count"], 1)
        self.assertEqual(summary["zero_deltas_count"], 1)

        all_none = _summarize_fold_deltas([None, None])
        self.assertEqual(all_none["evaluated_folds_count"], 0)
        self.assertEqual(all_none["unavailable_folds_count"], 2)
        self.assertEqual(all_none["summary_status"], "UNAVAILABLE_NO_EVALUATED_FOLDS")
        self.assertIsNone(all_none["mean_fold_delta"])

    def test_15_cost_denominators_no_trade_and_directional_zero_policy(self) -> None:
        # 4 eligible observations, only 2 entered (y_pred > 0.0):
        # obs 0: yt=0.02, yp=0.01 (entered, positive hit)
        # obs 1: yt=-0.01, yp=0.01 (entered, miss)
        # obs 2: yt=0.00, yp=0.00 (not entered, threshold tie -> NOT a hit)
        # obs 3: yt=-0.02, yp=-0.01 (not entered, negative hit)
        res = evaluate_predictions(
            [0.02, -0.01, 0.00, -0.02],
            [0.01, 0.01, 0.00, -0.01],
            [-0.005, -0.01, -0.005, -0.02],
        )
        self.assertEqual(res["directional_accuracy_policy"], "STRICT_SIGN_AGREEMENT_EXCLUDING_THRESHOLD_TIES")
        self.assertEqual(res["directional_tie_count"], 1)
        self.assertAlmostEqual(res["directional_accuracy"], 0.5, places=6)  # 2 hits out of 4

        self.assertEqual(res["eligible_observation_count"], 4)
        self.assertEqual(res["entered_trade_count"], 2)
        self.assertEqual(res["non_entered_observation_count"], 2)

        cs10 = res["cost_scenarios"]["10bps"]
        self.assertEqual(cs10["cost_assumption_status"], "HYPOTHETICAL_ROUND_TRIP_BPS")
        self.assertEqual(cs10["entered_trade_denominator"], "entered_trade_count")
        self.assertEqual(cs10["eligible_observation_denominator"], "eligible_observation_count")
        self.assertAlmostEqual(cs10["gross_return_over_entered_trades"], 0.01, places=6)
        self.assertAlmostEqual(cs10["net_return_over_entered_trades"], 0.008, places=6)
        self.assertAlmostEqual(cs10["avg_net_return_per_entered_trade"], 0.004, places=6)
        self.assertAlmostEqual(cs10["avg_net_contribution_per_eligible_observation"], 0.002, places=6)

        # No-trade scenario: 0 entered trades -> avg_net_return_per_entered_trade is None
        no_trade = evaluate_predictions([0.01, -0.01], [0.0, -0.01], [-0.01, -0.01])
        self.assertEqual(no_trade["entered_trade_count"], 0)
        self.assertIsNone(no_trade["cost_scenarios"]["10bps"]["avg_net_return_per_entered_trade"])
        self.assertEqual(no_trade["cost_scenarios"]["10bps"]["avg_net_contribution_per_eligible_observation"], 0.0)


if __name__ == "__main__":
    unittest.main()
