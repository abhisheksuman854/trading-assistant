import csv
import io
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from typing import Any, Dict

from backend.app.core.fo_oi_intelligence import (
    consolidate_fo_records,
    evaluate_futures_oi,
    evaluate_options_oi_distribution,
    validate_and_normalize_fo_record,
)
from backend.app.core.udiff_fo_adapter import (
    SOURCE_FORMAT_UDIFF,
    adapt_udiff_fo_row,
    adapt_udiff_fo_rows,
    parse_udiff_fo_csv_text,
    read_udiff_fo_zip,
)
from scratch.daily_research.acquire_and_validate import validate_fo_zip


def _udiff_row(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "TradDt": "2026-12-15",
        "FinInstrmTp": "IDF",
        "TckrSymb": "NIFTY",
        "XpryDt": "2026-12-29",
        "StrkPric": "",
        "OptnTp": "",
        "OpnPric": "24480.0",
        "HghPric": "24550.0",
        "LwPric": "24420.0",
        "ClsPric": "24510.0",
        "SttlmPric": "24515.0",
        "UndrlygPric": "24450.0",
        "TtlTradgVol": "25000",
        "OpnIntrst": "100000",
        "ChngInOpnIntrst": "5000",
    }
    base.update(overrides)
    return base


class TestUdiffFoAdapter(unittest.TestCase):
    def test_01_valid_idf_stf_ido_sto_and_multiple_underlyings(self) -> None:
        rows = [
            _udiff_row(FinInstrmTp="IDF", TckrSymb="NIFTY"),
            _udiff_row(FinInstrmTp="STF", TckrSymb="RELIANCE", SttlmPric="1310.0", ClsPric="1308.0", UndrlygPric="1305.0"),
            _udiff_row(FinInstrmTp="IDO", TckrSymb="BANKNIFTY", StrkPric="52000", OptnTp="CE"),
            _udiff_row(FinInstrmTp="STO", TckrSymb="TCS", StrkPric="4200.5", OptnTp="PE"),
        ]
        adapted = adapt_udiff_fo_rows(
            rows, source_file="BhavCopy_NSE_FO_20261215.csv.zip", source_exchange="NSE"
        )
        self.assertEqual(len(adapted), 4)
        normalized = [validate_and_normalize_fo_record(r) for r in adapted]
        self.assertTrue(all(n["validation_status"] == "VALID" for n in normalized))
        self.assertEqual([n["instrument_type"] for n in normalized], ["IDF", "STF", "IDO", "STO"])
        self.assertEqual([n["underlying_symbol"] for n in normalized], ["NIFTY", "RELIANCE", "BANKNIFTY", "TCS"])

    def test_02_blank_oi_vs_explicit_zero_oi_produce_different_outcomes(self) -> None:
        blank_adapted = adapt_udiff_fo_row(_udiff_row(OpnIntrst=""), source_exchange="NSE")
        zero_adapted = adapt_udiff_fo_row(_udiff_row(OpnIntrst="0"), source_exchange="NSE")

        self.assertIsNone(blank_adapted["oi"])
        self.assertEqual(zero_adapted["oi"], 0)

        blank_norm = validate_and_normalize_fo_record(blank_adapted)
        zero_norm = validate_and_normalize_fo_record(zero_adapted)

        self.assertEqual(blank_norm["validation_status"], "MISSING_OI")
        self.assertIsNone(blank_norm["oi"])
        self.assertEqual(zero_norm["validation_status"], "VALID")
        self.assertEqual(zero_norm["oi"], 0)
        self.assertNotEqual(blank_norm["validation_status"], zero_norm["validation_status"])

    def test_03_blank_and_negative_change_in_oi_and_negative_or_invalid_oi(self) -> None:
        blank_coi = validate_and_normalize_fo_record(
            adapt_udiff_fo_row(_udiff_row(ChngInOpnIntrst=""), source_exchange="NSE")
        )
        self.assertEqual(blank_coi["validation_status"], "VALID")
        self.assertIsNone(blank_coi["change_in_oi"])
        self.assertIn("MISSING_CHANGE_IN_OI", blank_coi["quality_flags"])

        neg_coi = validate_and_normalize_fo_record(
            adapt_udiff_fo_row(_udiff_row(ChngInOpnIntrst="-1250"), source_exchange="NSE")
        )
        self.assertEqual(neg_coi["validation_status"], "VALID")
        self.assertEqual(neg_coi["change_in_oi"], -1250)

        neg_oi_adapted = adapt_udiff_fo_row(_udiff_row(OpnIntrst="-10"), source_exchange="NSE")
        self.assertEqual(neg_oi_adapted["oi"], -10)
        neg_oi_norm = validate_and_normalize_fo_record(neg_oi_adapted)
        self.assertEqual(neg_oi_norm["validation_status"], "NEGATIVE_OI")
        self.assertIsNone(neg_oi_norm["oi"])

        bad_oi_adapted = adapt_udiff_fo_row(_udiff_row(OpnIntrst="BAD_NUM"), source_exchange="NSE")
        self.assertEqual(bad_oi_adapted["oi"], "BAD_NUM")
        bad_oi_norm = validate_and_normalize_fo_record(bad_oi_adapted)
        self.assertEqual(bad_oi_norm["validation_status"], "INVALID_OI")
        self.assertIsNone(bad_oi_norm["oi"])

        frac_oi_norm = validate_and_normalize_fo_record(
            adapt_udiff_fo_row(_udiff_row(OpnIntrst="12.5"), source_exchange="NSE")
        )
        self.assertEqual(frac_oi_norm["validation_status"], "INVALID_OI")

    def test_04_missing_vs_zero_volume_and_missing_vs_zero_price(self) -> None:
        miss_vol = validate_and_normalize_fo_record(
            adapt_udiff_fo_row(_udiff_row(TtlTradgVol=""), source_exchange="NSE")
        )
        zero_vol = validate_and_normalize_fo_record(
            adapt_udiff_fo_row(_udiff_row(TtlTradgVol="0"), source_exchange="NSE")
        )
        self.assertIsNone(miss_vol["volume"])
        self.assertIn("MISSING_VOLUME", miss_vol["quality_flags"])
        self.assertEqual(zero_vol["volume"], 0)
        self.assertNotIn("MISSING_VOLUME", zero_vol["quality_flags"])

        # Zero SttlmPric falls back to positive ClsPric; both zero/missing -> futures_price None
        zero_settle = adapt_udiff_fo_row(_udiff_row(SttlmPric="0", ClsPric="24510.0"))
        self.assertEqual(zero_settle["settle_price"], 0.0)
        self.assertEqual(zero_settle["futures_price"], 24510.0)
        self.assertEqual(zero_settle["futures_price_source"], "ClsPric")

        both_zero = adapt_udiff_fo_row(_udiff_row(SttlmPric="0", ClsPric="0"))
        self.assertIsNone(both_zero["futures_price"])
        self.assertEqual(both_zero["futures_price_source"], "UNAVAILABLE")

        miss_px = adapt_udiff_fo_row(_udiff_row(SttlmPric="", ClsPric="", UndrlygPric=""))
        self.assertIsNone(miss_px["settle_price"])
        self.assertIsNone(miss_px["close_price"])
        self.assertIsNone(miss_px["futures_price"])
        self.assertIsNone(miss_px["underlying_price"])

    def test_05_date_normalization_and_identity_preservation(self) -> None:
        for raw_dt in ("2026-12-15", "15-Dec-2026", "15-12-2026", "20261215"):
            rec = adapt_udiff_fo_row(_udiff_row(TradDt=raw_dt, XpryDt="29-Dec-2026"))
            self.assertEqual(rec["session_date"], "2026-12-15")
            self.assertEqual(rec["expiry_date"], "2026-12-29")

        opt_ce = validate_and_normalize_fo_record(
            adapt_udiff_fo_row(
                _udiff_row(FinInstrmTp="STO", TckrSymb="INFY", StrkPric="1,900.00", OptnTp="ce"),
                source_exchange="NSE",
            )
        )
        self.assertEqual(opt_ce["validation_status"], "VALID")
        self.assertEqual(opt_ce["strike_price"], 1900.0)
        self.assertEqual(opt_ce["option_type"], "CE")
        self.assertEqual(opt_ce["expiry_date"], "2026-12-29")

    def test_06_unavailable_metadata_and_source_provenance(self) -> None:
        rec = adapt_udiff_fo_row(_udiff_row(), source_file="fo_20261215.zip")
        self.assertIsNone(rec["exchange"])
        self.assertEqual(rec["exchange_status"], "UNAVAILABLE")
        self.assertIsNone(rec["oi_unit"])
        self.assertEqual(rec["oi_unit_status"], "UNAVAILABLE")
        self.assertIsNone(rec["lot_size"])
        self.assertEqual(rec["lot_size_status"], "UNAVAILABLE")
        self.assertIsNone(rec["instrument_token"])
        self.assertEqual(rec["instrument_token_status"], "UNAVAILABLE")
        self.assertEqual(rec["source_file"], "fo_20261215.zip")
        self.assertEqual(rec["source_format"], SOURCE_FORMAT_UDIFF)
        self.assertEqual(rec["price_provenance"]["futures_price_source"], "SttlmPric")

    def test_07_zip_reading_without_filtering_and_legacy_validate_fo_zip_compat(self) -> None:
        csv_buf = io.StringIO()
        fieldnames = list(_udiff_row().keys())
        writer = csv.DictWriter(csv_buf, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerow(_udiff_row(FinInstrmTp="IDF", TckrSymb="NIFTY", OpnIntrst="1000"))
        writer.writerow(_udiff_row(FinInstrmTp="STF", TckrSymb="RELIANCE", OpnIntrst="2000"))
        writer.writerow(_udiff_row(FinInstrmTp="STO", TckrSymb="TCS", StrkPric="4200", OptnTp="PE", OpnIntrst=""))

        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = Path(tmpdir) / "BhavCopy_NSE_FO_0_0_0_20261215_F_0000.csv.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("bhav.csv", csv_buf.getvalue())

            adapted = read_udiff_fo_zip(zip_path)
            self.assertEqual(len(adapted), 3)
            self.assertEqual([r["underlying_symbol"] for r in adapted], ["NIFTY", "RELIANCE", "TCS"])
            self.assertIsNone(adapted[2]["oi"])

            # Legacy validate_fo_zip() contract remains unchanged
            stats, legacy_rows = validate_fo_zip(zip_path, date(2026, 12, 15))
            self.assertEqual(stats["total_rows"], 3)
            self.assertEqual(stats["missing_oi_rows"], 1)
            self.assertEqual(len(legacy_rows), 1)
            self.assertEqual(legacy_rows[0]["symbol"], "NIFTY")

    def test_08_duplicates_conflicts_and_downstream_intelligence_eval(self) -> None:
        csv_text = "\n".join([
            "TradDt,FinInstrmTp,TckrSymb,XpryDt,StrkPric,OptnTp,OpnPric,HghPric,LwPric,ClsPric,SttlmPric,UndrlygPric,TtlTradgVol,OpnIntrst,ChngInOpnIntrst",
            "2026-12-14,IDF,NIFTY,2026-12-29,,,24400,24450,24380,24420,24425,24380,10000,100000,1000",
            "2026-12-15,IDF,NIFTY,2026-12-29,,,24450,24520,24430,24500,24505,24450,12000,110000,10000",
            # Conflicting duplicate for RELIANCE STF -> adapter preserves both, consolidate_fo_records excludes both
            "2026-12-15,STF,RELIANCE,2026-12-29,,,1300,1310,1295,1305,1306,1300,5000,50000,500",
            "2026-12-15,STF,RELIANCE,2026-12-29,,,1300,1310,1295,1305,1306,1300,5000,55000,500",
            # Options IDO for PCR
            "2026-12-15,IDO,NIFTY,2026-12-29,24500,CE,120,140,110,130,130,24450,8000,40000,2000",
            "2026-12-15,IDO,NIFTY,2026-12-29,24500,PE,110,130,100,120,120,24450,9000,60000,3000",
        ])
        adapted = parse_udiff_fo_csv_text(
            csv_text, source_file="synthetic_udiff.csv", source_exchange="NSE", source_oi_unit="SHARES"
        )
        self.assertEqual(len(adapted), 6)

        acc, exc = consolidate_fo_records(adapted)
        self.assertEqual(len(exc), 2)
        self.assertTrue(all(r["validation_status"] == "CONFLICTING_DUPLICATES" for r in exc))

        fut_eval = evaluate_futures_oi(adapted, "2026-12-15", underlying_symbol="NIFTY")
        self.assertEqual(fut_eval["status"], "OK")
        self.assertEqual(fut_eval["contracts"][0]["oi_change"], 10000)
        self.assertEqual(fut_eval["contracts"][0]["price_oi_quadrant"], "PRICE_UP_OI_UP")
        self.assertEqual(fut_eval["contracts"][0]["basis"], 55.0)

        opt_eval = evaluate_options_oi_distribution(adapted, "2026-12-15", underlying_symbol="NIFTY")
        self.assertEqual(opt_eval["status"], "OK")
        self.assertEqual(opt_eval["expiries"]["NSE:NIFTY:2026-12-29"]["pcr"], 1.5)

    def test_09_missing_exchange_adapter_record_rejected_and_cannot_contaminate_nse(self) -> None:
        unknown_fut = adapt_udiff_fo_row(_udiff_row(OpnIntrst="999999"), source_file="unknown.zip")
        self.assertIsNone(unknown_fut["exchange"])
        self.assertEqual(unknown_fut["exchange_status"], "UNAVAILABLE")

        norm_unknown = validate_and_normalize_fo_record(unknown_fut)
        self.assertEqual(norm_unknown["validation_status"], "MISSING_EXCHANGE")
        self.assertIsNone(norm_unknown["exchange"])
        self.assertIsNone(norm_unknown["canonical_contract_id"])

        nse_fut = adapt_udiff_fo_row(_udiff_row(OpnIntrst="100000"), source_file="nse.zip", source_exchange="NSE")
        acc, exc = consolidate_fo_records([unknown_fut, nse_fut])
        self.assertEqual(len(acc), 1)
        self.assertEqual(len(exc), 1)
        self.assertEqual(exc[0]["validation_status"], "MISSING_EXCHANGE")

        fut_out = evaluate_futures_oi([unknown_fut, nse_fut], "2026-12-15", exchange="NSE")
        self.assertEqual(len(fut_out["contracts"]), 1)
        self.assertEqual(fut_out["contracts"][0]["current_oi"], 100000)
        self.assertEqual(fut_out["excluded_count"], 1)

        unknown_ce = adapt_udiff_fo_row(
            _udiff_row(FinInstrmTp="IDO", StrkPric="24500", OptnTp="CE", OpnIntrst="888888"),
            source_oi_unit="SHARES",
        )
        nse_ce = adapt_udiff_fo_row(
            _udiff_row(FinInstrmTp="IDO", StrkPric="24500", OptnTp="CE", OpnIntrst="10000"),
            source_exchange="NSE",
            source_oi_unit="SHARES",
        )
        nse_pe = adapt_udiff_fo_row(
            _udiff_row(FinInstrmTp="IDO", StrkPric="24500", OptnTp="PE", OpnIntrst="20000"),
            source_exchange="NSE",
            source_oi_unit="SHARES",
        )
        opt_out = evaluate_options_oi_distribution([unknown_ce, nse_ce, nse_pe], "2026-12-15", exchange="NSE")
        self.assertEqual(opt_out["expiries"]["NSE:NIFTY:2026-12-29"]["total_call_oi"], 10000)
        self.assertEqual(opt_out["expiries"]["NSE:NIFTY:2026-12-29"]["pcr"], 2.0)
        self.assertEqual(opt_out["excluded_count"], 1)


if __name__ == "__main__":
    unittest.main()
