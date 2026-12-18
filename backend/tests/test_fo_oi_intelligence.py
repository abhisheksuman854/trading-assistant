import hashlib
import json
import unittest
from pathlib import Path
from typing import Any, Dict

from backend.app.core.fo_oi_intelligence import (
    consolidate_fo_records,
    evaluate_futures_oi,
    evaluate_options_oi_distribution,
    validate_and_normalize_fo_record,
)

EXPECTED_FROZEN_SHA256 = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


def _fut(
    *,
    underlying: str = "NIFTY",
    inst_type: str = "IDF",
    expiry: str = "2026-12-29",
    session_date: str = "2026-12-15",
    oi: Any = 100000,
    change_in_oi: Any = 5000,
    futures_price: Any = 24500.0,
    underlying_price: Any = 24450.0,
    volume: Any = 25000,
    oi_unit: Any = None,
    lot_size: Any = None,
    source_file: str | None = "BhavCopy_NSE_FO_20261215.csv.zip",
) -> Dict[str, Any]:
    return {
        "exchange": "NSE",
        "underlying_symbol": underlying,
        "instrument_type": inst_type,
        "expiry_date": expiry,
        "session_date": session_date,
        "oi": oi,
        "change_in_oi": change_in_oi,
        "futures_price": futures_price,
        "underlying_price": underlying_price,
        "volume": volume,
        "oi_unit": oi_unit,
        "lot_size": lot_size,
        "source_file": source_file,
    }


def _opt(
    *,
    underlying: str = "NIFTY",
    inst_type: str = "IDO",
    expiry: str = "2026-12-29",
    strike: Any = 24500.0,
    option_type: Any = "CE",
    session_date: str = "2026-12-15",
    oi: Any = 50000,
    change_in_oi: Any = 1000,
    volume: Any = 10000,
    oi_unit: Any = "SHARES",
    source_file: str | None = "BhavCopy_NSE_FO_20261215.csv.zip",
) -> Dict[str, Any]:
    return {
        "exchange": "NSE",
        "underlying_symbol": underlying,
        "instrument_type": inst_type,
        "expiry_date": expiry,
        "strike_price": strike,
        "option_type": option_type,
        "session_date": session_date,
        "oi": oi,
        "change_in_oi": change_in_oi,
        "volume": volume,
        "oi_unit": oi_unit,
        "source_file": source_file,
    }


