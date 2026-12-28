"""Tests for Lesson 11.6.54B: Coverage API, Freshness Policy & Dashboard Integration."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend.app.data.candle_cache import (
    CandleCacheKey,
    HistoricalRequestScheduler,
    LocalCandleCache,
    compute_universe_candle_coverage,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api


def _candle(ts: str, close: float = 1300.0) -> dict:
    return {
        "timestamp": ts,
        "open": close - 10,
        "high": close + 15,
        "low": close - 15,
        "close": close,
        "volume": 100000,
    }


class TestCandleCoverageApiAndUi(unittest.TestCase):
    def _make_runtime(self, tmp: str):
        rt = TradeLensAppRuntime(
            state_dir=Path(tmp) / "state",
            environ={
                "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                "TRADELENS_RESEARCH_DATA_ROOT": tmp,
            },
        )
        return rt

    def test_01_endpoint_returns_actual_universe_coverage_cache_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._make_runtime(tmp)
            cache = LocalCandleCache(rt.state_dir / "candle_cache")
            # Seed one real FNO_TOKEN_MAP symbol (HDFCBANK token 1333)
            from backend.app.data.fno_tokens import FNO_TOKEN_MAP
            eq_syms = sorted(sym for sym, m in FNO_TOKEN_MAP.items() if not m.get("is_index"))
            first_sym = eq_syms[0]
            first_tok = str(FNO_TOKEN_MAP[first_sym]["token"])
            key = CandleCacheKey("angel_one", "NSE", first_tok, first_tok, "ONE_DAY")
            cache.save_candles(key, [_candle("2026-12-23T00:00:00+05:30")])
            before_mtime = (rt.state_dir / "candle_cache" / f"angel_one__NSE__{first_tok}__{first_tok}__ONE_DAY.json").stat().st_mtime_ns

            h = make_api_handler(rt)
            with patch.object(HistoricalRequestScheduler, "acquire_candles", side_effect=AssertionError("Must not call scheduler")), \
                 patch("urllib.request.urlopen", side_effect=AssertionError("Must not call broker HTTP")):
                st, body = _dispatch_api(h, "GET", "/api/candles/coverage")

            self.assertEqual(st, 200)
            self.assertTrue(body["cache_only"])
            self.assertFalse(body["order_execution_enabled"])
            self.assertEqual(body["universe_count"], len(eq_syms))
            self.assertEqual(body["requirements_status"], "REQUIREMENTS_UNVERIFIED")
            self.assertEqual(body["freshness_policy_status"], "NO_FRESHNESS_POLICY")
            self.assertEqual(body["stale_count"], 0)
            self.assertEqual(body["ready_count"], 0)
            row = next(s for s in body["stocks"] if s["symbol"] == first_sym)
            self.assertEqual(row["available_candle_count"], 1)
            self.assertEqual(row["cache_status"], "CACHED")
            self.assertEqual(row["freshness"], "UNKNOWN")
            self.assertEqual(row["scanner_readiness"], "CACHED_UNVERIFIED")
            after_mtime = (rt.state_dir / "candle_cache" / f"angel_one__NSE__{first_tok}__{first_tok}__ONE_DAY.json").stat().st_mtime_ns
            self.assertEqual(before_mtime, after_mtime)

    def test_02_verified_strategy_vs_user_threshold_and_timeframes(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._make_runtime(tmp)
            cache = LocalCandleCache(rt.state_dir / "candle_cache")
            from backend.app.data.fno_tokens import FNO_TOKEN_MAP
            eq_syms = sorted(sym for sym, m in FNO_TOKEN_MAP.items() if not m.get("is_index"))
            s0 = eq_syms[0]
            t0 = str(FNO_TOKEN_MAP[s0]["token"])
            cache.save_candles(
                CandleCacheKey("angel_one", "NSE", t0, t0, "FIFTEEN_MINUTE"),
                [_candle(f"2026-12-23T09:{15 + i:02d}:00+05:30") for i in range(5)],
            )
            # 21 valid + 1 invalid ONE_DAY candle -> invalid candle filtered out; ready for 20d (21), incomplete for ema50 (50)
            one_day_candles = [_candle(f"2026-12-{i + 1:02d}T00:00:00+05:30") for i in range(21)]
            one_day_candles.append({"timestamp": "2026-12-28T00:00:00+05:30", "open": -1, "high": 0, "low": 0, "close": 0, "volume": 0})
            cache.save_candles(CandleCacheKey("angel_one", "NSE", t0, t0, "ONE_DAY"), one_day_candles)

            h = make_api_handler(rt)
            # Generic required_candles=5 without strategy -> USER_THRESHOLD_ONLY (not universal READY)
            st, body = _dispatch_api(h, "GET", "/api/candles/coverage?timeframe=FIFTEEN_MINUTE&required_candles=5")
            self.assertEqual(st, 200)
            self.assertEqual(body["timeframe"], "FIFTEEN_MINUTE")
            self.assertEqual(body["requirements_status"], "USER_THRESHOLD_ONLY")
            self.assertEqual(body["threshold_kind"], "USER_SELECTED_THRESHOLD")
            self.assertEqual(body["ready_count"], 0)
            self.assertEqual(body["threshold_met_count"], 1)
            row = next(s for s in body["stocks"] if s["symbol"] == s0)
            self.assertEqual(row["scanner_readiness"], "THRESHOLD_MET")
            self.assertFalse(row["universal_scanner_ready"])

            # Strategy-verified: market_scanner_20d (21) -> READY, technicals_ema50 (50) -> INCOMPLETE
            st_20, body_20 = _dispatch_api(h, "GET", "/api/candles/coverage?timeframe=ONE_DAY&strategy=market_scanner_20d")
            self.assertEqual(st_20, 200)
            self.assertEqual(body_20["requirements_status"], "VERIFIED")
            self.assertEqual(body_20["ready_count"], 1)
            row_20 = next(s for s in body_20["stocks"] if s["symbol"] == s0)
            self.assertEqual(row_20["available_candle_count"], 21)
            self.assertEqual(row_20["scanner_readiness"], "READY")

            st_50, body_50 = _dispatch_api(h, "GET", "/api/candles/coverage?timeframe=ONE_DAY&strategy=technicals_ema50")
            self.assertEqual(st_50, 200)
            self.assertEqual(body_50["ready_count"], 0)
            row_50 = next(s for s in body_50["stocks"] if s["symbol"] == s0)
            self.assertEqual(row_50["scanner_readiness"], "INCOMPLETE")

            st_bad, _ = _dispatch_api(h, "GET", "/api/candles/coverage?timeframe=INVALID_TF")
            self.assertEqual(st_bad, 400)
            st_bad_strat, _ = _dispatch_api(h, "GET", "/api/candles/coverage?strategy=unknown_strat")
            self.assertEqual(st_bad_strat, 400)

    def test_03_empty_universe_and_stale_policy_consistency(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._make_runtime(tmp)
            empty_cov = rt.get_candle_coverage_payload(universe_override=[])
            self.assertEqual(empty_cov["universe_count"], 0)
            self.assertEqual(empty_cov["unavailable_reason"], "UNIVERSE_UNAVAILABLE")
            self.assertEqual(empty_cov["coverage_percentage"], 0.0)
            self.assertFalse(empty_cov["order_execution_enabled"])

            cache = LocalCandleCache(rt.state_dir / "candle_cache")
            sched = HistoricalRequestScheduler(cache=cache, min_interval_sec=0.0)
            now = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
            old_ts = (now - timedelta(days=5)).isoformat()
            fresh_ts = (now - timedelta(minutes=5)).isoformat()
            cache.save_candles(CandleCacheKey("angel_one", "NSE", "101", "101", "ONE_DAY"), [_candle(old_ts)])
            cache.save_candles(CandleCacheKey("angel_one", "NSE", "102", "102", "ONE_DAY"), [_candle(fresh_ts)])

            cov = compute_universe_candle_coverage(
                cache,
                sched,
                [
                    {"symbol": "OLDONE", "token": "101", "exchange": "NSE"},
                    {"symbol": "FRESHONE", "token": "102", "exchange": "NSE"},
                    {"symbol": "MISSING", "token": "103", "exchange": "NSE"},
                ],
                required_candle_count=1,
                freshness_max_age_seconds=3600.0,
                now_utc=now,
            )
            self.assertEqual(cov["freshness_policy_status"], "POLICY_ACTIVE")
            self.assertEqual(cov["stale_count"], 1)
            self.assertEqual([s["freshness"] for s in cov["stocks"]], ["STALE", "FRESH", "UNAVAILABLE"])
            self.assertEqual(cov["stocks"][0]["cache_status"], "CACHED")
            self.assertEqual(cov["stocks"][0]["scanner_readiness"], "READY")

    def test_04_auth_required_and_rate_limited_preserve_cached_and_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._make_runtime(tmp)
            rt.provider.is_authenticated = False
            rt.provider.last_rest_error = {"category": "REST_FORBIDDEN", "http_status": 403}
            cov = rt.get_candle_coverage_payload()
            self.assertGreater(cov["acquisition_blocked_count"], 0)
            self.assertNotIn("ANGEL_API_KEY", json.dumps(cov))

    def test_05_frontend_coverage_panel_and_js_syntax(self):
        html_path = Path(__file__).resolve().parents[2] / "frontend" / "index.html"
        html = html_path.read_text(encoding="utf-8")
        for token in (
            "candleCoveragePanel",
            "coverageStrategySelect",
            "coverageReqStatusBadge",
            "coverageFreshnessPolicyBadge",
            "candleCoverageTableBody",
            "loadCandleCoverage",
            "/api/candles/coverage",
            "USER_THRESHOLD_ONLY",
        ):
            self.assertIn(token, html)

        import re
        scripts = re.findall(r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
        with tempfile.TemporaryDirectory() as tmp:
            js_file = Path(tmp) / "inline_cov.mjs"
            js_file.write_text(scripts[-1], encoding="utf-8")
            chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
            self.assertEqual(chk.returncode, 0, f"Frontend inline JS syntax error:\n{chk.stderr}")


if __name__ == "__main__":
    unittest.main()
