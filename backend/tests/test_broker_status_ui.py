"""Focused contract and safety tests for the Multi-Broker Status UI (Lesson 11.6.4)."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

from backend.app.runtime.frontend_server import FrontendStaticHandler
from backend.tests.test_frontend_static_assets import _dispatch_frontend

REPO_ROOT = Path(__file__).resolve().parents[2]
INDEX_HTML = REPO_ROOT / "frontend" / "index.html"
BROKER_STATUS_JS = REPO_ROOT / "frontend" / "assets" / "features" / "broker_status.js"


class TestBrokerStatusUI(unittest.TestCase):
    def test_01_index_html_wires_multi_broker_workspace_and_module(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        for required_id in (
            'id="tab-brokers"',
            'id="panel-brokers"',
            'id="brokersOrderExecBadge"',
            'id="brokersLastRefreshed"',
            'id="brokersRefreshBtn"',
            'id="brokersStatusBanner"',
            'id="brokersCardsGrid"',
            "from '/assets/features/broker_status.js'",
            "brokerStatusController.loadBrokersStatus()",
        ):
            self.assertIn(required_id, html)

        # Ensure no credential input fields or order-placement controls exist in #panel-brokers
        panel_match = re.search(r'<section id="panel-brokers"[\s\S]*?</section>', html)
        self.assertIsNotNone(panel_match)
        panel_html = panel_match.group(0)
        input_tags = re.findall(r"<input\b[^>]*>", panel_html, flags=re.I)
        self.assertTrue(
            all('id="brokersSubSymbolInput"' in tag for tag in input_tags),
            f"Unexpected <input> in #panel-brokers: {input_tags}",
        )
        self.assertNotIn('type="password"', panel_html.lower())
        self.assertNotIn("Place Order", panel_html)
        self.assertIn("Order Execution: DISABLED (Read-Only)", panel_html)

    def test_02_broker_status_module_uses_apiFetch_and_preserves_safety_contracts(self) -> None:
        js = BROKER_STATUS_JS.read_text(encoding="utf-8")
        self.assertIn("import { apiFetch } from '/assets/core/api.js';", js)
        self.assertIn("apiFetch('/api/brokers/status')", js)
        # Must not call raw fetch() directly
        self.assertIsNone(re.search(r"(?<![a-zA-Z0-9_])fetch\(", js))

        # Separate Authentication vs Data Connection functions & states
        self.assertIn("function deriveAuthBadge", js)
        self.assertIn("function deriveDataBadge", js)
        for state_name in (
            "NOT_CONFIGURED",
            "AUTH_REQUIRED",
            "AUTHENTICATED",
            "CONNECTED",
            "DISCONNECTED",
            "UNAVAILABLE",
            "UNKNOWN",
            "ERROR",
            "SUPPORTED",
            "UNSUPPORTED",
            "NOT_VERIFIED",
        ):
            self.assertIn(state_name, js)

        # NOT_CONFIGURED / NOT_VERIFIED must never use green emerald styling
        self.assertNotRegex(js, r"NOT_CONFIGURED.*emerald|NOT_VERIFIED.*emerald")

        # Stale-response protection, failed-refresh preservation, and 404/501 old-backend message
        self.assertIn("requestSeq", js)
        self.assertIn("lastSuccessPayload", js)
        self.assertIn("res.status === 404 || res.status === 501", js)
        self.assertIn("Approve a controlled backend restart", js)

    def test_03_frontend_server_serves_broker_status_js_with_csp_intact(self) -> None:
        st_root, _, hdrs_root = _dispatch_frontend(FrontendStaticHandler, "/")
        self.assertEqual(st_root, 200)
        csp = hdrs_root.get("content-security-policy", "")
        self.assertIn("script-src 'self' 'nonce-", csp)

        st_js, body_js, hdrs_js = _dispatch_frontend(FrontendStaticHandler, "/assets/features/broker_status.js")
        self.assertEqual(st_js, 200)
        self.assertEqual(hdrs_js.get("content-type"), "application/javascript; charset=utf-8")
        self.assertIn(b"createBrokerStatusController", body_js)


if __name__ == "__main__":
    unittest.main()
