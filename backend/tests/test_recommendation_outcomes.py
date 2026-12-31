"""Tests for Phase 1.3 Deterministic Recommendation Outcome Evaluation."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend.app.core.recommendation_journal import (
    CURRENT_SCHEMA_VERSION,
    RecommendationJournal,
    RecommendationSnapshotInput,
)
from backend.app.core.recommendation_outcomes import (
    compute_actionable_start_date,
    evaluate_journal_eod_outcomes,
)
from backend.app.data.session_clock import IndianMarketSessionClock
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api


def _seed_eod_archive(
    root: Path,
    *,
    dates: list[str],
    eq_bars: dict[str, list[dict]],
    idx_bars: list[dict],
) -> None:
    norm = root / "prospective" / "archive" / "normalized_candidate_34"
    norm.mkdir(parents=True, exist_ok=True)
    with (norm / "indices_daily.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "index_name", "open", "high", "low", "close", "volume", "turnover_cr", "source_file"])
        w.writeheader()
        for r in idx_bars:
            w.writerow(r)
    with (norm / "cm_eq_isin_prospective.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "isin", "symbol", "series", "open", "high", "low", "close", "prev_close", "volume", "turnover", "source_file"])
        w.writeheader()
        for sym, bars in eq_bars.items():
            for b in bars:
                w.writerow({
                    "date": b["date"],
                    "isin": b.get("isin", f"INE_{sym}"),
                    "symbol": sym,
                    "series": "EQ",
                    "open": b["open"],
                    "high": b["high"],
                    "low": b["low"],
                    "close": b["close"],
                    "prev_close": b.get("prev_close", b["open"]),
                    "volume": b.get("volume", "10000"),
                    "turnover": b.get("turnover", "1000000"),
                    "source_file": "test.csv",
                })
    with (norm / "delivery_prospective.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["session_date", "symbol", "series", "delivery_pct"])
        w.writeheader()


def _make_snap(
    *,
    symbol: str,
    decision: str,
    data_as_of: str = "2026-12-21",
    generated_at: str = "2026-12-21T18:30:00+05:30",
    instrument_type: str = "EQUITY",
    horizon: str = "SWING",
    reference_price: float | None = 100.0,
    entry_condition: str | None = None,
    orig_extra: dict | None = None,
) -> RecommendationSnapshotInput:
    orig = {"symbol": symbol, "decision": decision, "exchange": "NSE", **(orig_extra or {})}
    return RecommendationSnapshotInput(
        symbol=symbol,
        instrument_type=instrument_type,
        horizon=horizon,
        decision=decision,
        data_as_of=data_as_of,
        strategy_version=None,
        market_regime="DOWNTREND",
        data_source="PUBLIC_NSE_EOD",
        data_freshness="HISTORICAL_EOD" if horizon == "SWING" else "UNAVAILABLE",
        reference_price=reference_price,
        entry_condition=entry_condition,
        invalidation_condition=None,
        structural_levels={"pivot": 100.0},
        indicators={"rsi14": 50.0},
        ranking={"score": 50.0},
        progression={"stage": "DEVELOPING"} if instrument_type == "EQUITY" else None,
        decision_rationale="Test rationale",
        missing_evidence=None,
        original_payload=orig,
        generated_at=generated_at,
    )


class TestRecommendationOutcomes(unittest.TestCase):
    def test_01_store_immutability_fk_idempotency_and_revisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "journal.sqlite3"
            journal = RecommendationJournal(db_path)
            self.assertEqual(journal.get_schema_version(), CURRENT_SCHEMA_VERSION)

            cap = journal.capture_batch(
                source_type="COMBINED",
                snapshots=[_make_snap(symbol="TCS", decision="WATCH")],
            )
            rec_id = cap.recommendation_ids[0]

            # Foreign key violation rejected
            res_fk = journal.record_outcomes_batch([{
                "recommendation_id": "rec_nonexistent",
                "horizon": "1D",
                "evaluator_version": "eod_outcome_v1",
                "market_data_watermark": "2026-12-22",
                "market_data_fingerprint": "fp1",
                "eligibility_status": "ELIGIBLE",
                "outcome_classification": "WATCH_MARKET_POSITIVE",
            }])
            self.assertEqual(res_fk["failed_count"], 1)

            item = {
                "recommendation_id": rec_id,
                "horizon": "1D",
                "evaluator_version": "eod_outcome_v1",
                "market_data_watermark": "2026-12-22",
                "market_data_fingerprint": "fp1",
                "eligibility_status": "ELIGIBLE",
                "forward_sessions_available": 1,
                "forward_return_pct": 2.5,
                "mfe_pct": 3.0,
                "mae_pct": -0.5,
                "outcome_classification": "WATCH_MARKET_POSITIVE",
            }
            r1 = journal.record_outcomes_batch([item])
            self.assertEqual(r1["persisted_count"], 1)
            r2 = journal.record_outcomes_batch([item])
            self.assertEqual(r2["deduplicated_count"], 1)
            self.assertEqual(r2["persisted_count"], 0)

            # New watermark creates revision 2 without overwriting revision 1
            r3 = journal.record_outcomes_batch([{**item, "market_data_watermark": "2026-12-23", "market_data_fingerprint": "fp2"}])
            self.assertEqual(r3["persisted_count"], 1)
            q = journal.query_outcomes(recommendation_id=rec_id, horizon="1D")
            self.assertEqual(q["total"], 2)
            self.assertEqual(sorted(o["evaluation_revision"] for o in q["outcomes"]), [1, 2])

            # UPDATE and DELETE blocked by triggers
            conn = sqlite3.connect(str(db_path))
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE recommendation_outcomes SET forward_return_pct = 99.0;")
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("DELETE FROM recommendation_outcomes;")
            conn.close()

    def test_02_look_ahead_bias_prevention_and_calendar_dates(self) -> None:
        from datetime import date as _date
        clk = IndianMarketSessionClock()
        # Known case: data_as_of=2026-12-30, generated_at=2026-12-31 15:43:20 IST -> 31 Dec excluded -> candidate 2027-01-01 (VERIFIED_TRADING_DAY)
        start_dt, err, det = compute_actionable_start_date(
            data_as_of="2026-12-30",
            generated_at="2026-12-31T10:13:20+00:00",
            clock=clk,
            return_details=True,
        )
        self.assertIsNone(err)
        self.assertEqual(start_dt, "2027-01-01")
        self.assertEqual(det["calendar_status"], "VERIFIED_TRADING_DAY")

        # Unverified 2028 date -> CALENDAR_UNCERTAINTY
        start_28, err_28, det_28 = compute_actionable_start_date(
            data_as_of="2027-12-31",
            generated_at="2027-12-31T18:30:00+05:30",
            clock=clk,
            return_details=True,
        )
        self.assertIsNone(start_28)
        self.assertEqual(err_28, "CALENDAR_UNCERTAINTY")
        self.assertEqual(det_28["candidate_actionable_date"], "2028-01-03")

        # All 9 full-day 2027 weekday holidays -> VERIFIED_NON_TRADING_DAY; Oct 29 Muhurat -> SPECIAL_SESSION_REQUIRES_REVIEW
        for y, m, d in [
            (2027, 1, 26), (2027, 3, 10), (2027, 3, 22), (2027, 3, 26),
            (2027, 4, 14), (2027, 4, 15), (2027, 4, 19), (2027, 5, 17), (2027, 6, 16),
        ]:
            self.assertEqual(clk.assess_trading_day(_date(y, m, d))["calendar_status"], "VERIFIED_NON_TRADING_DAY")
        self.assertEqual(clk.assess_trading_day(_date(2027, 10, 29))["calendar_status"], "SPECIAL_SESSION_REQUIRES_REVIEW")
        self.assertFalse(clk.is_trading_day(_date(2027, 10, 29)))
        self.assertEqual(clk.assess_trading_day(_date(2027, 1, 4))["calendar_status"], "VERIFIED_TRADING_DAY")
        self.assertEqual(clk.assess_trading_day(_date(2027, 12, 31))["calendar_status"], "VERIFIED_TRADING_DAY")
        self.assertEqual(clk.assess_trading_day(_date(2027, 3, 6))["calendar_status"], "VERIFIED_NON_TRADING_DAY")
        self.assertEqual(clk.assess_trading_day(_date(2028, 1, 1))["calendar_status"], "VERIFIED_NON_TRADING_DAY")
        self.assertEqual(clk.assess_trading_day(_date(2028, 1, 3))["calendar_status"], "CALENDAR_UNCERTAINTY")

        # Weekend + Christmas holiday (2026-12-25) skipped: 2026-12-24 18:30 IST -> 2026-12-28 (VERIFIED_TRADING_DAY)
        start_xmas, err2, det2 = compute_actionable_start_date(
            data_as_of="2026-12-24",
            generated_at="2026-12-24T18:30:00+05:30",
            clock=clk,
            return_details=True,
        )
        self.assertIsNone(err2)
        self.assertEqual(start_xmas, "2026-12-28")
        self.assertEqual(det2["calendar_status"], "VERIFIED_TRADING_DAY")

        # Special session (2026-11-08 Muhurat) -> SPECIAL_SESSION_REQUIRES_REVIEW
        start_sp, err_sp, det_sp = compute_actionable_start_date(
            data_as_of="2026-11-06",
            generated_at="2026-11-06T18:00:00+05:30",
            clock=clk,
            return_details=True,
        )
        self.assertIsNone(start_sp)
        self.assertEqual(err_sp, "SPECIAL_SESSION_REQUIRES_REVIEW")
        self.assertEqual(det_sp["candidate_actionable_date"], "2026-11-08")

        # Naive timestamp and explicit offset handling + before/after market open boundary
        d_pre, _ = compute_actionable_start_date(data_as_of="2026-12-21", generated_at="2026-12-22T09:14:59", clock=clk)
        d_exact, _ = compute_actionable_start_date(data_as_of="2026-12-21", generated_at="2026-12-22T09:15:00+05:30", clock=clk)
        d_post, _ = compute_actionable_start_date(data_as_of="2026-12-21", generated_at="2026-12-22T09:15:01+05:30", clock=clk)
        self.assertEqual(d_pre, "2026-12-22")
        self.assertEqual(d_exact, "2026-12-23")
        self.assertEqual(d_post, "2026-12-23")

    def test_03_horizons_1d_3d_5d_10d_mfe_mae_discontinuity_and_invalid_bars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 10 trading days starting 2026-12-22 (skipping 2026-12-25 Christmas, 26-27 weekend, 2027-01-02-03 weekend)
            fwd_dates = [
                "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29",
                "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04", "2027-01-05",
            ]
            tcs_bars = [{"date": "2026-12-21", "open": "100", "high": "102", "low": "99", "close": "100"}]
            for i, dt in enumerate(fwd_dates):
                # Session 0 open = 100.0; Session i close = 101 + i; high = 105 + i; low = 95
                tcs_bars.append({
                    "date": dt,
                    "open": str(100.0 + i),
                    "high": str(105.0 + i),
                    "low": "95.0",
                    "close": str(101.0 + i),
                })
            # INFOSYS has a 40% jump discontinuity on 2026-12-22 and only 2 valid sessions (3rd has invalid OHLCV)
            infy_bars = [
                {"date": "2026-12-21", "open": "100", "high": "101", "low": "99", "close": "100"},
                {"date": "2026-12-22", "open": "140", "high": "145", "low": "138", "close": "142"},
                {"date": "2026-12-23", "open": "142", "high": "144", "low": "140", "close": "143"},
                {"date": "2026-12-24", "open": "0", "high": "144", "low": "140", "close": "143"},  # invalid open=0
            ]
            idx_bars = [{"date": "2026-12-21", "index_name": "Nifty 50", "open": "25000", "high": "25100", "low": "24900", "close": "25000"}]
            for dt in fwd_dates:
                idx_bars.append({"date": dt, "index_name": "Nifty 50", "open": "25000", "high": "25200", "low": "24800", "close": "24900"})

            _seed_eod_archive(root, dates=["2026-12-21", *fwd_dates], eq_bars={"TCS": tcs_bars, "INFY": infy_bars}, idx_bars=idx_bars)

            journal = RecommendationJournal(root / "state" / "journal.sqlite3")
            journal.capture_batch(
                source_type="COMBINED",
                snapshots=[
                    _make_snap(symbol="TCS", decision="WATCH"),
                    _make_snap(symbol="INFY", decision="NO_TRADE"),
                ],
            )
            res = evaluate_journal_eod_outcomes(journal=journal, data_root=root)
            self.assertTrue(res["ok"])
            self.assertEqual(res["persisted_count"], 8)

            # Verify TCS 1D, 3D, 5D, 10D exact math from actionable_open=100.0
            tcs_1d = journal.query_outcomes(horizon="1D", decision="WATCH")["outcomes"][0]
            self.assertEqual(tcs_1d["eligibility_status"], "ELIGIBLE")
            self.assertEqual(tcs_1d["outcome_classification"], "WATCH_MARKET_POSITIVE")
            self.assertAlmostEqual(tcs_1d["forward_return_pct"], 1.0, places=4)
            self.assertAlmostEqual(tcs_1d["mfe_pct"], 5.0, places=4)
            self.assertAlmostEqual(tcs_1d["mae_pct"], -5.0, places=4)

            tcs_10d = journal.query_outcomes(horizon="10D", decision="WATCH")["outcomes"][0]
            self.assertEqual(tcs_10d["eligibility_status"], "ELIGIBLE")
            self.assertAlmostEqual(tcs_10d["forward_return_pct"], 10.0, places=4)
            self.assertAlmostEqual(tcs_10d["mfe_pct"], 14.0, places=4)

            # Verify INFY 1D flags discontinuity, 3D is PENDING_FUTURE_SESSIONS due to invalid 3rd bar excluded
            infy_1d = journal.query_outcomes(horizon="1D", decision="NO_TRADE")["outcomes"][0]
            self.assertEqual(infy_1d["eligibility_status"], "ELIGIBLE")
            self.assertEqual(infy_1d["outcome_classification"], "NO_TRADE_MISSED_POSITIVE_MOVE")
            self.assertTrue(infy_1d["evaluation_metadata"]["corporate_action_or_discontinuity_suspected"])

            infy_3d = journal.query_outcomes(horizon="3D", decision="NO_TRADE")["outcomes"][0]
            self.assertEqual(infy_3d["eligibility_status"], "PENDING_FUTURE_SESSIONS")
            self.assertIsNone(infy_3d["forward_return_pct"])

    def test_04_category_semantics_nifty_swing_ambiguity_intraday_and_api_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            eq_bars = {
                "RELIANCE": [
                    {"date": "2026-12-21", "open": "100", "high": "102", "low": "99", "close": "100"},
                    {"date": "2026-12-22", "open": "100", "high": "101", "low": "98", "close": "99"},
                ]
            }
            idx_bars = [
                {"date": "2026-12-21", "index_name": "Nifty 50", "open": "25000", "high": "25100", "low": "24900", "close": "25000"},
                # Both stop (25200) and target (24800) touched in same daily bar -> INTRABAR_SEQUENCE_UNKNOWN
                {"date": "2026-12-22", "index_name": "Nifty 50", "open": "25000", "high": "25250", "low": "24750", "close": "24900"},
            ]
            _seed_eod_archive(root, dates=["2026-12-21", "2026-12-22"], eq_bars=eq_bars, idx_bars=idx_bars)

            rt = TradeLensAppRuntime(
                state_dir=root / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(root / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
                },
            )
            rt.recommendation_journal.capture_batch(
                source_type="COMBINED",
                snapshots=[
                    _make_snap(symbol="RELIANCE", decision="NO_TRADE"),
                    _make_snap(symbol="BADHIST", decision="INSUFFICIENT_HISTORY", reference_price=None),
                    _make_snap(symbol="UNAVAIL", decision="UNAVAILABLE", reference_price=None),
                    _make_snap(symbol="BUYMISS", decision="BUY", reference_price=100.0, entry_condition=None),
                    _make_snap(
                        symbol="NIFTY 50",
                        decision="SELL",
                        instrument_type="INDEX",
                        horizon="SWING",
                        reference_price=None,
                        entry_condition="Break below 25000",
                        orig_extra={"stop_loss_reference": 25200.0, "target_reference": 24800.0},
                    ),
                    _make_snap(
                        symbol="NIFTY 50",
                        decision="NO_TRADE",
                        instrument_type="INDEX",
                        horizon="INTRADAY",
                        data_as_of="2026-12-22T10:10:00+05:30",
                        reference_price=None,
                    ),
                ],
            )
            h = make_api_handler(rt)

            # GET coverage before evaluation: 0 attempts (GET never triggers evaluation)
            st_cov0, cov0 = _dispatch_api(h, "GET", "/api/recommendations/outcomes/coverage")
            self.assertEqual(st_cov0, 200)
            self.assertEqual(cov0["total_evaluation_attempts"], 0)
            self.assertFalse(rt.order_execution_enabled)

            # Explicit POST evaluate
            body_bytes = json.dumps({"horizons": ["1D"]}).encode("utf-8")
            raw_req = (
                f"POST /api/recommendations/outcomes/evaluate HTTP/1.1\r\n"
                f"Host: 127.0.0.1:8000\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body_bytes)}\r\n\r\n"
            ).encode("utf-8") + body_bytes
            rfile = io.BytesIO(raw_req)
            wfile = io.BytesIO()
            sock = type(
                "Sock",
                (),
                {
                    "makefile": lambda _self, mode, *a, **k: rfile if "r" in mode else wfile,
                    "sendall": lambda _self, b: wfile.write(b),
                },
            )()
            h(sock, ("127.0.0.1", 50000), type("Srv", (), {"server_name": "127.0.0.1", "server_port": 8000})())
            raw_resp = wfile.getvalue().decode("utf-8", errors="replace")
            self.assertIn("200 OK", raw_resp.splitlines()[0])
            ev_body = json.loads(raw_resp.split("\r\n\r\n", 1)[1])
            self.assertEqual(ev_body["persisted_count"], 6)

            st_out, out_body = _dispatch_api(h, "GET", "/api/recommendations/outcomes?horizon=1D")
            self.assertEqual(st_out, 200)
            by_sym_hz = {(o["symbol"], o["snapshot_horizon"]): o for o in out_body["outcomes"]}

            self.assertEqual(by_sym_hz[("RELIANCE", "SWING")]["outcome_classification"], "NO_TRADE_AVOIDED_ADVERSE_MOVE")
            self.assertEqual(by_sym_hz[("BADHIST", "SWING")]["eligibility_status"], "NOT_EVALUABLE")
            self.assertEqual(by_sym_hz[("UNAVAIL", "SWING")]["eligibility_status"], "NOT_EVALUABLE")
            self.assertEqual(by_sym_hz[("BUYMISS", "SWING")]["eligibility_status"], "NOT_EVALUABLE")
            self.assertEqual(by_sym_hz[("NIFTY 50", "INTRADAY")]["eligibility_status"], "NOT_EVALUABLE")
            self.assertEqual(by_sym_hz[("NIFTY 50", "SWING")]["outcome_classification"], "INTRABAR_SEQUENCE_UNKNOWN")
            self.assertEqual(
                by_sym_hz[("NIFTY 50", "SWING")]["evaluation_metadata"]["sequence_assumption"],
                "STOP_FIRST_ASSUMPTION",
            )

    def test_05_snapshot_level_coverage_reconciliation_partial_and_calendar_uncertainty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 177-snapshot synthetic batch matching production proportions (0 outcomes initially)
            snaps = []
            for i in range(74):
                snaps.append(_make_snap(symbol=f"W{i}", decision="WATCH", data_as_of="2026-12-28", generated_at="2026-12-28T18:30:00+05:30"))
            for i in range(96):
                snaps.append(_make_snap(symbol=f"N{i}", decision="NO_TRADE", data_as_of="2026-12-28", generated_at="2026-12-28T18:30:00+05:30"))
            for i in range(3):
                snaps.append(_make_snap(symbol=f"IH{i}", decision="INSUFFICIENT_HISTORY", data_as_of="2026-12-28", generated_at="2026-12-28T18:30:00+05:30", reference_price=None))
            for i in range(2):
                snaps.append(_make_snap(symbol=f"UN{i}", decision="UNAVAILABLE", data_as_of="2026-12-28", generated_at="2026-12-28T18:30:00+05:30", reference_price=None))
            snaps.append(_make_snap(symbol="NIFTY 50", decision="SELL", instrument_type="INDEX", horizon="SWING", data_as_of="2026-12-28", generated_at="2026-12-28T18:30:00+05:30", reference_price=None))
            snaps.append(_make_snap(symbol="NIFTY 50", decision="NO_TRADE", instrument_type="INDEX", horizon="INTRADAY", data_as_of="2026-12-29T10:10:00+05:30", generated_at="2026-12-29T10:15:00+05:30", reference_price=None))

            j = RecommendationJournal(root / "j.sqlite3")
            j.capture_batch(source_type="COMBINED", snapshots=snaps)
            cov0 = j.get_outcome_coverage()
            self.assertEqual(cov0["total_snapshots"], 177)
            self.assertEqual(cov0["total_evaluation_attempts"], 0)
            self.assertEqual(cov0["pending_future_sessions_count"], 171)
            self.assertEqual(cov0["not_evaluable_count"], 6)
            self.assertEqual(sum(cov0["snapshot_state_counts"].values()), 177)
            for hz, hc in cov0["horizon_coverage"].items():
                self.assertEqual(hc["total_applicable_snapshots"], 177)
                self.assertEqual(hc["pending_future_sessions"], 171)
                self.assertEqual(hc["not_evaluable"], 6)

            # Partial evaluation: record 1D ELIGIBLE for W0 -> W0 becomes PARTIALLY_EVALUATED
            w0_id = j.query_snapshots(symbol="W0")["snapshots"][0]["recommendation_id"]
            j.record_outcomes_batch([{
                "recommendation_id": w0_id,
                "horizon": "1D",
                "evaluator_version": "eod_outcome_v1",
                "market_data_watermark": "2026-12-29",
                "market_data_fingerprint": "fp1",
                "eligibility_status": "ELIGIBLE",
                "forward_sessions_available": 1,
                "forward_return_pct": 1.5,
                "outcome_classification": "WATCH_MARKET_POSITIVE",
            }])
            cov1 = j.get_outcome_coverage()
            self.assertEqual(cov1["partially_evaluated_count"], 1)
            self.assertEqual(cov1["pending_future_sessions_count"], 170)
            self.assertEqual(cov1["not_evaluable_count"], 6)
            self.assertEqual(sum(cov1["snapshot_state_counts"].values()), 177)

            # Complete remaining 3 horizons for W0 -> W0 becomes EVALUATED
            for hz in ("3D", "5D", "10D"):
                j.record_outcomes_batch([{
                    "recommendation_id": w0_id,
                    "horizon": hz,
                    "evaluator_version": "eod_outcome_v1",
                    "market_data_watermark": "2027-01-15",
                    "market_data_fingerprint": "fp2",
                    "eligibility_status": "ELIGIBLE",
                    "forward_sessions_available": 10,
                    "forward_return_pct": 3.0,
                    "outcome_classification": "WATCH_MARKET_POSITIVE",
                }])
            cov2 = j.get_outcome_coverage()
            self.assertEqual(cov2["evaluated_count"], 1)
            self.assertEqual(cov2["partially_evaluated_count"], 0)

            # Calendar uncertainty batch (2027-12-31 + 2027-12-31 18:30 IST -> candidate 2028-01-03 unverified)
            j2 = RecommendationJournal(root / "j2.sqlite3")
            j2.capture_batch(source_type="COMBINED", snapshots=[
                _make_snap(symbol="TCS", decision="WATCH", data_as_of="2027-12-31", generated_at="2027-12-31T18:30:00+05:30"),
                _make_snap(symbol="BAD", decision="UNAVAILABLE", data_as_of="2027-12-31", generated_at="2027-12-31T18:30:00+05:30", reference_price=None),
            ])
            cov_u = j2.get_outcome_coverage()
            self.assertEqual(cov_u["calendar_uncertainty_count"], 1)
            self.assertEqual(cov_u["not_evaluable_count"], 1)
            self.assertEqual(cov_u["pending_future_sessions_count"], 0)
            self.assertEqual(cov_u["eligible_count"], 0)
            self.assertEqual(cov_u["horizon_coverage"]["1D"]["calendar_uncertain"], 1)

            # 2026-12-30 + 2026-12-31 15:43 IST -> candidate 2027-01-01 is now PENDING_FUTURE_SESSIONS (verified 2027 calendar)
            j3 = RecommendationJournal(root / "j3.sqlite3")
            j3.capture_batch(source_type="COMBINED", snapshots=[
                _make_snap(symbol="TCS", decision="WATCH", data_as_of="2026-12-30", generated_at="2026-12-31T10:13:20+00:00"),
            ])
            cov_2027 = j3.get_outcome_coverage()
            self.assertEqual(cov_2027["pending_future_sessions_count"], 1)
            self.assertEqual(cov_2027["calendar_uncertainty_count"], 0)


if __name__ == "__main__":
    unittest.main()
