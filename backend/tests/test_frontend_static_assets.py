"""Focused security and allowlist tests for FrontendStaticHandler ES module asset serving."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from typing import Dict, Optional, Tuple

from backend.app.runtime.frontend_server import FrontendStaticHandler


def _dispatch_frontend(
    handler_cls: type[FrontendStaticHandler],
    path: str,
    *,
    client_ip: str = "127.0.0.1",
    host: str = "127.0.0.1:8080",
    origin: Optional[str] = None,
) -> Tuple[int, bytes, Dict[str, str]]:
    headers = {"Host": host}
    if origin is not None:
        headers["Origin"] = origin

    raw_req = f"GET {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
    rfile = io.BytesIO(raw_req.encode("utf-8"))
    wfile = io.BytesIO()

    class _MockSocket:
        def makefile(self, mode: str, *args, **kwargs):
            return rfile if "r" in mode else wfile

        def sendall(self, data: bytes) -> None:
            wfile.write(data)

        def setsockopt(self, *args, **kwargs) -> None:
            pass

        def close(self) -> None:
            pass

    handler_cls(_MockSocket(), (client_ip, 54321), None)
    raw_resp = wfile.getvalue()
    head, _, body = raw_resp.partition(b"\r\n\r\n")
    lines = head.decode("utf-8", errors="replace").split("\r\n")
    status_code = int(lines[0].split(" ", 2)[1])
    resp_headers: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()
    return status_code, body, resp_headers


class TestFrontendStaticAssets(unittest.TestCase):
    def test_01_allowlisted_api_module_served_with_js_mime_and_security_headers(self) -> None:
        st, body, hdrs = _dispatch_frontend(FrontendStaticHandler, "/assets/core/api.js")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("content-type"), "application/javascript; charset=utf-8")
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertEqual(hdrs.get("cross-origin-resource-policy"), "same-origin")
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        text = body.decode("utf-8")
        self.assertIn("export function resolveApiCandidates", text)
        self.assertIn("export async function apiFetch", text)

        st_bs, body_bs, hdrs_bs = _dispatch_frontend(FrontendStaticHandler, "/assets/features/broker_status.js")
        self.assertEqual(st_bs, 200)
        self.assertEqual(hdrs_bs.get("content-type"), "application/javascript; charset=utf-8")
        self.assertEqual(hdrs_bs.get("x-content-type-options"), "nosniff")
        bs_text = body_bs.decode("utf-8")
        self.assertIn("createBrokerStatusController", bs_text)
        self.assertIn("apiFetch('/api/brokers/status')", bs_text)

    def test_02_disallowed_and_traversal_paths_rejected(self) -> None:
        bad_paths = [
            "/assets/core/missing.js",
            "/assets/index.html",
            "/assets/../index.html",
            "/assets/core/../../backend/app/main.py",
            "/assets/%2e%2e/%2e%2e/.env",
            "/assets/core/%2e%2e/api.js",
            "/assets\\core\\api.js",
            "/assets//core/api.js",
            "/backend/app/main.py",
            "/.env",
            "/runtime_state/personal_watchlist.json",
        ]
        for bad in bad_paths:
            st, _, _ = _dispatch_frontend(FrontendStaticHandler, bad)
            self.assertEqual(st, 404, f"Expected 404 for {bad}, got {st}")

    def test_03_missing_allowlisted_asset_returns_404(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            idx = root / "index.html"
            idx.write_text("<html><script nonce='__CSP_NONCE__'></script></html>", encoding="utf-8")

            class _TmpFrontend(FrontendStaticHandler):
                index_path = idx

            st, _, _ = _dispatch_frontend(_TmpFrontend, "/assets/core/api.js")
            self.assertEqual(st, 404)

    def test_04_symlink_escaping_assets_dir_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            idx = root / "index.html"
            idx.write_text("<html></html>", encoding="utf-8")
            secret = root / "secret.txt"
            secret.write_text("TOP_SECRET", encoding="utf-8")
            core_dir = root / "assets" / "core"
            core_dir.mkdir(parents=True, exist_ok=True)
            os.symlink(secret, core_dir / "api.js")

            class _SymlinkFrontend(FrontendStaticHandler):
                index_path = idx

            st, body, _ = _dispatch_frontend(_SymlinkFrontend, "/assets/core/api.js")
            self.assertEqual(st, 404)
            self.assertNotIn(b"TOP_SECRET", body)

    def test_05_root_health_and_security_guards_preserved(self) -> None:
        st_root, html_bytes, hdrs_root = _dispatch_frontend(FrontendStaticHandler, "/")
        self.assertEqual(st_root, 200)
        csp = hdrs_root.get("content-security-policy", "")
        self.assertIn("script-src 'self' 'nonce-", csp)
        self.assertNotIn("'unsafe-inline'", csp.split("style-src")[0])
        self.assertIn(b'/assets/core/api.js', html_bytes)

        st_health, _, _ = _dispatch_frontend(FrontendStaticHandler, "/frontend-health")
        self.assertEqual(st_health, 200)

        st_bad_host, _, _ = _dispatch_frontend(FrontendStaticHandler, "/assets/core/api.js", host="evil.attacker.com")
        self.assertEqual(st_bad_host, 403)

        st_bad_ip, _, _ = _dispatch_frontend(FrontendStaticHandler, "/assets/core/api.js", client_ip="203.0.113.10")
        self.assertEqual(st_bad_ip, 403)

    def test_06_react_app_and_hashed_assets_coexist_with_legacy(self) -> None:
        st_root, body_root, hdrs_root = _dispatch_frontend(FrontendStaticHandler, "/")
        self.assertEqual(st_root, 200)
        self.assertEqual(hdrs_root.get("cache-control"), "no-store")
        self.assertIn("TradeLens AI", body_root.decode("utf-8"))

        st_idx, _, _ = _dispatch_frontend(FrontendStaticHandler, "/index.html")
        self.assertEqual(st_idx, 200)

        for route in ("/app", "/app/"):
            st_app, body_app, hdrs_app = _dispatch_frontend(FrontendStaticHandler, route)
            self.assertEqual(st_app, 200)
            self.assertEqual(hdrs_app.get("cache-control"), "no-store")
            csp = hdrs_app.get("content-security-policy", "")
            self.assertIn("default-src 'self'", csp)
            self.assertNotIn("'unsafe-inline'", csp.split("style-src")[0])
            self.assertIn("/app/assets/", body_app.decode("utf-8"))

        dist_assets = Path(__file__).resolve().parents[2] / "frontend" / "dist" / "assets"
        js_files = list(dist_assets.glob("app-*.js"))
        css_files = list(dist_assets.glob("app-*.css"))
        self.assertTrue(js_files, "Expected built hashed JS asset in frontend/dist/assets")
        self.assertTrue(css_files, "Expected built hashed CSS asset in frontend/dist/assets")

        st_js, _, hdrs_js = _dispatch_frontend(FrontendStaticHandler, f"/app/assets/{js_files[0].name}")
        self.assertEqual(st_js, 200)
        self.assertEqual(hdrs_js.get("content-type"), "application/javascript; charset=utf-8")
        self.assertEqual(hdrs_js.get("cache-control"), "public, max-age=31536000, immutable")
        self.assertEqual(hdrs_js.get("x-content-type-options"), "nosniff")

        st_css, _, hdrs_css = _dispatch_frontend(FrontendStaticHandler, f"/app/assets/{css_files[0].name}")
        self.assertEqual(st_css, 200)
        self.assertEqual(hdrs_css.get("content-type"), "text/css; charset=utf-8")
        self.assertEqual(hdrs_css.get("cache-control"), "public, max-age=31536000, immutable")

    def test_07_react_app_path_traversal_and_api_isolation(self) -> None:
        bad_paths = [
            "/app/assets/unhashed.js",
            "/app/assets/missing-deadbeef.js",
            "/app/assets/../app.html",
            "/app/assets/%2e%2e/app.html",
            "/app/assets/sub/app-deadbeef.js",
            "/api/health",
        ]
        for bad in bad_paths:
            st, _, _ = _dispatch_frontend(FrontendStaticHandler, bad)
            self.assertEqual(st, 404, f"Expected 404 for {bad}, got {st}")


if __name__ == "__main__":
    unittest.main()
