"""Deterministic tests for Lesson 11.6.69: Symbol-Level Live Quote Coverage & Feed Readiness."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from backend.app.core.market_data_router import (
    SymbolCoverageState,
    build_symbol_coverage_summary,
    evaluate_symbol_live_coverage,
)
from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.tests.test_angel_one_adapter_and_status_api import _dispatch_api

REPO_ROOT = Path(__file__).resolve().parents[2]
INDEX_HTML = REPO_ROOT / "frontend" / "index.html"
BROKER_STATUS_JS = REPO_ROOT / "frontend" / "assets" / "features" / "broker_status.js"
NOW_UTC = datetime(2026, 12, 23, 5, 0, 10, tzinfo=timezone.utc)
FRESH_TS = "2026-12-23T05:00:05+00:00"
STALE_TS = "2026-12-23T04:58:00+00:00"


class _DummyProvider:
    api_key = "test-key"
    client_code = "TEST123"
    password = "test-pwd"
    totp_secret = "JBSWY3DPEHPK3PXP"
    is_authenticated = False
    jwt_token = None
    feed_token = None
    cached_quotes = {}
    last_fetch_time = 0.0

    def connect(self) -> bool:
        self.is_authenticated = True
        return True

    def fetch_live_quotes(self):
        return {}


class TestSymbolLiveCoverage(unittest.TestCase):
    def test_01_to_14_all_symbol_coverage_states(self) -> None:
        # 1. Supported symbol with fresh quote -> LIVE_DATA_READY
        r1 = evaluate_symbol_live_coverage(
            symbol="TCS", selected_broker="angel_one", authenticated=True,
            broker_capability="SUPPORTED", ws_connected=True, subscribed=True,
            observation={"price": 4120.5, "observation_timestamp": FRESH_TS, "exchange_timestamp": FRESH_TS, "source": "ANGEL_ONE_WS"},
            market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC, eod_latest_session="2026-12-24",
        )
        self.assertEqual(r1["coverage_state"], SymbolCoverageState.LIVE_DATA_READY.value)
        self.assertTrue(r1["live_ready"])
        self.assertFalse(r1["order_execution_enabled"])
        self.assertFalse(r1["cross_broker_fallback_used"])

        # 2. Supported but unsubscribed symbol
        r2 = evaluate_symbol_live_coverage(
            symbol="INFY", selected_broker="angel_one", authenticated=True,
            broker_capability="SUPPORTED", ws_connected=True, subscribed=False,
            market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC,
        )
        self.assertEqual(r2["coverage_state"], SymbolCoverageState.SYMBOL_NOT_SUBSCRIBED.value)
        self.assertFalse(r2["live_ready"])

        # 3. Subscribed, awaiting first tick
        r3 = evaluate_symbol_live_coverage(
            symbol="WIPRO", selected_broker="angel_one", authenticated=True,
            broker_capability="SUPPORTED", ws_connected=True, subscribed=True,
            observation=None, market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC,
        )
        self.assertEqual(r3["coverage_state"], SymbolCoverageState.WAITING_FOR_FIRST_TICK.value)

        # 4. Stale tick rejected
        r4 = evaluate_symbol_live_coverage(
            symbol="TCS", selected_broker="angel_one", authenticated=True,
            broker_capability="SUPPORTED", ws_connected=True, subscribed=True,
            observation={"price": 4100.0, "observation_timestamp": STALE_TS, "exchange_timestamp": STALE_TS},
            market_session="REGULAR_MARKET_HOURS", freshness_ttl_seconds=15.0, now_utc=NOW_UTC,
        )
        self.assertEqual(r4["coverage_state"], SymbolCoverageState.LIVE_DATA_STALE.value)
        self.assertFalse(r4["live_ready"])

        # 5. Disconnected WebSocket
        r5 = evaluate_symbol_live_coverage(
            symbol="TCS", selected_broker="angel_one", authenticated=True,
            broker_capability="SUPPORTED", ws_connected=False, subscribed=True,
            observation={"price": 4120.5, "observation_timestamp": FRESH_TS},
            market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC,
        )
        self.assertEqual(r5["coverage_state"], SymbolCoverageState.LIVE_DATA_UNAVAILABLE.value)
        self.assertEqual(r5["unavailable_reason"], "WEBSOCKET_DISCONNECTED")

        # 6. Unsupported NSE symbol (e.g., Groww/Zerodha live quote NOT_SUPPORTED)
        r6 = evaluate_symbol_live_coverage(
            symbol="TCS", selected_broker="groww", authenticated=True,
            broker_capability="NOT_SUPPORTED", ws_connected=False, subscribed=False,
            market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC,
        )
        self.assertEqual(r6["coverage_state"], SymbolCoverageState.SYMBOL_NOT_SUPPORTED.value)

        # 7. Invalid symbol/token mapping
        r7 = evaluate_symbol_live_coverage(
            symbol="BADSYM", selected_broker="angel_one", authenticated=True,
            broker_capability="SUPPORTED", ws_connected=True, subscribed=False,
            token_mapping_valid=False, market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC,
        )
        self.assertEqual(r7["coverage_state"], SymbolCoverageState.LIVE_DATA_UNAVAILABLE.value)
        self.assertEqual(r7["unavailable_reason"], "INVALID_SYMBOL_TOKEN_MAPPING")

        # 8. Duplicate & out-of-order ticks rejected from live readiness
        r8_dup = evaluate_symbol_live_coverage(
            symbol="TCS", selected_broker="angel_one", authenticated=True,
            broker_capability="SUPPORTED", ws_connected=True, subscribed=True,
            observation={"price": 4120.5, "observation_timestamp": FRESH_TS, "is_duplicate": True},
            market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC,
        )
        self.assertEqual(r8_dup["coverage_state"], SymbolCoverageState.LIVE_DATA_STALE.value)
        self.assertEqual(r8_dup["unavailable_reason"], "DUPLICATE_TICK_IGNORED")

        r8_ooo = evaluate_symbol_live_coverage(
            symbol="TCS", selected_broker="angel_one", authenticated=True,
            broker_capability="SUPPORTED", ws_connected=True, subscribed=True,
            observation={"price": 4120.5, "observation_timestamp": FRESH_TS, "is_out_of_order": True},
            market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC,
        )
        self.assertEqual(r8_ooo["coverage_state"], SymbolCoverageState.LIVE_DATA_STALE.value)
        self.assertEqual(r8_ooo["unavailable_reason"], "OUT_OF_ORDER_TICK_REJECTED")

        # 9. No broker selected
        r9 = evaluate_symbol_live_coverage(
            symbol="TCS", selected_broker=None, authenticated=False,
            broker_capability="UNVERIFIED", ws_connected=False, subscribed=False,
            market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC, eod_latest_session="2026-12-24",
        )
        self.assertEqual(r9["coverage_state"], SymbolCoverageState.LIVE_DATA_UNAVAILABLE.value)
        self.assertEqual(r9["historical_eod_session"], "2026-12-24")

        # 10. Unauthenticated selected broker
        r10 = evaluate_symbol_live_coverage(
            symbol="TCS", selected_broker="angel_one", authenticated=False,
            broker_capability="SUPPORTED", ws_connected=False, subscribed=False,
            market_session="REGULAR_MARKET_HOURS", now_utc=NOW_UTC,
        )
        self.assertEqual(r10["coverage_state"], SymbolCoverageState.AUTHENTICATION_REQUIRED.value)

        # 13. Index tick does NOT establish equity coverage for another symbol
        summary = build_symbol_coverage_summary([r1, r2, r3, r4, r6, r10])
        self.assertEqual(summary["total"], 6)
        self.assertEqual(summary["live_ready"], 1)
        self.assertEqual(summary["waiting"], 2)
        self.assertEqual(summary["unsupported"], 1)
        self.assertEqual(summary["auth_required"], 1)
        self.assertEqual(summary["stale_or_unavailable"], 1)

    def test_read_only_api_endpoint_and_ui_invariants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("urllib.request.urlopen", side_effect=AssertionError("No broker API calls")):
                rt = TradeLensAppRuntime(
                    state_dir=Path(tmp) / "state",
                    environ={
                        "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                        "TRADELENS_RESEARCH_DATA_ROOT": str(Path(tmp) / "research"),
                        "TRADELENS_PUBLIC_EOD_DISABLE": "1",
                    },
                    provider=_DummyProvider(),
                    stage_b_progress_path=Path(tmp) / "stage_b_progress.json",
                )
                h = make_api_handler(rt)
                st, payload = _dispatch_api(h, "GET", "/api/brokers/symbol-coverage?symbols=NIFTY%2050,TCS,INFY")
                self.assertEqual(st, 200)
                self.assertTrue(payload["read_only"])
                self.assertFalse(payload["order_execution_enabled"])
                self.assertFalse(payload["auto_broker_auth"])
                self.assertFalse(payload["cross_broker_fallback_used"])
                self.assertEqual(payload["summary"]["total"], 3)

                # Reject oversized symbol list (>50)
                too_many = ",".join(f"SYM{i}" for i in range(51))
                st_400, _ = _dispatch_api(h, "GET", f"/api/brokers/symbol-coverage?symbols={too_many}")
                self.assertEqual(st_400, 400)

                # Reject invalid exchange
                st_ex, _ = _dispatch_api(h, "GET", "/api/brokers/symbol-coverage?symbols=TCS&exchange=CRYPTO")
                self.assertEqual(st_ex, 400)

        html = INDEX_HTML.read_text(encoding="utf-8")
        for eid in ("brokersSymbolCoverageCard", "brokersSymbolCoverageSummary", "brokersSymbolCoverageBody"):
            self.assertIn(f'id="{eid}"', html)
        brokers_match = re.search(r'<section id="panel-brokers"[\s\S]*?</section>', html)
        self.assertIsNotNone(brokers_match)
        self.assertNotIn("<input", brokers_match.group(0))
        chk = subprocess.run(["node", "--check", str(BROKER_STATUS_JS)], capture_output=True, text=True, check=False)
        self.assertEqual(chk.returncode, 0, chk.stderr)


if __name__ == "__main__":
    unittest.main()
