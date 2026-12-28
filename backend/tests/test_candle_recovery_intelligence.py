"""Offline tests for Lesson 11.6.55 historical candle coverage recovery intelligence."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.app.data.candle_cache import (
    CandleCacheKey,
    HistoricalRequestScheduler,
    LocalCandleCache,
    compute_universe_candle_coverage,
)
from backend.app.data.candle_recovery import (
    RECOVERY_CLASSIFICATIONS,
    classify_symbol_recovery,
    detect_ca_discontinuity,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api


def _make_candles(count: int, *, base_close: float = 100.0) -> list[dict]:
    out = []
    for i in range(count):
        day = (i % 28) + 1
        month = 1 + (i // 28)
        out.append({
            "timestamp": f"2026-{month:02d}-{day:02d}T00:00:00+05:30",
            "open": base_close,
            "high": base_close + 2.0,
            "low": base_close - 2.0,
            "close": base_close + 0.5,
            "volume": 1000,
        })
    return out


class TestCandleRecoveryIntelligence(unittest.TestCase):
    def test_01_all_recovery_classifications_covered(self) -> None:
        observed = set()

        # COVERAGE_READY
        r = classify_symbol_recovery(
            symbol="INFY", token="1594", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=True, available_candle_count=25, invalid_candle_count=0,
            required_candle_count=21, is_complete=True,
            last_candle_timestamp="2026-12-28T00:00:00+05:30",
            last_successful_retrieval_utc="2026-12-28T09:55:00+00:00",
            broker_authenticated=True,
        )
        self.assertEqual(r["recovery_classification"], "COVERAGE_READY")
        self.assertFalse(r["retry_eligible"])
        observed.add(r["recovery_classification"])

        # INSUFFICIENT_HISTORY
        r = classify_symbol_recovery(
            symbol="TCS", token="11536", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=True, available_candle_count=40, invalid_candle_count=0,
            required_candle_count=50, is_complete=False,
            last_candle_timestamp="2026-12-28T00:00:00+05:30",
            last_successful_retrieval_utc="2026-12-28T09:55:00+00:00",
            broker_authenticated=True,
        )
        self.assertEqual(r["recovery_classification"], "INSUFFICIENT_HISTORY")
        self.assertTrue(r["retry_eligible"])
        observed.add(r["recovery_classification"])

        # RETRY_ELIGIBLE (missing cache, authenticated, no cooldown/error)
        r = classify_symbol_recovery(
            symbol="SBIN", token="3045", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=False, available_candle_count=0, invalid_candle_count=0,
            required_candle_count=21, is_complete=False,
            last_candle_timestamp=None, last_successful_retrieval_utc=None,
            broker_authenticated=True,
        )
        self.assertEqual(r["failure_classification"], "NO_CACHE_NEVER_ACQUIRED")
        self.assertEqual(r["recovery_classification"], "RETRY_ELIGIBLE")
        self.assertTrue(r["retry_eligible"])
        observed.add(r["recovery_classification"])

        # COOLDOWN_ACTIVE (never bypassed even when authenticated)
        r = classify_symbol_recovery(
            symbol="SBIN", token="3045", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=False, available_candle_count=0, invalid_candle_count=0,
            required_candle_count=21, is_complete=False,
            last_candle_timestamp=None, last_successful_retrieval_utc=None,
            broker_authenticated=True, cooldown_active=True,
        )
        self.assertEqual(r["recovery_classification"], "COOLDOWN_ACTIVE")
        self.assertFalse(r["retry_eligible"])
        observed.add(r["recovery_classification"])

        # AUTH_REQUIRED
        r = classify_symbol_recovery(
            symbol="SBIN", token="3045", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=False, available_candle_count=0, invalid_candle_count=0,
            required_candle_count=21, is_complete=False,
            last_candle_timestamp=None, last_successful_retrieval_utc=None,
            broker_authenticated=False,
        )
        self.assertEqual(r["recovery_classification"], "AUTH_REQUIRED")
        self.assertFalse(r["retry_eligible"])
        observed.add(r["recovery_classification"])

        # PROVIDER_RATE_LIMITED (AB1004 / 403)
        r = classify_symbol_recovery(
            symbol="SBIN", token="3045", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=False, available_candle_count=0, invalid_candle_count=0,
            required_candle_count=21, is_complete=False,
            last_candle_timestamp=None, last_successful_retrieval_utc=None,
            broker_authenticated=True,
            key_diagnostic={"last_error_category": "PROVIDER_SERVICE_ERROR", "last_error_code": "AB1004"},
        )
        self.assertEqual(r["failure_classification"], "PROVIDER_RATE_LIMITED")
        self.assertEqual(r["recovery_classification"], "PROVIDER_RATE_LIMITED")
        self.assertFalse(r["retry_eligible"])
        observed.add(r["recovery_classification"])

        # NETWORK_RECOVERY_PENDING
        r = classify_symbol_recovery(
            symbol="SBIN", token="3045", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=False, available_candle_count=0, invalid_candle_count=0,
            required_candle_count=21, is_complete=False,
            last_candle_timestamp=None, last_successful_retrieval_utc=None,
            broker_authenticated=True,
            key_diagnostic={"last_error_category": "NETWORK_ERROR", "last_error_code": "TIMEOUT"},
        )
        self.assertEqual(r["failure_classification"], "NETWORK_FAILURE")
        self.assertEqual(r["recovery_classification"], "NETWORK_RECOVERY_PENDING")
        self.assertTrue(r["retry_eligible"])
        observed.add(r["recovery_classification"])

        # DATA_VALIDATION_BLOCKED (invalid candles & CA discontinuity)
        r_inv = classify_symbol_recovery(
            symbol="SBIN", token="3045", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=True, available_candle_count=0, invalid_candle_count=5,
            required_candle_count=21, is_complete=False,
            last_candle_timestamp=None, last_successful_retrieval_utc=None,
            broker_authenticated=True,
        )
        self.assertEqual(r_inv["failure_classification"], "INVALID_OR_REJECTED_HISTORY")
        self.assertEqual(r_inv["recovery_classification"], "DATA_VALIDATION_BLOCKED")
        self.assertFalse(r_inv["retry_eligible"])
        observed.add(r_inv["recovery_classification"])

        ca = detect_ca_discontinuity([
            {"timestamp": "2026-12-20T00:00:00+05:30", "close": 1000.0},
            {"timestamp": "2026-12-21T00:00:00+05:30", "close": 500.0},
        ])
        self.assertIsNotNone(ca)
        r_ca = classify_symbol_recovery(
            symbol="SBIN", token="3045", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=True, available_candle_count=25, invalid_candle_count=0,
            required_candle_count=21, is_complete=False,
            last_candle_timestamp="2026-12-21T00:00:00+05:30",
            last_successful_retrieval_utc="2026-12-21T10:00:00+00:00",
            ca_discontinuity=ca, broker_authenticated=True,
        )
        self.assertEqual(r_ca["failure_classification"], "CORPORATE_ACTION_DISCONTINUITY")
        self.assertEqual(r_ca["recovery_classification"], "DATA_VALIDATION_BLOCKED")
        self.assertFalse(r_ca["retry_eligible"])

        # UNKNOWN (cached candles with no strategy selected)
        r_unk = classify_symbol_recovery(
            symbol="INFY", token="1594", exchange="NSE", timeframe="ONE_DAY",
            cache_file_exists=True, available_candle_count=40, invalid_candle_count=0,
            required_candle_count=None, is_complete=False,
            last_candle_timestamp="2026-12-28T00:00:00+05:30",
            last_successful_retrieval_utc="2026-12-28T09:55:00+00:00",
            broker_authenticated=True,
        )
        self.assertEqual(r_unk["recovery_classification"], "UNKNOWN")
        self.assertFalse(r_unk["retry_eligible"])
        observed.add(r_unk["recovery_classification"])

        self.assertEqual(observed, set(RECOVERY_CLASSIFICATIONS))

    def test_02_missing_cache_does_not_infer_provider_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = LocalCandleCache(Path(td))
            sched = HistoricalRequestScheduler(cache=cache)
            universe = [{"symbol": "SBIN", "token": "3045", "exchange": "NSE"}]
            cov = compute_universe_candle_coverage(
                cache, sched, universe, strategy="market_scanner_20d", broker_authenticated=True
            )
            row = cov["stocks"][0]
            self.assertFalse(row["cache_file_exists"])
            self.assertEqual(row["failure_classification"], "NO_CACHE_NEVER_ACQUIRED")
            self.assertEqual(row["recovery_classification"], "RETRY_ELIGIBLE")
            self.assertTrue(row["retry_eligible"])

    def test_03_scheduler_cache_first_and_cooldown_never_bypassed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            now = [100.0]
            cache = LocalCandleCache(Path(td))
            sched = HistoricalRequestScheduler(
                cache=cache, min_interval_sec=1.5, cooldown_sec=60.0,
                clock=lambda: now[0], sleeper=lambda _s: None,
            )
            key = CandleCacheKey("angel_one", "NSE", "1594", "1594", "ONE_DAY")
            cache.save_candles(key, _make_candles(25), source="angel_one")

            calls = {"n": 0}
            def _fetch():
                calls["n"] += 1
                return _make_candles(25)

            res = sched.acquire_candles(key, _fetch)
            self.assertTrue(res.cache_hit)
            self.assertEqual(calls["n"], 0)

            # Trigger 403 cooldown on another key
            miss_key = CandleCacheKey("angel_one", "NSE", "3045", "3045", "ONE_DAY")
            def _fail_403():
                err = RuntimeError("HTTP 403 Forbidden")
                err.http_status = 403
                err.error_code = "HTTP_403"
                raise err

            r403 = sched.acquire_candles(miss_key, _fail_403)
            self.assertTrue(r403.rate_limited)
            self.assertTrue(sched.in_cooldown())

            cov = compute_universe_candle_coverage(
                cache,
                sched,
                [{"symbol": "SBIN", "token": "3045", "exchange": "NSE"}],
                strategy="market_scanner_20d",
                broker_authenticated=True,
            )
            row = cov["stocks"][0]
            self.assertEqual(row["failure_classification"], "PROVIDER_HTTP_403_FORBIDDEN")
            self.assertEqual(row["recovery_classification"], "COOLDOWN_ACTIVE")
            self.assertFalse(row["retry_eligible"])
            self.assertTrue(cov["scheduler_policy"]["cooldown_active"])

    def test_04_api_zero_network_calls_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = TradeLensAppRuntime(
                state_dir=Path(td) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(td) / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": td,
                    "ANGEL_ONE_API_KEY": "TOP_SECRET_API_KEY_12345",
                },
            )
            rt.provider = SimpleNamespace(
                is_authenticated=False,
                last_auth_error=None,
                last_rest_error={
                    "category": "REST_FORBIDDEN",
                    "http_status": 403,
                    "error_code": "HTTP_403",
                    "message": "Denied TOP_SECRET_API_KEY_12345",
                },
                _candle_scheduler=None,
            )
            cache = LocalCandleCache(Path(td) / "state" / "candle_cache")
            cache.save_candles(
                CandleCacheKey("angel_one", "NSE", "16669", "16669", "ONE_DAY"),
                _make_candles(25),
                source="angel_one",
            )
            handler_cls = make_api_handler(rt)
            with patch("urllib.request.urlopen") as mock_urlopen, patch.object(
                HistoricalRequestScheduler, "acquire_candles"
            ) as mock_acquire:
                status, data = _dispatch_api(
                    handler_cls,
                    "GET",
                    "/api/candles/coverage?timeframe=ONE_DAY&strategy=market_scanner_20d",
                )
                self.assertEqual(status, 200)
                raw_body = json.dumps(data)
                self.assertNotIn("TOP_SECRET_API_KEY_12345", raw_body)
                self.assertTrue(data["cache_only"])
                self.assertFalse(data["order_execution_enabled"])
                self.assertIn("recovery_summary", data)
                self.assertIn("scheduler_policy", data)
                self.assertIn("provider_error_context", data)
                self.assertFalse(data["scheduler_policy"]["auto_recovery_enabled"])
                mock_urlopen.assert_not_called()
                mock_acquire.assert_not_called()

    def test_05_provider_global_error_does_not_falsely_attribute_to_unattempted_symbol(self) -> None:
        """Case 8: Missing cache + unrelated provider-global REST error -> UNKNOWN, not per-symbol 403/rate-limit."""
        with tempfile.TemporaryDirectory() as td:
            now = [100.0]
            cache = LocalCandleCache(Path(td))
            sched = HistoricalRequestScheduler(
                cache=cache, min_interval_sec=1.5, cooldown_sec=60.0,
                clock=lambda: now[0], sleeper=lambda _s: None,
            )
            # Simulate a provider-global REST error without any per-symbol diagnostic for SBIN,
            # and with cooldown NOT active (e.g., past cooldown or non-rate-limit global error).
            cov = compute_universe_candle_coverage(
                cache,
                sched,
                [{"symbol": "SBIN", "token": "3045", "exchange": "NSE"}],
                strategy="market_scanner_20d",
                broker_authenticated=True,
                last_rest_error={
                    "category": "REST_FORBIDDEN",
                    "http_status": 403,
                    "error_code": "HTTP_403",
                    "message": "Global 403 on another symbol",
                },
            )
            row = cov["stocks"][0]
            self.assertEqual(row["failure_classification"], "NO_CACHE_NEVER_ACQUIRED")
            self.assertEqual(row["recovery_classification"], "UNKNOWN")
            self.assertFalse(row["retry_eligible"])
            self.assertEqual(row["error_attribution_scope"], "PROVIDER_GLOBAL")
            self.assertEqual(cov["provider_error_context"]["rest_error_category"], "REST_FORBIDDEN")

    def test_06_scheduler_per_symbol_network_and_rate_limit_precedence(self) -> None:
        """Cases 6 & 7 using actual HistoricalRequestScheduler diagnostics."""
        with tempfile.TemporaryDirectory() as td:
            now = [100.0]
            cache = LocalCandleCache(Path(td))
            sched = HistoricalRequestScheduler(
                cache=cache, min_interval_sec=1.5, cooldown_sec=60.0,
                clock=lambda: now[0], sleeper=lambda _s: None,
            )
            # Per-symbol network failure on TCS
            tcs_key = CandleCacheKey("angel_one", "NSE", "11536", "11536", "ONE_DAY")
            def _fail_net():
                raise TimeoutError("timed out")
            sched.acquire_candles(tcs_key, _fail_net)
            self.assertFalse(sched.in_cooldown())

            # Per-symbol AB1004 rate limit on INFY (does not trigger cooldown, but blocks INFY)
            infy_key = CandleCacheKey("angel_one", "NSE", "1594", "1594", "ONE_DAY")
            def _fail_ab1004():
                err = RuntimeError("Something went wrong")
                err.error_code = "AB1004"
                raise err
            sched.acquire_candles(infy_key, _fail_ab1004)
            self.assertFalse(sched.in_cooldown())

            cov = compute_universe_candle_coverage(
                cache,
                sched,
                [
                    {"symbol": "TCS", "token": "11536", "exchange": "NSE"},
                    {"symbol": "INFY", "token": "1594", "exchange": "NSE"},
                    {"symbol": "SBIN", "token": "3045", "exchange": "NSE"},
                ],
                strategy="market_scanner_20d",
                broker_authenticated=True,
            )
            by_sym = {r["symbol"]: r for r in cov["stocks"]}
            self.assertEqual(by_sym["TCS"]["failure_classification"], "NETWORK_FAILURE")
            self.assertEqual(by_sym["TCS"]["recovery_classification"], "NETWORK_RECOVERY_PENDING")
            self.assertTrue(by_sym["TCS"]["retry_eligible"])

            self.assertEqual(by_sym["INFY"]["failure_classification"], "PROVIDER_RATE_LIMITED")
            self.assertEqual(by_sym["INFY"]["recovery_classification"], "PROVIDER_RATE_LIMITED")
            self.assertFalse(by_sym["INFY"]["retry_eligible"])

            self.assertEqual(by_sym["SBIN"]["failure_classification"], "NO_CACHE_NEVER_ACQUIRED")
            self.assertEqual(by_sym["SBIN"]["recovery_classification"], "RETRY_ELIGIBLE")
            self.assertTrue(by_sym["SBIN"]["retry_eligible"])

    def test_07_no_strategy_unverified_requirements_never_auth_or_retry(self) -> None:
        """Lesson 11.6.56: No strategy -> UNKNOWN & retry_eligible=False regardless of auth or global error."""
        with tempfile.TemporaryDirectory() as td:
            cache = LocalCandleCache(Path(td))
            sched = HistoricalRequestScheduler(cache=cache)
            cache.save_candles(
                CandleCacheKey("angel_one", "NSE", "16669", "16669", "ONE_DAY"),
                _make_candles(40),
                source="angel_one",
            )
            universe = [
                {"symbol": "BAJAJ-AUTO", "token": "16669", "exchange": "NSE"},
                {"symbol": "SBIN", "token": "3045", "exchange": "NSE"},
            ]
            for auth in (False, True):
                for rest_err in (None, {"category": "REST_FORBIDDEN", "http_status": 403, "error_code": "HTTP_403"}):
                    cov = compute_universe_candle_coverage(
                        cache,
                        sched,
                        universe,
                        strategy=None,
                        broker_authenticated=auth,
                        last_rest_error=rest_err,
                    )
                    self.assertEqual(cov["requirements_status"], "REQUIREMENTS_UNVERIFIED")
                    self.assertIsNone(cov["required_candle_count"])
                    self.assertEqual(cov["broker_authenticated"], auth)
                    self.assertEqual(cov["recovery_summary"]["retry_eligible_count"], 0)
                    self.assertEqual(cov["recovery_summary"]["by_recovery_classification"]["AUTH_REQUIRED"], 0)
                    self.assertEqual(cov["recovery_summary"]["by_recovery_classification"]["RETRY_ELIGIBLE"], 0)
                    self.assertEqual(cov["recovery_summary"]["by_recovery_classification"]["UNKNOWN"], 2)
                    for row in cov["stocks"]:
                        self.assertEqual(row["recovery_classification"], "UNKNOWN")
                        self.assertFalse(row["retry_eligible"])

    def test_08_all_four_strategies_thresholds_and_precedence(self) -> None:
        """Lesson 11.6.56: Verify all 4 strategy thresholds, sufficient/insufficient cache, auth & cooldown."""
        expected = {
            "market_scanner_20d": 21,
            "technicals_ema50": 50,
            "market_scanner_50d": 51,
            "technicals_ema200": 200,
        }
        with tempfile.TemporaryDirectory() as td:
            now = [100.0]
            cache = LocalCandleCache(Path(td))
            sched = HistoricalRequestScheduler(
                cache=cache, min_interval_sec=1.5, cooldown_sec=60.0,
                clock=lambda: now[0], sleeper=lambda _s: None,
            )
            # INFY has 200 candles (sufficient for all 4), TCS has 20 (insufficient for all 4), SBIN has 0 (missing)
            cache.save_candles(
                CandleCacheKey("angel_one", "NSE", "1594", "1594", "ONE_DAY"),
                _make_candles(200),
                source="angel_one",
            )
            cache.save_candles(
                CandleCacheKey("angel_one", "NSE", "11536", "11536", "ONE_DAY"),
                _make_candles(20),
                source="angel_one",
            )
            universe = [
                {"symbol": "INFY", "token": "1594", "exchange": "NSE"},
                {"symbol": "TCS", "token": "11536", "exchange": "NSE"},
                {"symbol": "SBIN", "token": "3045", "exchange": "NSE"},
            ]

            for strat, req_cnt in expected.items():
                # 1. Unauthenticated
                cov_unauth = compute_universe_candle_coverage(
                    cache, sched, universe, strategy=strat, broker_authenticated=False
                )
                self.assertEqual(cov_unauth["required_candle_count"], req_cnt)
                by_s = {r["symbol"]: r for r in cov_unauth["stocks"]}
                self.assertEqual(by_s["INFY"]["recovery_classification"], "COVERAGE_READY")
                self.assertFalse(by_s["INFY"]["retry_eligible"])
                self.assertEqual(by_s["TCS"]["recovery_classification"], "INSUFFICIENT_HISTORY")
                self.assertFalse(by_s["TCS"]["retry_eligible"])
                self.assertEqual(by_s["SBIN"]["recovery_classification"], "AUTH_REQUIRED")
                self.assertFalse(by_s["SBIN"]["retry_eligible"])

                # 2. Authenticated without cooldown
                cov_auth = compute_universe_candle_coverage(
                    cache, sched, universe, strategy=strat, broker_authenticated=True
                )
                by_a = {r["symbol"]: r for r in cov_auth["stocks"]}
                self.assertEqual(by_a["INFY"]["recovery_classification"], "COVERAGE_READY")
                self.assertFalse(by_a["INFY"]["retry_eligible"])
                self.assertEqual(by_a["TCS"]["recovery_classification"], "INSUFFICIENT_HISTORY")
                self.assertTrue(by_a["TCS"]["retry_eligible"])
                self.assertEqual(by_a["SBIN"]["recovery_classification"], "RETRY_ELIGIBLE")
                self.assertTrue(by_a["SBIN"]["retry_eligible"])

            # 3. Active cooldown overrides RETRY_ELIGIBLE & INSUFFICIENT_HISTORY even when authenticated
            sched._cooldown_until = now[0] + 60.0
            cov_cd = compute_universe_candle_coverage(
                cache, sched, universe, strategy="market_scanner_20d", broker_authenticated=True
            )
            by_c = {r["symbol"]: r for r in cov_cd["stocks"]}
            self.assertEqual(by_c["INFY"]["recovery_classification"], "COVERAGE_READY")
            self.assertEqual(by_c["TCS"]["recovery_classification"], "COOLDOWN_ACTIVE")
            self.assertFalse(by_c["TCS"]["retry_eligible"])
            self.assertEqual(by_c["SBIN"]["recovery_classification"], "COOLDOWN_ACTIVE")
            self.assertFalse(by_c["SBIN"]["retry_eligible"])

    def test_09_frontend_recovery_intelligence_panel_and_js_syntax(self) -> None:
        html_path = Path("frontend/index.html")
        text = html_path.read_text(encoding="utf-8")
        for token in (
            "coverageRecoveryBar",
            "covRecRetryEligible",
            "covRecCooldown",
            "covRecAuthReq",
            "covRecRateLimited",
            "covRecValBlocked",
            "Recovery / Retry",
            "Policy Permits (Not Scheduled)",
            "Retry: Blocked (Cooldown)",
            "Retry: Blocked (Auth Req)",
            "Retry: Unverified",
            "Synced: UNAVAILABLE",
            "min-w-[980px]",
            "min-w-[260px]",
            "recovery_classification",
            "last_successful_retrieval_utc",
        ):
            self.assertIn(token, text)

        import re
        scripts = re.findall(r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>", text, flags=re.DOTALL | re.IGNORECASE)
        self.assertTrue(len(scripts) > 0)
        with tempfile.TemporaryDirectory() as td:
            js_file = Path(td) / "inline_check.mjs"
            js_file.write_text(scripts[-1], encoding="utf-8")
            chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
            self.assertEqual(chk.returncode, 0, f"Frontend inline JS syntax error:\n{chk.stderr}")


if __name__ == "__main__":
    unittest.main()
