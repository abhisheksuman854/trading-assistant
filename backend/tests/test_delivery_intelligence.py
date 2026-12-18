import hashlib
import json
import unittest
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List

from backend.app.core.delivery_intelligence import (
    combine_delivery_with_market_context,
    consolidate_delivery_records,
    evaluate_delivery_history,
    parse_nse_mto_dat,
    parse_nse_mto_dat_with_diagnostics,
    parse_sec_bhavdata_full_csv,
    validate_and_compute_delivery_record,
)

EXPECTED_FROZEN_SHA256 = "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"


def _make_dates(count: int, start: date = date(2026, 11, 1)) -> List[str]:
    out: List[str] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _rec(
    dt: str,
    *,
    isin: str | None = "INE001A01036",
    symbol: str | None = "RELIANCE",
    series: str | None = "EQ",
    traded_qty: Any = 1000,
    deliverable_qty: Any = 500,
    source_file: str | None = None,
) -> Dict[str, Any]:
    return {
        "date": dt,
        "isin": isin,
        "symbol": symbol,
        "series": series,
        "traded_qty": traded_qty,
        "deliverable_qty": deliverable_qty,
        "source_file": source_file,
    }


class TestDeliveryIntelligence(unittest.TestCase):
    def test_01_correct_delivery_percentage_calculation(self) -> None:
        out = validate_and_compute_delivery_record(_rec("2026-12-15", traded_qty=2000, deliverable_qty=750))
        self.assertEqual(out["validation_status"], "VALID")
        self.assertEqual(out["delivery_percentage"], 37.5)
        self.assertEqual(out["traded_qty"], 2000)
        self.assertEqual(out["deliverable_qty"], 750)

    def test_02_zero_traded_quantity_unavailable_no_divide_by_zero(self) -> None:
        out = validate_and_compute_delivery_record(_rec("2026-12-15", traded_qty=0, deliverable_qty=0))
        self.assertEqual(out["validation_status"], "UNAVAILABLE_ZERO_TRADED_QTY")
        self.assertIsNone(out["delivery_percentage"])
        self.assertIn("ZERO_TRADED_QTY", out["quality_flags"])

    def test_03_missing_deliverable_and_traded_quantities(self) -> None:
        miss_deliv = validate_and_compute_delivery_record(_rec("2026-12-15", traded_qty=1000, deliverable_qty=None))
        self.assertEqual(miss_deliv["validation_status"], "INVALID_RECORD")
        self.assertIn("MISSING_DELIVERABLE_QTY", miss_deliv["missing_field_reasons"])
        self.assertIsNone(miss_deliv["delivery_percentage"])

        miss_trd = validate_and_compute_delivery_record(_rec("2026-12-15", traded_qty="", deliverable_qty=100))
        self.assertEqual(miss_trd["validation_status"], "INVALID_RECORD")
        self.assertIn("MISSING_TRADED_QTY", miss_trd["missing_field_reasons"])

    def test_04_negative_quantities_rejected(self) -> None:
        neg_t = validate_and_compute_delivery_record(_rec("2026-12-15", traded_qty=-10, deliverable_qty=5))
        self.assertEqual(neg_t["validation_status"], "INVALID_NEGATIVE_QUANTITY")
        self.assertIn("NEGATIVE_TRADED_QTY", neg_t["quality_flags"])

        neg_d = validate_and_compute_delivery_record(_rec("2026-12-15", traded_qty=100, deliverable_qty=-5))
        self.assertEqual(neg_d["validation_status"], "INVALID_NEGATIVE_QUANTITY")
        self.assertIn("NEGATIVE_DELIVERABLE_QTY", neg_d["quality_flags"])

    def test_05_deliverable_exceeds_traded_rejected(self) -> None:
        out = validate_and_compute_delivery_record(_rec("2026-12-15", traded_qty=500, deliverable_qty=600))
        self.assertEqual(out["validation_status"], "INVALID_DELIVERABLE_EXCEEDS_TRADED")
        self.assertIn("DELIVERABLE_EXCEEDS_TRADED", out["quality_flags"])
        self.assertIsNone(out["delivery_percentage"])

    def test_06_invalid_dates_rejected(self) -> None:
        for bad in ("not-a-date", "2026-02-30", "", None):
            out = validate_and_compute_delivery_record(_rec(bad))  # type: ignore[arg-type]
            self.assertEqual(out["validation_status"], "INVALID_RECORD")
            self.assertIn("INVALID_OR_MISSING_DATE", out["missing_field_reasons"])

    def test_07_exact_duplicate_vs_conflicting_duplicates(self) -> None:
        r1 = _rec("2026-12-15", traded_qty=1000, deliverable_qty=400)
        r2 = _rec("2026-12-15", traded_qty=1000, deliverable_qty=400)
        acc, exc = consolidate_delivery_records([r1, r2])
        self.assertEqual(len(acc), 1)
        self.assertEqual(len(exc), 0)
        only = next(iter(acc.values()))
        self.assertEqual(only["duplicate_record_status"], "EXACT_DUPLICATE_DEDUPLICATED")

        r3 = _rec("2026-12-15", traded_qty=1000, deliverable_qty=600)
        acc_c, exc_c = consolidate_delivery_records([r1, r3])
        self.assertEqual(len(acc_c), 0)
        self.assertEqual(len(exc_c), 2)
        self.assertTrue(all(x["validation_status"] == "CONFLICTING_DUPLICATES" for x in exc_c))

    def test_08_distinct_isins_and_series_not_merged(self) -> None:
        r_a = _rec("2026-12-15", isin="INE001A", symbol="SAMENAME", series="EQ", traded_qty=1000, deliverable_qty=500)
        r_b = _rec("2026-12-15", isin="INE002B", symbol="SAMENAME", series="EQ", traded_qty=1000, deliverable_qty=200)
        r_a_be = _rec("2026-12-15", isin="INE001A", symbol="SAMENAME", series="BE", traded_qty=100, deliverable_qty=100)
        acc, exc = consolidate_delivery_records([r_a, r_b, r_a_be])
        self.assertEqual(len(acc), 3)
        self.assertEqual(len(exc), 0)
        self.assertEqual(acc[("ISIN:INE001A", "2026-12-15", "EQ")]["delivery_percentage"], 50.0)
        self.assertEqual(acc[("ISIN:INE002B", "2026-12-15", "EQ")]["delivery_percentage"], 20.0)
        self.assertEqual(acc[("ISIN:INE001A", "2026-12-15", "BE")]["delivery_percentage"], 100.0)

    def test_09_historical_comparison_sufficient_vs_insufficient_history(self) -> None:
        dates = _make_dates(21)
        recs = [_rec(d, traded_qty=1000, deliverable_qty=400) for d in dates[:-1]]
        recs.append(_rec(dates[-1], traded_qty=1000, deliverable_qty=650))

        rep = evaluate_delivery_history(
            "ISIN:INE001A01036", recs, dates[-1], trailing_window=20, expected_session_dates=dates
        )
        self.assertEqual(rep["raw_measurements"]["current_delivery_pct"], 65.0)
        self.assertEqual(rep["raw_measurements"]["previous_delivery_pct"], 40.0)
        self.assertEqual(rep["derived_comparisons"]["abs_pct_point_change"], 25.0)
        self.assertEqual(rep["derived_comparisons"]["trailing_avg_delivery_pct"], 40.0)
        self.assertEqual(rep["derived_comparisons"]["vs_trailing_avg_pct_points"], 25.0)
        self.assertEqual(rep["interpretation_labels"], ["ABOVE_RECENT_AVERAGE"])

        # Insufficient history (only 5 prior sessions)
        rep_short = evaluate_delivery_history(
            "ISIN:INE001A01036", recs[-6:], dates[-1], trailing_window=20, expected_session_dates=dates[-6:]
        )
        self.assertIsNone(rep_short["derived_comparisons"]["trailing_avg_delivery_pct"])
        self.assertEqual(rep_short["interpretation_labels"], ["INSUFFICIENT_HISTORY"])
        self.assertIn("INSUFFICIENT_HISTORY_FOR_TRAILING_AVG", rep_short["data_quality_flags"])

    def test_10_missing_session_handling_does_not_silently_compute_trailing_avg(self) -> None:
        dates = _make_dates(22)
        recs = [_rec(d, traded_qty=1000, deliverable_qty=400) for d in dates if d != dates[-4]]
        rep = evaluate_delivery_history(
            "ISIN:INE001A01036", recs, dates[-1], trailing_window=20, expected_session_dates=dates
        )
        self.assertIn("MISSING_EXPECTED_SESSIONS", rep["data_quality_flags"])
        self.assertIsNone(rep["derived_comparisons"]["trailing_avg_delivery_pct"])
        self.assertEqual(rep["interpretation_labels"], ["INSUFFICIENT_HISTORY"])

    def test_11_no_fabricated_provenance_and_deterministic_repeatability(self) -> None:
        dates = _make_dates(5)
        recs = [_rec(d, source_file=None) for d in dates]
        r1 = evaluate_delivery_history("ISIN:INE001A01036", recs, dates[-1])
        r2 = evaluate_delivery_history("ISIN:INE001A01036", recs, dates[-1])
        self.assertEqual(json.dumps(r1, sort_keys=True), json.dumps(r2, sort_keys=True))
        self.assertEqual(r1["provenance"]["source_file"], "UNAVAILABLE")
        self.assertIn("UNVERIFIED_SESSION_CONTINUITY", r1["data_quality_flags"])

    def test_12_combined_market_context_neutral_and_missing_delivery_safe(self) -> None:
        dates = _make_dates(21)
        recs = [_rec(d, traded_qty=1000, deliverable_qty=400) for d in dates[:-1]]
        recs.append(_rec(dates[-1], traded_qty=1000, deliverable_qty=650))
        rep = evaluate_delivery_history(
            "ISIN:INE001A01036", recs, dates[-1], trailing_window=20, expected_session_dates=dates
        )
        comb = combine_delivery_with_market_context(
            rep,
            ohlcv_bar={"close": 110.0},
            prev_close=105.0,
            breakout_candidate={"breakout_state": "CONFIRMED_BREAKOUT"},
        )
        self.assertEqual(comb["price_direction"], "RISING")
        self.assertIn("PRICE_RISING_WITH_ABOVE_AVG_DELIVERY", comb["descriptive_observations"])
        self.assertIn("CONFIRMED_BREAKOUT_WITH_ABOVE_AVG_DELIVERY", comb["descriptive_observations"])
        joined = " ".join(comb["descriptive_observations"]).lower()
        self.assertNotIn("institutional", joined)
        self.assertNotIn("accumulation", joined)

        # Missing delivery data with confirmed breakout
        rep_missing = evaluate_delivery_history("ISIN:INE001A01036", [], dates[-1])
        comb_missing = combine_delivery_with_market_context(
            rep_missing,
            ohlcv_bar={"close": 110.0},
            prev_close=105.0,
            breakout_candidate={"breakout_state": "CONFIRMED_BREAKOUT"},
        )
        self.assertEqual(comb_missing["descriptive_observations"], ["BREAKOUT_PRESENT_DELIVERY_UNAVAILABLE"])

    def test_13_sec_bhavdata_full_and_mto_dat_parsers_and_empty_input(self) -> None:
        sec_csv = (
            "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
            "INFY, EQ, 15-Dec-2026, 1500, 1505, 1520, 1495, 1515, 1515, 1510, 10000, 151.0, 500, 6000, 60.00\n"
            "INFY, BE, 15-Dec-2026, 1500, 1505, 1520, 1495, 1515, 1515, 1510, 500, 7.5, 50, -, -\n"
        )
        parsed_sec = parse_sec_bhavdata_full_csv(
            sec_csv, source_file="sec_bhavdata_full_15122026.csv", symbol_to_isin={"INFY": "INE009A01021"}
        )
        self.assertEqual(len(parsed_sec), 2)
        v_eq = validate_and_compute_delivery_record(parsed_sec[0])
        self.assertEqual(v_eq["validation_status"], "VALID")
        self.assertEqual(v_eq["delivery_percentage"], 60.0)
        self.assertEqual(v_eq["session_date"], "2026-12-15")
        v_be = validate_and_compute_delivery_record(parsed_sec[1])
        self.assertEqual(v_be["validation_status"], "INVALID_RECORD")
        self.assertIn("MISSING_DELIVERABLE_QTY", v_be["missing_field_reasons"])

        mto_dat = "10,15122026,MTO\n20,1,TCS,EQ,4000,3000,75.00\n"
        parsed_mto = parse_nse_mto_dat(mto_dat, source_file="MTO_15122026.DAT")
        self.assertEqual(len(parsed_mto), 1)
        v_mto = validate_and_compute_delivery_record(parsed_mto[0])
        self.assertEqual(v_mto["validation_status"], "VALID")
        self.assertEqual(v_mto["delivery_percentage"], 75.0)
        self.assertEqual(v_mto["identity_key"], "SYMBOL:TCS")
        self.assertIn("ISIN_UNAVAILABLE", v_mto["quality_flags"])

        # Empty input
        acc_empty, exc_empty = consolidate_delivery_records([])
        self.assertEqual(acc_empty, {})
        self.assertEqual(exc_empty, [])

    def test_14_frozen_c_baseline_uptrend_unchanged(self) -> None:
        cfg_path = Path(__file__).resolve().parents[2] / "scratch" / "daily_research" / "frozen_c_baseline_uptrend.json"
        self.assertEqual(hashlib.sha256(cfg_path.read_bytes()).hexdigest(), EXPECTED_FROZEN_SHA256)

    def test_15_source_percentage_comparison_match_tolerance_discrepancy_missing_invalid_zero(self) -> None:
        # Exact match
        r_match = _rec("2026-12-15", traded_qty=2000, deliverable_qty=750)
        r_match["source_delivery_pct"] = "37.50"
        v_match = validate_and_compute_delivery_record(r_match)
        self.assertEqual(v_match["source_delivery_pct_status"], "MATCH")
        self.assertNotIn("SOURCE_DELIVERY_PCT_DISCREPANCY", v_match["quality_flags"])

        # Small rounding diff within 0.05 tolerance (333/1000 = 33.3%, source says 33.34%)
        r_tol = _rec("2026-12-15", traded_qty=1000, deliverable_qty=333)
        r_tol["source_delivery_pct"] = "33.34"
        v_tol = validate_and_compute_delivery_record(r_tol)
        self.assertEqual(v_tol["source_delivery_pct_status"], "MATCH")

        # Difference beyond tolerance (50.0% vs 62.00%) -> valid quantities preserved, discrepancy flagged
        r_disc = _rec("2026-12-15", traded_qty=1000, deliverable_qty=500)
        r_disc["source_delivery_pct"] = "62.00"
        v_disc = validate_and_compute_delivery_record(r_disc)
        self.assertEqual(v_disc["validation_status"], "VALID")
        self.assertEqual(v_disc["delivery_percentage"], 50.0)
        self.assertEqual(v_disc["source_delivery_pct_status"], "DISCREPANCY")
        self.assertIn("SOURCE_DELIVERY_PCT_DISCREPANCY", v_disc["quality_flags"])
        self.assertEqual(v_disc["provenance"]["source_delivery_pct"], "62.00")

        # Missing vs invalid vs zero traded qty
        r_miss = _rec("2026-12-15", traded_qty=1000, deliverable_qty=500)
        self.assertEqual(validate_and_compute_delivery_record(r_miss)["source_delivery_pct_status"], "UNAVAILABLE")

        r_inv = _rec("2026-12-15", traded_qty=1000, deliverable_qty=500)
        r_inv["source_delivery_pct"] = "not-a-pct"
        v_inv = validate_and_compute_delivery_record(r_inv)
        self.assertEqual(v_inv["source_delivery_pct_status"], "INVALID")
        self.assertIn("INVALID_SOURCE_DELIVERY_PCT", v_inv["quality_flags"])

        r_zero = _rec("2026-12-15", traded_qty=0, deliverable_qty=0)
        r_zero["source_delivery_pct"] = "0.00"
        self.assertEqual(
            validate_and_compute_delivery_record(r_zero)["source_delivery_pct_status"],
            "UNVERIFIABLE_NO_CALCULATED_PCT",
        )

    def test_16_mto_parser_transparency_and_diagnostics(self) -> None:
        mto_text = (
            "10,BADDATE,MTO\n"
            "\n"
            "99,unexpected,row\n"
            "20,1,INFY,EQ,1000\n"
            "20,2,,EQ,1000,500,50.00\n"
            "20,3,TCS,,1000,500,50.00\n"
            "20,4,WIPRO,EQ,BADNUM,500,50.00\n"
            "20,5,HDFCBANK,EQ,2000,1200,60.00,EXTRA1,EXTRA2\n"
            "20,6,RELIANCE,EQ,4000,3000,75.00\n"
        )
        res1 = parse_nse_mto_dat_with_diagnostics(mto_text, source_file="MTO_TEST.DAT")
        res2 = parse_nse_mto_dat_with_diagnostics(mto_text, source_file="MTO_TEST.DAT")
        self.assertEqual(json.dumps(res1, sort_keys=True), json.dumps(res2, sort_keys=True))
        self.assertEqual(res1["blank_lines"], 1)

        reasons = {d["reason"] for d in res1["diagnostics"]}
        self.assertIn("MALFORMED_HEADER_DATE", reasons)
        self.assertIn("UNKNOWN_RECORD_TYPE", reasons)
        self.assertIn("TRUNCATED_TYPE_20_ROW", reasons)
        self.assertIn("MISSING_SYMBOL", reasons)
        self.assertIn("MISSING_SERIES", reasons)
        self.assertIn("INVALID_NUMERIC_FIELD", reasons)
        self.assertIn("EXTRA_FIELDS_IGNORED", reasons)

        # Valid rows preserved (HDFCBANK with extra fields ignored + RELIANCE)
        valid_syms = [r["symbol"] for r in res1["records"] if r["symbol"] in ("HDFCBANK", "RELIANCE")]
        self.assertEqual(valid_syms, ["HDFCBANK", "RELIANCE"])

    def test_17_permanent_conflict_tracking_three_and_four_records(self) -> None:
        r1 = _rec("2026-12-15", traded_qty=1000, deliverable_qty=400, source_file="f1.csv")
        r2 = _rec("2026-12-15", traded_qty=1000, deliverable_qty=600, source_file="f2.csv")
        r3 = _rec("2026-12-15", traded_qty=1000, deliverable_qty=400, source_file="f3.csv")  # matches r1!
        r4 = _rec("2026-12-15", traded_qty=1000, deliverable_qty=700, source_file="f4.csv")

        acc, exc = consolidate_delivery_records([r1, r2, r3, r4])
        self.assertEqual(len(acc), 0)
        self.assertEqual(len(exc), 4)
        self.assertTrue(all(x["validation_status"] == "CONFLICTING_DUPLICATES" for x in exc))
        self.assertTrue(all(x["delivery_percentage"] is None for x in exc))

    def test_18_security_identity_ambiguity_rejected(self) -> None:
        sec_csv = (
            "SYMBOL,SERIES,DATE1,TTL_TRD_QNTY,DELIV_QTY,DELIV_PER\n"
            "INFY,EQ,15-Dec-2026,1000,500,50.00\n"
            "AMBIG,EQ,15-Dec-2026,1000,500,50.00\n"
            "UNMAPPED,EQ,15-Dec-2026,1000,500,50.00\n"
        )
        parsed = parse_sec_bhavdata_full_csv(
            sec_csv,
            symbol_to_isin={"INFY": "INE009A01021", "AMBIG": ["INE111A", "INE222B"]},
        )
        v_ok = validate_and_compute_delivery_record(parsed[0])
        self.assertEqual(v_ok["identity_key"], "ISIN:INE009A01021")
        self.assertEqual(v_ok["isin_mapping_status"], "OK")

        v_ambig = validate_and_compute_delivery_record(parsed[1])
        self.assertIsNone(v_ambig["isin"])
        self.assertEqual(v_ambig["isin_mapping_status"], "AMBIGUOUS")
        self.assertIn("AMBIGUOUS_SYMBOL_TO_ISIN", v_ambig["quality_flags"])
        self.assertIn("ISIN_UNAVAILABLE", v_ambig["quality_flags"])

        v_unmap = validate_and_compute_delivery_record(parsed[2])
        self.assertIsNone(v_unmap["isin"])
        self.assertIn("ISIN_UNAVAILABLE", v_unmap["quality_flags"])

    def test_19_precision_sensitive_trailing_average_comparison(self) -> None:
        # Prior 2 sessions have 1/300000? Let's use 1/30000 * 100 = 0.003333333...% vs 33.3333333...%
        # 1/3 * 100 = 33.3333333... (rounds to 33.3333 at 4 decimals)
        # Current: 333334 / 1000000 * 100 = 33.3334% (> 33.3333333...%)
        # Even sharper: prior = 100001 / 300000 = 33.3336666...% (rounds to 33.3337)
        # current = 100001 / 300000? No: let prior = 1/3 = 33.3333333... (rounds to 33.3333),
        # and current = 3333334 / 10000000 = 33.33334% (also rounds to 33.3333!).
        # With premature 4-decimal rounding, both look like 33.3333 -> AT_RECENT_AVERAGE (WRONG).
        # With full precision internally, 33.33334 > 33.3333333... -> ABOVE_RECENT_AVERAGE (CORRECT).
        dates = _make_dates(3)
        recs = [
            _rec(dates[0], traded_qty=3, deliverable_qty=1),
            _rec(dates[1], traded_qty=3, deliverable_qty=1),
            _rec(dates[2], traded_qty=10_000_000, deliverable_qty=3_333_334),
        ]
        rep = evaluate_delivery_history(
            "ISIN:INE001A01036", recs, dates[2], trailing_window=2, expected_session_dates=dates
        )
        self.assertEqual(rep["interpretation_labels"], ["ABOVE_RECENT_AVERAGE"])

    def test_20_exact_duplicate_different_source_files_preserves_secondary_provenance(self) -> None:
        r1 = _rec("2026-12-15", traded_qty=1000, deliverable_qty=500, source_file="primary.csv")
        r2 = _rec("2026-12-15", traded_qty=1000, deliverable_qty=500, source_file="secondary.dat")
        acc, exc = consolidate_delivery_records([r1, r2])
        self.assertEqual(len(acc), 1)
        self.assertEqual(len(exc), 0)
        only = next(iter(acc.values()))
        self.assertEqual(only["duplicate_record_status"], "EXACT_DUPLICATE_DEDUPLICATED")
        self.assertEqual(only["provenance"]["source_file"], "primary.csv")
        self.assertEqual(only["provenance"]["secondary_sources"], ["secondary.dat"])


if __name__ == "__main__":
    unittest.main()
