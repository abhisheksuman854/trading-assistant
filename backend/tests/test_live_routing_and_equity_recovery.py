"""Tests for Lesson 11.6.33: Live Market Routing, Equity Readiness & Automatic Archive Selection."""

from __future__ import annotations

import csv
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.main import TradeLensAppRuntime


def _write_eod_archive(root: Path, subdir: str, dates: list[str]) -> None:
    d = root / "prospective" / "archive" / subdir
    d.mkdir(parents=True, exist_ok=True)
    with (d / "indices_daily.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["date", "index_name", "open", "high", "low", "close", "volume", "turnover", "source_file"],
        )
        w.writeheader()
        for dt in dates:
            w.writerow({
                "date": dt,
                "index_name": "Nifty 50",
                "open": "25000",
                "high": "25100",
                "low": "24900",
                "close": "25050",
                "volume": "1000000",
                "turnover": "1000",
                "source_file": "ind.csv",
            })
    with (d / "cm_eq_isin_prospective.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["date", "isin", "symbol", "series", "open", "high", "low", "close", "prev_close", "volume", "turnover"],
        )
        w.writeheader()
        for idx, dt in enumerate(dates):
            px = 100.0 + idx * 0.5
            w.writerow({
                "date": dt,
                "isin": "INE000000001",
                "symbol": "TESTEQ",
                "series": "EQ",
                "open": f"{px:.2f}",
                "high": f"{px + 1.0:.2f}",
                "low": f"{px - 1.0:.2f}",
                "close": f"{px + 0.5:.2f}",
                "prev_close": f"{px:.2f}",
                "volume": "500000",
                "turnover": "50000000",
            })


class TestLiveRoutingAndEquityRecovery(unittest.TestCase):
    def test_01_angel_live_scanner_no_nameerror_and_explicit_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = TradeLensAppRuntime(
                state_dir=Path(tmp) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": tmp,
                },
            )
            payload = rt.get_scanner_opportunities_payload(source="angel_live")
            self.assertEqual(payload["status"], "UNAVAILABLE")
            self.assertFalse(payload["order_execution_enabled"])

    def test_02_scan_payload_live_readiness_distinguishes_index_live_vs_equity_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = TradeLensAppRuntime(
                state_dir=Path(tmp) / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(Path(tmp) / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": tmp,
                },
            )
            live_snap = {
                "engine_status": "LIVE",
                "data_status": "LIVE",
                "remote_available": False,
                "failure_reasons": [],
                "warnings": [],
                "signals": {
                    "broker_auth_status": "AUTHENTICATED",
                    "in_trading_hours": True,
                    "transport_status": "SOCKET_CONNECTED",
                    "market_data_delivery_status": "RECEIVING_TICKS",
                },
            }
            live_indices = [{"symbol": "NIFTY 50", "value": 25356.95, "presentation_status": "LIVE"}]
            with patch.object(rt, "_active_stock_universe", return_value=([], live_snap)), \
                 patch.object(rt, "_resolve_indices_for_status", return_value=live_indices):
                scan = rt.get_scan_payload()

            self.assertEqual(scan["empty_universe_reason"], "LIVE_EQUITY_CANDLE_FETCH_EMPTY")
            lr = scan["live_readiness"]
            self.assertTrue(lr["live_index_feed_available"])
            self.assertFalse(lr["live_equity_candles_available"])
            self.assertFalse(lr["live_recommendations_operational"])
            self.assertEqual(lr["status_label"], "LIVE INDEX FEED AVAILABLE — EQUITY SCANNER NOT READY")

    def test_03_scanner_automatically_prefers_candidate_34_over_original_10(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_eod_archive(root, "normalized", ["2026-12-16", "2026-12-17"])
            _write_eod_archive(root, "normalized_candidate_34", ["2026-12-22", "2026-12-23"])
            rt = TradeLensAppRuntime(
                state_dir=root / "state",
                environ={
                    "TRADELENS_RUNTIME_STATE_DIR": str(root / "state"),
                    "TRADELENS_RESEARCH_DATA_ROOT": str(root),
                },
            )
            payload = rt.get_scanner_opportunities_payload(source="nse_eod")
            self.assertEqual(payload["archive_source"], "candidate_34")
            self.assertEqual(payload["session_date"], "2026-12-23")

            explicit = rt.get_scanner_opportunities_payload(source="nse_eod", archive_source="original_10")
            self.assertEqual(explicit["archive_source"], "original_10")
            self.assertEqual(explicit["session_date"], "2026-12-17")

    def test_04_frontend_workspace_router_and_archive_default_contracts(self):
        html_path = Path(__file__).resolve().parents[2] / "frontend" / "index.html"
        html = html_path.read_text(encoding="utf-8")
        self.assertIn("workspaceModeSwitcher", html)
        self.assertIn("computeWorkspaceRoutingDecision", html)
        self.assertIn("LIVE INDEX FEED AVAILABLE — EQUITY SCANNER NOT READY", html)
        self.assertIn('<option value="candidate_34" selected>', html)
        self.assertIn("UI Poll: 5s", html)

        # Verify inline script syntax with node --check
        import re
        scripts = re.findall(r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
        self.assertGreater(len(scripts), 0)
        with tempfile.TemporaryDirectory() as tmp:
            js_file = Path(tmp) / "inline_check.mjs"
            js_file.write_text(scripts[-1], encoding="utf-8")
            chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
            self.assertEqual(chk.returncode, 0, f"Frontend inline JS syntax error:\n{chk.stderr}")

    def test_05_angel_one_get_all_stocks_concurrent_candle_warm_up(self):
        import time
        from backend.app.data.angel_one import AngelOneSmartAPIProvider

        p = AngelOneSmartAPIProvider(
            api_key="k",
            client_code="c",
            password="p",
            totp_secret="JBSWY3DPEHPK3PXP",
        )
        p.is_authenticated = True
        p.jwt_token = "jwt"
        p.cached_quotes = {
            "RELIANCE": {"ltp": 1250.0, "tradeVolume": 100000, "percentChange": 1.2},
        }
        p.last_fetch_time = time.time() + 60.0
        sample_candles = [
            {
                "timestamp": "2026-12-23T09:15:00+05:30",
                "open": 1230.0,
                "high": 1255.0,
                "low": 1225.0,
                "close": 1250.0,
                "volume": 100000,
                "is_closed": True,
            }
        ]
        with patch.object(p, "fetch_historical_candles", return_value=sample_candles):
            stocks = p.get_all_stocks(_allow_reconnect=False)
        self.assertEqual(len(stocks), 1)
        self.assertEqual(stocks[0]["symbol"], "RELIANCE")
        self.assertEqual(len(stocks[0]["candles"]), 2)


if __name__ == "__main__":
    unittest.main()
