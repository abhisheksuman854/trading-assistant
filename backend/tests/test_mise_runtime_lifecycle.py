"""Tests for safe Mise runtime lifecycle automation (Lesson 11.6.11)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import tempfile
import tomllib
import unittest

from backend.app.runtime.lifecycle import (
    EXPECTED_REPO_ROOT,
    ProcessInfo,
    REQUIRED_RUNTIME_FILES,
    classify_process,
    run_preflight,
    run_start,
    run_status,
    run_stop,
    run_verify,
)


def _create_fake_repo(root: Path, *, omit_file: str | None = None, create_venv: bool = True) -> None:
    for rel in REQUIRED_RUNTIME_FILES:
        if rel == omit_file:
            continue
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("// stub\n", encoding="utf-8")
    if create_venv:
        py = root / "backend" / ".venv" / "bin" / "python3.12"
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(py, 0o755)


class TestMiseRuntimeLifecycle(unittest.TestCase):
    def test_01_wrong_repository_root_rejected_by_preflight_and_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            actual = Path(tmp1)
            expected = Path(tmp2)
            _create_fake_repo(actual)
            _create_fake_repo(expected)

            spawned: list[list[str]] = []
            res = run_start(
                repo_root=actual,
                expected_repo_root=expected,
                port_inspector=lambda ports: {p: [] for p in ports},
                git_status_runner=lambda r: (0, ""),
                spawner=lambda cmd, cwd, env: spawned.append(cmd) or 999,
            )
            self.assertFalse(res["started"])
            self.assertEqual(res["status"], "REFUSED_UNSAFE_PREFLIGHT")
            self.assertEqual(res["preflight"]["checkout_status"], "WRONG_CHECKOUT")
            self.assertFalse(res["order_execution_enabled"])
            self.assertEqual(spawned, [])

    def test_02_missing_frontend_assets_and_venv_fail_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_fake_repo(root, omit_file="frontend/assets/features/broker_status.js")
            pre = run_preflight(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {p: [] for p in ports},
                git_status_runner=lambda r: (0, ""),
            )
            self.assertFalse(pre["ok"])
            self.assertFalse(pre["safe_to_start"])
            self.assertIn("frontend/assets/features/broker_status.js", pre["missing_files"])

    def test_03_process_from_other_checkout_and_trash_classified_and_never_killed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_fake_repo(root)

            trashed_proc = ProcessInfo(
                pid=4101,
                ppid=1,
                command="python3.12 -m backend.app.runtime.cli supervise",
                cwd="/Users/abhisheksuman/.Trash/trading-assistant",
            )
            other_proc = ProcessInfo(
                pid=4102,
                ppid=1,
                command="python3.12 -m backend.app.main",
                cwd="/Users/abhisheksuman/Documents/GitHub/tradelens-ai",
            )
            self.assertEqual(classify_process(trashed_proc, root), "WRONG_CHECKOUT")
            self.assertEqual(classify_process(other_proc, root), "WRONG_CHECKOUT")

            proc_map = {4101: trashed_proc, 4102: other_proc}
            pre = run_preflight(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {8000: [4102], 8080: [4101]},
                process_inspector=lambda pid: proc_map.get(pid),
                git_status_runner=lambda r: (0, ""),
            )
            self.assertFalse(pre["ok"])
            self.assertFalse(pre["safe_to_start"])
            self.assertTrue(any("WRONG_CHECKOUT_PROCESS" in i for i in pre["issues"]))

            signals_sent: list[tuple[int, int]] = []
            stop_res = run_stop(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {8000: [4102], 8080: [4101]},
                process_inspector=lambda pid: proc_map.get(pid),
                pid_alive=lambda pid: True,
                send_signal=lambda pid, sig: signals_sent.append((pid, sig)),
            )
            self.assertEqual(signals_sent, [])
            self.assertEqual(stop_res["status"], "NO_OWNED_PROCESSES_RUNNING")
            self.assertEqual(len(stop_res["skipped_foreign_or_unrelated"]), 2)

    def test_04_port_occupied_by_unrelated_service_refuses_start_and_never_kills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_fake_repo(root)

            unrelated = ProcessInfo(pid=5555, ppid=1, command="/usr/bin/python3 -m http.server 8080", cwd="/tmp")
            self.assertEqual(classify_process(unrelated, root), "UNRELATED_PROCESS")

            start_res = run_start(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {8000: [], 8080: [5555]},
                process_inspector=lambda pid: unrelated if pid == 5555 else None,
                git_status_runner=lambda r: (0, ""),
                spawner=lambda cmd, cwd, env: 9999,
            )
            self.assertFalse(start_res["started"])
            self.assertEqual(start_res["status"], "REFUSED_UNSAFE_PREFLIGHT")

            signals_sent: list[tuple[int, int]] = []
            stop_res = run_stop(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {8000: [], 8080: [5555]},
                process_inspector=lambda pid: unrelated if pid == 5555 else None,
                pid_alive=lambda pid: True,
                send_signal=lambda pid, sig: signals_sent.append((pid, sig)),
            )
            self.assertEqual(signals_sent, [])
            self.assertEqual(len(stop_res["skipped_foreign_or_unrelated"]), 1)

    def test_05_safe_start_owned_verify_status_and_graceful_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_fake_repo(root)

            # 1. Clean start when ports are free
            spawned: list[tuple[list[str], Path, dict[str, str]]] = []
            start_res = run_start(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {p: [] for p in ports},
                git_status_runner=lambda r: (0, ""),
                spawner=lambda cmd, cwd, env: spawned.append((cmd, cwd, env)) or 7001,
                base_environ={"PATH": "/usr/bin"},
            )
            self.assertTrue(start_res["started"])
            self.assertEqual(start_res["supervisor_pid"], 7001)
            self.assertFalse(start_res["auto_broker_auth"])
            self.assertFalse(start_res["browser_opened"])
            self.assertFalse(start_res["order_execution_enabled"])
            self.assertEqual(spawned[0][1], root.resolve())
            self.assertIn(str(root.resolve()), spawned[0][2]["PYTHONPATH"])

            # Non-loopback bind refused
            bad_bind = run_start(repo_root=root, expected_repo_root=root, bind_host="0.0.0.0")
            self.assertFalse(bad_bind["started"])
            self.assertEqual(bad_bind["status"], "REFUSED_NON_LOOPBACK")

            # 2. Owned processes -> verify PASS, status sanitized, graceful SIGTERM stop
            (root / "runtime_state").mkdir(parents=True, exist_ok=True)
            (root / "runtime_state" / "supervisor.pid").write_text(json.dumps({"pid": 7001}), encoding="utf-8")
            owned_procs = {
                7001: ProcessInfo(pid=7001, ppid=1, command="python3.12 -m backend.app.runtime.cli supervise", cwd=str(root)),
                7002: ProcessInfo(pid=7002, ppid=7001, command="python3.12 -m backend.app.runtime.cli serve-backend --secret-token=abc", cwd=str(root)),
                7003: ProcessInfo(pid=7003, ppid=7001, command="python3.12 -m backend.app.runtime.cli serve-frontend", cwd=str(root)),
            }

            def fake_http(url: str, timeout: float):
                if url.endswith("/api/health"):
                    return 200, {"content-type": "application/json"}, json.dumps({"order_execution_enabled": False}).encode()
                if url.endswith("/frontend-health"):
                    return 200, {"content-type": "application/json"}, json.dumps({"ok": True}).encode()
                if url.endswith("/api/brokers/status"):
                    return 200, {"content-type": "application/json"}, json.dumps(
                        {
                            "order_execution_enabled": False,
                            "providers": [{"provider_id": "groww", "connection_state": "AUTH_REQUIRED", "authenticated": False}],
                            "api_secret": "should-never-appear",
                        }
                    ).encode()
                if url.endswith("/"):
                    return 200, {"content-type": "text/html"}, b"<!DOCTYPE html><html></html>"
                if url.endswith(".js"):
                    return 200, {"content-type": "application/javascript"}, b"export const x = 1;"
                raise AssertionError(f"Unexpected URL {url}")

            ver = run_verify(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {8000: [7002], 8080: [7003]},
                process_inspector=lambda pid: owned_procs.get(pid),
                pid_alive=lambda pid: pid in owned_procs,
                http_get=fake_http,
            )
            self.assertTrue(ver["ok"])
            self.assertTrue(all(c["status"] == "PASS" for c in ver["checks"]))

            # Verify fails when HTTP 200 comes from WRONG_CHECKOUT process
            wrong_procs = {
                8002: ProcessInfo(pid=8002, ppid=1, command="python3.12 -m backend.app.runtime.cli serve-backend", cwd="/tmp/other"),
                8003: ProcessInfo(pid=8003, ppid=1, command="python3.12 -m backend.app.runtime.cli serve-frontend", cwd="/tmp/other"),
            }
            ver_wrong = run_verify(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {8000: [8002], 8080: [8003]},
                process_inspector=lambda pid: wrong_procs.get(pid),
                pid_alive=lambda pid: True,
                http_get=fake_http,
            )
            self.assertFalse(ver_wrong["ok"])
            self.assertEqual(ver_wrong["checks"][0]["status"], "FAIL")
            self.assertTrue(any(c["status"] == "UNVERIFIED" for c in ver_wrong["checks"]))

            # Status redacts secrets and keeps order_execution_enabled=False
            st = run_status(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {8000: [7002], 8080: [7003]},
                process_inspector=lambda pid: owned_procs.get(pid),
                pid_alive=lambda pid: pid in owned_procs,
                http_get=fake_http,
            )
            self.assertFalse(st["order_execution_enabled"])
            self.assertNotIn("should-never-appear", json.dumps(st))

            # Graceful stop sends SIGTERM only to owned supervisor (7001), never SIGKILL
            alive = {7001, 7002, 7003}
            sigs: list[tuple[int, int]] = []

            def fake_sig(pid: int, sig: int) -> None:
                sigs.append((pid, sig))
                if pid == 7001 and sig == signal.SIGTERM:
                    alive.clear()

            stop_ok = run_stop(
                repo_root=root,
                expected_repo_root=root,
                port_inspector=lambda ports: {8000: [7002] if 7002 in alive else [], 8080: [7003] if 7003 in alive else []},
                process_inspector=lambda pid: owned_procs.get(pid),
                pid_alive=lambda pid: pid in alive,
                send_signal=fake_sig,
            )
            self.assertTrue(stop_ok["stopped"])
            self.assertEqual(sigs, [(7001, signal.SIGTERM)])

    def test_06_mise_toml_tasks_present_and_no_auto_broker_auth(self) -> None:
        mise_path = EXPECTED_REPO_ROOT / "mise.toml"
        data = tomllib.loads(mise_path.read_text(encoding="utf-8"))
        tasks = data["tasks"]
        for required_task in (
            "tradelens-runtime-preflight",
            "tradelens-runtime-start",
            "tradelens-runtime-status",
            "tradelens-runtime-verify",
            "tradelens-runtime-stop",
            "tradelens-setup",
            "tradelens-full-start",
            "tradelens-health",
            "tradelens-status",
            "tradelens-stop",
        ):
            self.assertIn(required_task, tasks)

        # No automatic broker authentication in any startup task
        self.assertNotIn("/api/broker/authenticate", tasks["tradelens-full-start"]["run"])
        self.assertNotIn("/api/brokers/groww/authenticate", tasks["tradelens-full-start"]["run"])
        self.assertNotIn("pkill", mise_path.read_text(encoding="utf-8"))
        self.assertNotIn("killall", mise_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