class TestFoOiIntelligence(unittest.TestCase):
    def test_01_valid_futures_ce_and_pe_records(self) -> None:
        f = validate_and_normalize_fo_record(_fut())
        ce = validate_and_normalize_fo_record(_opt(option_type="CE"))
        pe = validate_and_normalize_fo_record(_opt(option_type="PE"))
        self.assertEqual(f["validation_status"], "VALID")
        self.assertIsNone(f["strike_price"])
        self.assertIsNone(f["option_type"])
        self.assertEqual(ce["validation_status"], "VALID")
        self.assertEqual(ce["option_type"], "CE")
        self.assertEqual(pe["validation_status"], "VALID")
        self.assertEqual(pe["option_type"], "PE")

    def test_02_missing_oi_vs_valid_zero_oi_and_negative_oi(self) -> None:
        miss = validate_and_normalize_fo_record(_fut(oi=None))
        self.assertEqual(miss["validation_status"], "MISSING_OI")
        self.assertIsNone(miss["oi"])

        zero = validate_and_normalize_fo_record(_fut(oi=0))
        self.assertEqual(zero["validation_status"], "VALID")
        self.assertEqual(zero["oi"], 0)

        neg = validate_and_normalize_fo_record(_fut(oi=-10))
        self.assertEqual(neg["validation_status"], "NEGATIVE_OI")

    def test_03_missing_change_in_oi_and_negative_volume(self) -> None:
        miss_coi = validate_and_normalize_fo_record(_fut(change_in_oi=None))
        self.assertEqual(miss_coi["validation_status"], "VALID")
        self.assertIsNone(miss_coi["change_in_oi"])
        self.assertIn("MISSING_CHANGE_IN_OI", miss_coi["quality_flags"])

        neg_vol = validate_and_normalize_fo_record(_fut(volume=-1))
        self.assertEqual(neg_vol["validation_status"], "NEGATIVE_VOLUME")

    def test_04_invalid_identity_and_expired_contract(self) -> None:
        bad_fut = validate_and_normalize_fo_record({**_fut(), "strike_price": 24500.0})
        self.assertEqual(bad_fut["validation_status"], "FUTURES_MUST_NOT_HAVE_STRIKE_OR_OPTION_TYPE")

        bad_opt = validate_and_normalize_fo_record(_opt(strike=None, option_type="XX"))
        self.assertIn("INVALID_OR_MISSING_OPTION_STRIKE", bad_opt["validation_errors"])
        self.assertIn("INVALID_OR_MISSING_OPTION_TYPE", bad_opt["validation_errors"])

        expired = validate_and_normalize_fo_record(_fut(session_date="2026-12-15", expiry="2026-12-10"))
        self.assertEqual(expired["validation_status"], "EXPIRED_CONTRACT")

    def test_05_exact_duplicate_and_permanent_conflict_tracking(self) -> None:
        r1 = _fut(oi=1000, source_file="file1.zip")
        r2 = _fut(oi=1000, source_file="file2.zip")
        acc, exc = consolidate_fo_records([r1, r2])
        self.assertEqual(len(acc), 1)
        self.assertEqual(len(exc), 0)
        only = next(iter(acc.values()))
        self.assertEqual(only["duplicate_record_status"], "EXACT_DUPLICATE_DEDUPLICATED")
        self.assertEqual(only["provenance"]["secondary_sources"], ["file2.zip"])

        # 3 & 4 conflicting records where 3rd matches 1st
        c1 = _fut(oi=1000)
        c2 = _fut(oi=2000)
        c3 = _fut(oi=1000)
        c4 = _fut(oi=3000)
        acc_c, exc_c = consolidate_fo_records([c1, c2, c3, c4])
        self.assertEqual(len(acc_c), 0)
        self.assertEqual(len(exc_c), 4)
        self.assertTrue(all(x["validation_status"] == "CONFLICTING_DUPLICATES" for x in exc_c))

    def test_06_contract_separation_by_expiry_underlying_type_strike_ce_pe(self) -> None:
        recs = [
            _fut(underlying="NIFTY", expiry="2026-12-29"),
            _fut(underlying="NIFTY", expiry="2027-01-27"),
            _fut(underlying="BANKNIFTY", expiry="2026-12-29"),
            _opt(underlying="NIFTY", expiry="2026-12-29", strike=24500.0, option_type="CE"),
            _opt(underlying="NIFTY", expiry="2026-12-29", strike=24600.0, option_type="CE"),
            _opt(underlying="NIFTY", expiry="2026-12-29", strike=24500.0, option_type="PE"),
        ]
        acc, exc = consolidate_fo_records(recs)
        self.assertEqual(len(acc), 6)
        self.assertEqual(len(exc), 0)

    def test_07_futures_price_oi_quadrants_and_zero_unavailable_changes(self) -> None:
        cases = [
            ("PRICE_UP_OI_UP", 100.0, 1000, 105.0, 1200),
            ("PRICE_DOWN_OI_UP", 100.0, 1000, 95.0, 1200),
            ("PRICE_UP_OI_DOWN", 100.0, 1000, 105.0, 800),
            ("PRICE_DOWN_OI_DOWN", 100.0, 1000, 95.0, 800),
            ("NEUTRAL_OR_UNAVAILABLE", 100.0, 1000, 100.0, 1200),
        ]
        for expected_q, p1, o1, p2, o2 in cases:
            recs = [
                _fut(session_date="2026-12-14", futures_price=p1, oi=o1),
                _fut(session_date="2026-12-15", futures_price=p2, oi=o2),
            ]
            out = evaluate_futures_oi(recs, "2026-12-15")
            self.assertEqual(out["contracts"][0]["price_oi_quadrant"], expected_q)

        # Missing previous session -> unavailable changes
        single = evaluate_futures_oi([_fut(session_date="2026-12-15")], "2026-12-15")
        c = single["contracts"][0]
        self.assertIsNone(c["previous_oi"])
        self.assertIsNone(c["oi_change"])
        self.assertEqual(c["price_oi_quadrant"], "NEUTRAL_OR_UNAVAILABLE")

    def test_08_futures_basis_and_rollover_window(self) -> None:
        # Within 3 calendar days of expiry -> rollover True, basis = 24500 - 24450 = 50.0
        in_roll = evaluate_futures_oi(
            [_fut(session_date="2026-12-26", expiry="2026-12-29", futures_price=24500.0, underlying_price=24450.0)],
            "2026-12-26",
        )
        c_in = in_roll["contracts"][0]
        self.assertTrue(c_in["is_rollover_window"])
        self.assertEqual(c_in["days_to_expiry"], 3)
        self.assertEqual(c_in["basis"], 50.0)

        # Outside 3 calendar days, missing underlying price -> basis unavailable
        out_roll = evaluate_futures_oi(
            [_fut(session_date="2026-12-15", expiry="2026-12-29", futures_price=24500.0, underlying_price=None)],
            "2026-12-15",
        )
        c_out = out_roll["contracts"][0]
        self.assertFalse(c_out["is_rollover_window"])
        self.assertEqual(c_out["days_to_expiry"], 14)
        self.assertIsNone(c_out["basis"])
        self.assertEqual(c_out["basis_status"], "UNAVAILABLE")

    def test_09_options_pcr_strike_aggregation_and_expiry_isolation(self) -> None:
        recs = [
            _fut(session_date="2026-12-15", expiry="2026-12-29", oi=999999),  # futures must not mix into PCR
            _opt(expiry="2026-12-29", strike=24500.0, option_type="CE", oi=10000),
            _opt(expiry="2026-12-29", strike=24600.0, option_type="CE", oi=30000),
            _opt(expiry="2026-12-29", strike=24400.0, option_type="PE", oi=20000),
            _opt(expiry="2026-12-29", strike=24500.0, option_type="PE", oi=40000),
            # Separate expiry
            _opt(expiry="2027-01-27", strike=24500.0, option_type="CE", oi=5000),
            _opt(expiry="2027-01-27", strike=24500.0, option_type="PE", oi=5000),
        ]
        out = evaluate_options_oi_distribution(recs, "2026-12-15")
        exp1 = out["expiries"]["NSE:NIFTY:2026-12-29"]
        self.assertEqual(exp1["total_call_oi"], 40000)
        self.assertEqual(exp1["total_put_oi"], 60000)
        self.assertEqual(exp1["pcr"], 1.5)
        self.assertEqual(exp1["top_call_oi_strikes"][0]["strike"], 24600.0)
        self.assertEqual(exp1["top_put_oi_strikes"][0]["strike"], 24500.0)

        exp2 = out["expiries"]["NSE:NIFTY:2027-01-27"]
        self.assertEqual(exp2["pcr"], 1.0)

    def test_10_options_zero_call_oi_and_zero_put_oi(self) -> None:
        zero_call = evaluate_options_oi_distribution(
            [_opt(option_type="CE", oi=0), _opt(option_type="PE", oi=5000)],
            "2026-12-15",
        )["expiries"]["NSE:NIFTY:2026-12-29"]
        self.assertIsNone(zero_call["pcr"])
        self.assertEqual(zero_call["pcr_status"], "UNAVAILABLE_ZERO_CALL_OI")

        zero_put = evaluate_options_oi_distribution(
            [_opt(option_type="CE", oi=5000), _opt(option_type="PE", oi=0)],
            "2026-12-15",
        )["expiries"]["NSE:NIFTY:2026-12-29"]
        self.assertEqual(zero_put["pcr"], 0.0)
        self.assertEqual(zero_put["pcr_status"], "OK")

    def test_11_no_future_leakage_unit_preservation_provenance_and_determinism(self) -> None:
        base_recs = [
            _fut(session_date="2026-12-14", futures_price=24400.0, oi=10000, oi_unit=None, lot_size=65),
            _fut(session_date="2026-12-15", futures_price=24500.0, oi=12000, oi_unit=None, lot_size=65),
        ]
        future_rec = _fut(session_date="2026-12-16", futures_price=26000.0, oi=999999, oi_unit=None, lot_size=65)

        r_no_future = evaluate_futures_oi(base_recs, "2026-12-15")
        r_with_future = evaluate_futures_oi(base_recs + [future_rec], "2026-12-15")
        self.assertEqual(json.dumps(r_no_future, sort_keys=True), json.dumps(r_with_future, sort_keys=True))

        c = r_no_future["contracts"][0]
        self.assertEqual(c["current_oi"], 12000)  # not silently divided/multiplied by lot_size=65
        self.assertEqual(c["oi_unit"], "UNKNOWN")
        self.assertEqual(c["oi_unit_status"], "UNAVAILABLE")
        self.assertEqual(c["provenance"]["lot_size"], 65)
        self.assertEqual(c["provenance"]["source_file"], "BhavCopy_NSE_FO_20261215.csv.zip")

    def test_12_frozen_c_baseline_uptrend_unchanged(self) -> None:
        cfg_path = Path(__file__).resolve().parents[2] / "scratch" / "daily_research" / "frozen_c_baseline_uptrend.json"
        self.assertEqual(hashlib.sha256(cfg_path.read_bytes()).hexdigest(), EXPECTED_FROZEN_SHA256)

    def test_13_options_verified_units_shares_and_lots(self) -> None:
        for unit in ("SHARES", "LOTS"):
            recs = [
                _opt(option_type="CE", strike=24500.0, oi=1000, oi_unit=unit),
                _opt(option_type="PE", strike=24500.0, oi=1500, oi_unit=unit),
            ]
            exp = evaluate_options_oi_distribution(recs, "2026-12-15")["expiries"]["NSE:NIFTY:2026-12-29"]
            self.assertEqual(exp["oi_unit"], unit)
            self.assertEqual(exp["oi_unit_status"], "KNOWN")
            self.assertEqual(exp["aggregation_status"], "OK")
            self.assertEqual(exp["total_call_oi"], 1000)
            self.assertEqual(exp["total_put_oi"], 1500)
            self.assertEqual(exp["pcr"], 1.5)
            self.assertEqual(exp["pcr_status"], "OK")

    def test_14_options_unavailable_or_unknown_unverified_units_never_ok(self) -> None:
        for raw_unit, exp_unit, exp_status in (
            (None, "UNKNOWN", "UNAVAILABLE"),
            ("CUSTOM_UNVERIFIED", "CUSTOM_UNVERIFIED", "UNKNOWN"),
        ):
            recs = [
                _opt(option_type="CE", strike=24500.0, oi=1000, oi_unit=raw_unit),
                _opt(option_type="PE", strike=24500.0, oi=1500, oi_unit=raw_unit),
            ]
            exp = evaluate_options_oi_distribution(recs, "2026-12-15")["expiries"]["NSE:NIFTY:2026-12-29"]
            self.assertEqual(exp["oi_unit"], exp_unit)
            self.assertEqual(exp["oi_unit_status"], exp_status)
            self.assertEqual(exp["aggregation_status"], "UNAVAILABLE_UNVERIFIED_UNITS")
            self.assertEqual(exp["pcr_status"], "UNAVAILABLE_UNVERIFIED_UNITS")
            self.assertIsNone(exp["pcr"])
            self.assertIsNone(exp["total_call_oi"])
            self.assertIsNone(exp["total_put_oi"])
            self.assertEqual(exp["call_oi_by_strike"], {})
            self.assertEqual(exp["put_oi_by_strike"], {})
            self.assertIn("OI_UNIT_UNVERIFIED", exp["quality_flags"])

    def test_15_options_mixed_units_suppresses_pcr_totals_and_strikes(self) -> None:
        for u1, u2 in (("SHARES", "LOTS"), ("SHARES", None)):
            recs = [
                _opt(option_type="CE", strike=24500.0, oi=1000, oi_unit=u1),
                _opt(option_type="PE", strike=24500.0, oi=2000, oi_unit=u2),
            ]
            exp = evaluate_options_oi_distribution(recs, "2026-12-15")["expiries"]["NSE:NIFTY:2026-12-29"]
            self.assertEqual(exp["oi_unit"], "MIXED_UNITS")
            self.assertEqual(exp["oi_unit_status"], "MIXED")
            self.assertEqual(exp["aggregation_status"], "UNAVAILABLE_MIXED_UNITS")
            self.assertEqual(exp["pcr_status"], "UNAVAILABLE_MIXED_UNITS")
            self.assertIsNone(exp["pcr"])
            self.assertIsNone(exp["total_call_oi"])
            self.assertIsNone(exp["total_put_oi"])
            self.assertEqual(exp["call_oi_by_strike"], {})
            self.assertEqual(exp["put_oi_by_strike"], {})
            self.assertEqual(exp["top_call_oi_strikes"], [])
            self.assertEqual(exp["top_put_oi_strikes"], [])
            self.assertIn("MIXED_OI_UNITS", exp["quality_flags"])
            self.assertTrue(len(exp["incompatible_units"]) > 1)

    def test_16_options_missing_side_and_both_zero_distinct_statuses(self) -> None:
        miss_call = evaluate_options_oi_distribution(
            [_opt(option_type="PE", oi=5000, oi_unit="SHARES")], "2026-12-15"
        )["expiries"]["NSE:NIFTY:2026-12-29"]
        self.assertIsNone(miss_call["total_call_oi"])
        self.assertEqual(miss_call["total_put_oi"], 5000)
        self.assertIsNone(miss_call["pcr"])
        self.assertEqual(miss_call["pcr_status"], "UNAVAILABLE_MISSING_CALL_SIDE")

        miss_put = evaluate_options_oi_distribution(
            [_opt(option_type="CE", oi=5000, oi_unit="SHARES")], "2026-12-15"
        )["expiries"]["NSE:NIFTY:2026-12-29"]
        self.assertEqual(miss_put["total_call_oi"], 5000)
        self.assertIsNone(miss_put["total_put_oi"])
        self.assertIsNone(miss_put["pcr"])
        self.assertEqual(miss_put["pcr_status"], "UNAVAILABLE_MISSING_PUT_SIDE")

        both_zero = evaluate_options_oi_distribution(
            [_opt(option_type="CE", oi=0, oi_unit="SHARES"), _opt(option_type="PE", oi=0, oi_unit="SHARES")],
            "2026-12-15",
        )["expiries"]["NSE:NIFTY:2026-12-29"]
        self.assertEqual(both_zero["total_call_oi"], 0)
        self.assertEqual(both_zero["total_put_oi"], 0)
        self.assertIsNone(both_zero["pcr"])
        self.assertEqual(both_zero["pcr_status"], "UNAVAILABLE_ZERO_BOTH_OI")

    def test_17_deterministic_strike_tie_breaking(self) -> None:
        recs = [
            _opt(option_type="CE", strike=24700.0, oi=20000, oi_unit="SHARES"),
            _opt(option_type="CE", strike=24500.0, oi=20000, oi_unit="SHARES"),
            _opt(option_type="CE", strike=24600.0, oi=20000, oi_unit="SHARES"),
            _opt(option_type="PE", strike=24400.0, oi=15000, oi_unit="SHARES"),
        ]
        exp = evaluate_options_oi_distribution(recs, "2026-12-15", top_n_strikes=2)["expiries"]["NSE:NIFTY:2026-12-29"]
        self.assertEqual(
            exp["top_call_oi_strikes"],
            [{"strike": 24500.0, "oi": 20000}, {"strike": 24600.0, "oi": 20000}],
        )

    def test_18_duplicate_metadata_conflicts_and_permanent_tracking(self) -> None:
        # Same numeric values, conflicting oi_unit
        acc_u, exc_u = consolidate_fo_records([
            _fut(oi=1000, oi_unit="SHARES", source_file="a.zip"),
            _fut(oi=1000, oi_unit="LOTS", source_file="b.zip"),
            _fut(oi=1000, oi_unit="SHARES", source_file="c.zip"),
        ])
        self.assertEqual(len(acc_u), 0)
        self.assertEqual(len(exc_u), 3)
        self.assertTrue(all(x["validation_status"] == "CONFLICTING_DUPLICATES" for x in exc_u))
        self.assertIn("CONFLICTING_METADATA", exc_u[0]["quality_flags"])

        # Same numeric values, conflicting lot_size
        acc_l, exc_l = consolidate_fo_records([
            _fut(oi=1000, oi_unit="SHARES", lot_size=65),
            _fut(oi=1000, oi_unit="SHARES", lot_size=75),
        ])
        self.assertEqual(len(acc_l), 0)
        self.assertEqual(len(exc_l), 2)

        # Same numeric values, conflicting instrument_token
        acc_t, exc_t = consolidate_fo_records([
            {**_fut(oi=1000, oi_unit="SHARES"), "instrument_token": "111"},
            {**_fut(oi=1000, oi_unit="SHARES"), "instrument_token": "222"},
        ])
        self.assertEqual(len(acc_t), 0)
        self.assertEqual(len(exc_t), 2)

    def test_19_options_future_exclusion_and_multi_underlying_expiry_isolation(self) -> None:
        recs = [
            _opt(underlying="NIFTY", expiry="2026-12-29", strike=24500.0, option_type="CE", oi=1000, oi_unit="SHARES"),
            _opt(underlying="NIFTY", expiry="2026-12-29", strike=24500.0, option_type="PE", oi=2000, oi_unit="SHARES"),
            _opt(underlying="BANKNIFTY", expiry="2026-12-29", strike=52000.0, option_type="CE", oi=3000, oi_unit="SHARES"),
            _opt(underlying="BANKNIFTY", expiry="2026-12-29", strike=52000.0, option_type="PE", oi=3000, oi_unit="SHARES"),
            _opt(underlying="NIFTY", expiry="2026-12-29", strike=24500.0, option_type="CE", session_date="2026-12-16", oi=999999, oi_unit="SHARES"),
        ]
        out = evaluate_options_oi_distribution(recs, "2026-12-15")
        self.assertEqual(sorted(out["expiries"].keys()), ["NSE:BANKNIFTY:2026-12-29", "NSE:NIFTY:2026-12-29"])
        self.assertEqual(out["expiries"]["NSE:NIFTY:2026-12-29"]["pcr"], 2.0)
        self.assertEqual(out["expiries"]["NSE:BANKNIFTY:2026-12-29"]["pcr"], 1.0)

    def test_20_expiry_day_zero_basis_and_datetime_date_support(self) -> None:
        from datetime import date as dt_date

        # Expiry day (days_to_expiry == 0) + basis == 0.0 (valid, not UNAVAILABLE)
        out = evaluate_futures_oi(
            [_fut(session_date="2026-12-29", expiry="2026-12-29", futures_price=24500.0, underlying_price=24500.0)],
            "2026-12-29",
        )
        c = out["contracts"][0]
        self.assertEqual(c["days_to_expiry"], 0)
        self.assertTrue(c["is_rollover_window"])
        self.assertEqual(c["basis"], 0.0)
        self.assertEqual(c["basis_status"], "OK")

        # datetime.date input support
        d_rec = validate_and_normalize_fo_record(
            _fut(session_date=dt_date(2026, 12, 15), expiry=dt_date(2026, 12, 29))  # type: ignore[arg-type]
        )
        self.assertEqual(d_rec["validation_status"], "VALID")
        self.assertEqual(d_rec["session_date"], "2026-12-15")
        self.assertEqual(d_rec["expiry_date"], "2026-12-29")

    def test_21_exchange_identity_missing_empty_and_normalization(self) -> None:
        for bad_exch in (None, "", "   "):
            rec = validate_and_normalize_fo_record({**_fut(), "exchange": bad_exch})
            self.assertEqual(rec["validation_status"], "MISSING_EXCHANGE")
            self.assertIsNone(rec["exchange"])
            self.assertIsNone(rec["canonical_contract_id"])

        unavail = validate_and_normalize_fo_record({**_fut(), "exchange": "NSE", "exchange_status": "UNAVAILABLE"})
        self.assertEqual(unavail["validation_status"], "MISSING_EXCHANGE")
        self.assertIsNone(unavail["canonical_contract_id"])

        nse_norm = validate_and_normalize_fo_record({**_fut(), "exchange": "nse"})
        bse_norm = validate_and_normalize_fo_record({**_fut(), "exchange": " BSE "})
        self.assertEqual(nse_norm["validation_status"], "VALID")
        self.assertEqual(nse_norm["exchange"], "NSE")
        self.assertEqual(bse_norm["validation_status"], "VALID")
        self.assertEqual(bse_norm["exchange"], "BSE")

    def test_22_cross_exchange_isolation_nse_vs_bse(self) -> None:
        nse_fut = {**_fut(oi=10000), "exchange": "NSE"}
        bse_fut = {**_fut(oi=25000), "exchange": "BSE"}
        nse_ce = {**_opt(option_type="CE", oi=1000, oi_unit="SHARES"), "exchange": "NSE"}
        nse_pe = {**_opt(option_type="PE", oi=2000, oi_unit="SHARES"), "exchange": "NSE"}
        bse_ce = {**_opt(option_type="CE", oi=5000, oi_unit="SHARES"), "exchange": "BSE"}
        bse_pe = {**_opt(option_type="PE", oi=5000, oi_unit="SHARES"), "exchange": "BSE"}

        acc, exc = consolidate_fo_records([nse_fut, bse_fut])
        self.assertEqual(len(acc), 2)
        self.assertEqual(len(exc), 0)
        cids = list(acc.keys())
        self.assertNotEqual(cids[0], cids[1])

        fut_nse = evaluate_futures_oi([nse_fut, bse_fut], "2026-12-15", exchange="NSE")
        fut_bse = evaluate_futures_oi([nse_fut, bse_fut], "2026-12-15", exchange="BSE")
        self.assertEqual(len(fut_nse["contracts"]), 1)
        self.assertEqual(fut_nse["contracts"][0]["exchange"], "NSE")
        self.assertEqual(fut_nse["contracts"][0]["current_oi"], 10000)
        self.assertEqual(len(fut_bse["contracts"]), 1)
        self.assertEqual(fut_bse["contracts"][0]["exchange"], "BSE")
        self.assertEqual(fut_bse["contracts"][0]["current_oi"], 25000)

        all_opts = [nse_ce, nse_pe, bse_ce, bse_pe]
        opt_nse = evaluate_options_oi_distribution(all_opts, "2026-12-15", exchange="NSE")
        opt_bse = evaluate_options_oi_distribution(all_opts, "2026-12-15", exchange="BSE")
        self.assertEqual(list(opt_nse["expiries"].keys()), ["NSE:NIFTY:2026-12-29"])
        self.assertEqual(opt_nse["expiries"]["NSE:NIFTY:2026-12-29"]["pcr"], 2.0)
        self.assertEqual(list(opt_bse["expiries"].keys()), ["BSE:NIFTY:2026-12-29"])
        self.assertEqual(opt_bse["expiries"]["BSE:NIFTY:2026-12-29"]["pcr"], 1.0)

    def test_23_direct_negative_zero_missing_and_positive_futures_price(self) -> None:
        neg_px = validate_and_normalize_fo_record(_fut(futures_price=-10.0))
        self.assertEqual(neg_px["validation_status"], "NEGATIVE_FUTURES_PRICE")
        self.assertIsNone(neg_px["futures_price"])

        zero_px = validate_and_normalize_fo_record(_fut(futures_price=0.0))
        self.assertEqual(zero_px["validation_status"], "VALID")
        self.assertEqual(zero_px["futures_price"], 0.0)
        zero_basis = evaluate_futures_oi([_fut(futures_price=0.0, underlying_price=24450.0)], "2026-12-15")
        self.assertEqual(zero_basis["contracts"][0]["basis_status"], "UNAVAILABLE")

        miss_px = validate_and_normalize_fo_record(_fut(futures_price=None))
        self.assertEqual(miss_px["validation_status"], "VALID")
        self.assertIsNone(miss_px["futures_price"])

        pos_px = validate_and_normalize_fo_record(_fut(futures_price=24500.0))
        self.assertEqual(pos_px["validation_status"], "VALID")
        self.assertEqual(pos_px["futures_price"], 24500.0)

    def test_24_excluded_count_dataset_wide_semantics(self) -> None:
        recs = [
            _fut(session_date="2026-12-14", oi=None),          # invalid before target
            _fut(session_date="2026-12-15", oi=10000),         # valid on target
            _fut(session_date="2026-12-16", oi=-5),            # invalid after target
        ]
        out = evaluate_futures_oi(recs, "2026-12-15")
        self.assertEqual(len(out["contracts"]), 1)
        self.assertEqual(out["excluded_count"], 2)
        self.assertEqual(out["excluded_count_scope"], "ALL_SUPPLIED_RECORDS")


if __name__ == "__main__":
    unittest.main()
