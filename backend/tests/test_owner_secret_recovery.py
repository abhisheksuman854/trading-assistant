"""Tests for Lesson 11.6.26: Safe Home Mac Owner Secret Recovery (local console only)."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from backend.app.main import TradeLensAppRuntime, make_api_handler
from backend.app.runtime.cli import cmd_recover_owner
from backend.app.runtime.security import (
    OWNER_SECRET_RECOVERY_PHRASE,
    DeviceKeyCrypto,
    RemoteAccessManager,
)


class _DummyProvider:
    api_key = "test-key"
    client_code = "TEST"
    password = "pwd"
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


class TestOwnerSecretRecovery(unittest.TestCase):
    def _new_manager(self, tmp: str, *, with_hmac: bool = False) -> RemoteAccessManager:
        state_path = Path(tmp) / "remote_auth.json"
        kwargs = {
            "state_path": state_path,
            "allowed_vpn_cidrs": ["100.64.0.0/10"],
            "allowed_peer_ips": ["100.64.0.25"],
        }
        if with_hmac:
            kwargs["state_hmac_secret"] = "hmac-test-secret-at-least-32-chars-long"
            kwargs["require_state_hmac"] = True
        return RemoteAccessManager(**kwargs)

    def test_01_recover_replaces_existing_hash_preserves_devices_and_permissions(self) -> None:
        old_secret = "OldOwnerSecret!2026"
        new_secret = "NewOwnerSecret#2027"
        with tempfile.TemporaryDirectory() as tmp:
            mgr = self._new_manager(tmp, with_hmac=True)
            mgr.configure_owner_secret(old_secret)
            _, pub_pem = DeviceKeyCrypto.generate_keypair()
            mgr.register_device(
                device_id="office-mac-1",
                device_name="Office Mac",
                public_key_pem=pub_pem,
                owner_secret=old_secret,
                approve=True,
                allowed_ips=["100.64.0.25"],
            )
            old_state_bytes = mgr.state_path.read_bytes()
            old_fp = mgr.devices["office-mac-1"].public_key_fingerprint

            # Wrong confirmation phrase must fail without modifying disk state
            with self.assertRaises(PermissionError):
                mgr.recover_owner_secret(new_secret, confirm_phrase="WRONG PHRASE")
            self.assertEqual(mgr.state_path.read_bytes(), old_state_bytes)
            self.assertTrue(mgr.verify_owner_secret(old_secret))

            # Weak secret must fail without modifying disk state
            with self.assertRaises(ValueError):
                mgr.recover_owner_secret("short1", confirm_phrase=OWNER_SECRET_RECOVERY_PHRASE)
            self.assertEqual(mgr.state_path.read_bytes(), old_state_bytes)

            # Valid recovery succeeds, invalidates old secret, preserves device & 0o600 mode
            res = mgr.recover_owner_secret(new_secret, confirm_phrase=OWNER_SECRET_RECOVERY_PHRASE)
            self.assertEqual(res["status"], "OWNER_SECRET_RECOVERED")
            self.assertTrue(res["previous_owner_hash_replaced"])
            self.assertTrue(res["old_owner_secret_invalidated"])
            self.assertEqual(res["preserved_devices_count"], 1)
            self.assertFalse(res["stored_plaintext_in_env"])
            self.assertFalse(res["order_execution_enabled"])

            raw_res = json.dumps(res)
            self.assertNotIn(old_secret, raw_res)
            self.assertNotIn(new_secret, raw_res)

            mode = stat.S_IMODE(mgr.state_path.stat().st_mode)
            self.assertEqual(mode, 0o600)

            # Reload from disk (verifies HMAC integrity and atomic persistence)
            mgr2 = self._new_manager(tmp, with_hmac=True)
            self.assertFalse(mgr2.verify_owner_secret(old_secret))
            self.assertTrue(mgr2.verify_owner_secret(new_secret))
            self.assertIn("office-mac-1", mgr2.devices)
            self.assertEqual(mgr2.devices["office-mac-1"].public_key_fingerprint, old_fp)
            self.assertEqual(mgr2.devices["office-mac-1"].allowed_ips, ["100.64.0.25"])

    def test_02_cli_recover_owner_requires_tty_and_double_prompt_without_leaking(self) -> None:
        old_secret = "ExistingCliSecret!2026"
        new_secret = "RecoveredCliSecret#2027"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            mgr = RemoteAccessManager(state_path=state_dir / "remote_auth.json")
            mgr.configure_owner_secret(old_secret)
            args = argparse.Namespace(state_dir=str(state_dir), remote_access=False)

            # Non-TTY must fail closed
            with patch("backend.app.runtime.cli._open_remote_manager", return_value=mgr), patch(
                "sys.stdin.isatty", return_value=False
            ):
                with self.assertRaises(PermissionError):
                    cmd_recover_owner(args)
            self.assertTrue(mgr.verify_owner_secret(old_secret))

            # Mismatched double-prompt must fail without changing secret
            with patch("backend.app.runtime.cli._open_remote_manager", return_value=mgr), patch(
                "sys.stdin.isatty", return_value=True
            ), patch("builtins.input", return_value=OWNER_SECRET_RECOVERY_PHRASE), patch(
                "getpass.getpass", side_effect=[new_secret, "DifferentSecret#2027"]
            ):
                with self.assertRaises(ValueError):
                    cmd_recover_owner(args)
            self.assertTrue(mgr.verify_owner_secret(old_secret))

            # Matching confirmation + double-prompt succeeds with zero secret leakage
            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with patch("backend.app.runtime.cli._open_remote_manager", return_value=mgr), patch(
                "sys.stdin.isatty", return_value=True
            ), patch("builtins.input", return_value=OWNER_SECRET_RECOVERY_PHRASE), patch(
                "getpass.getpass", side_effect=[new_secret, new_secret]
            ), contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                rc = cmd_recover_owner(args)

            self.assertEqual(rc, 0)
            stdout = out_buf.getvalue()
            stderr = err_buf.getvalue()
            self.assertNotIn(old_secret, stdout + stderr)
            self.assertNotIn(new_secret, stdout + stderr)
            parsed = json.loads(stdout)
            self.assertEqual(parsed["status"], "OWNER_SECRET_RECOVERED")
            self.assertFalse(parsed["order_execution_enabled"])
            self.assertFalse(mgr.verify_owner_secret(old_secret))
            self.assertTrue(mgr.verify_owner_secret(new_secret))

    def test_03_backend_rejects_old_accepts_new_and_no_http_reset_route(self) -> None:
        old_secret = "BackendOldSecret!2026"
        new_secret = "BackendNewSecret#2027"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            rt = TradeLensAppRuntime(
                environ={"TRADELENS_RUNTIME_STATE_DIR": str(state_dir), "TRADELENS_PUBLIC_EOD_DISABLE": "1"},
                state_dir=state_dir,
                provider=_DummyProvider(),
                stage_b_progress_path=Path(tmp) / "stage_b_progress.json",
            )
            rt.remote_access.configure_owner_secret(old_secret)
            h = make_api_handler(rt)

            def _send(method: str, path: str, body: dict | None = None, owner_secret: str | None = None):
                data = json.dumps(body).encode("utf-8") if body is not None else b""
                hdr_extra = f"X-TradeLens-Owner-Secret: {owner_secret}\r\n" if owner_secret is not None else ""
                raw = (
                    f"{method} {path} HTTP/1.1\r\n"
                    "Host: 127.0.0.1:8000\r\n"
                    "Content-Type: application/json\r\n"
                    f"{hdr_extra}"
                    f"Content-Length: {len(data)}\r\n\r\n"
                ).encode("utf-8") + data
                rf = io.BytesIO(raw)
                wf = io.BytesIO()
                class _S:
                    def makefile(self, m, *a, **k): return rf if "r" in m else wf
                    def sendall(self, d): wf.write(d)
                    def setsockopt(self, *a, **k): pass
                    def close(self): pass
                h(_S(), ("127.0.0.1", 51000), None)
                head, _, payload = wf.getvalue().partition(b"\r\n\r\n")
                code = int(head.decode("utf-8", errors="replace").split("\r\n")[0].split(" ", 2)[1])
                return code, json.loads(payload.decode("utf-8")) if payload else {}

            # Recover on disk; running runtime picks it up via _sync_state_from_disk_if_changed
            mgr_disk = RemoteAccessManager(state_path=state_dir / "remote_auth.json")
            mgr_disk.recover_owner_secret(new_secret, confirm_phrase=OWNER_SECRET_RECOVERY_PHRASE)

            with patch.object(rt.ws_feed, "start"):
                st_old, b_old = _send("POST", "/api/broker/authenticate", {"verify_fresh_tick": False}, old_secret)
                self.assertEqual(st_old, 401)
                self.assertEqual(b_old.get("reason_code"), "OWNER_AUTH_REQUIRED")

                st_new, b_new = _send("POST", "/api/broker/authenticate", {"verify_fresh_tick": False}, new_secret)
                self.assertEqual(st_new, 200)
                self.assertFalse(b_new["order_execution_enabled"])

            # Verify no HTTP reset endpoint exists
            for bad_ep in ("/api/owner/recover", "/api/remote/recover-owner", "/api/owner/reset"):
                st_ep, _ = _send("POST", bad_ep, {"confirm": OWNER_SECRET_RECOVERY_PHRASE})
                self.assertIn(st_ep, (403, 404))


if __name__ == "__main__":
    unittest.main()
