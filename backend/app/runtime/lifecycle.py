"""Safe TradeLens runtime lifecycle inspection, startup, verification, and shutdown."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
import urllib.error
import urllib.request

from backend.app.runtime.security import redact_payload, redact_runtime_text

EXPECTED_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_BACKEND_PORT = 8000
DEFAULT_FRONTEND_PORT = 8080

REQUIRED_RUNTIME_FILES: Tuple[str, ...] = (
    "backend/app/main.py",
    "backend/app/runtime/cli.py",
    "backend/app/runtime/supervisor.py",
    "backend/app/runtime/frontend_server.py",
    "frontend/index.html",
    "frontend/assets/core/api.js",
    "frontend/assets/core/ux_mode.js",
    "frontend/assets/features/broker_status.js",
    "frontend/assets/features/stock_research.js",
)


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: int
    command: str
    cwd: Optional[str]
    listening_ports: Tuple[int, ...] = ()


HttpRequester = Callable[[str, float], Tuple[int, Dict[str, str], bytes]]
PortInspector = Callable[[Sequence[int]], Dict[int, List[int]]]
ProcessInspector = Callable[[int], Optional[ProcessInfo]]
GitStatusRunner = Callable[[Path], Tuple[int, str]]
PidAliveChecker = Callable[[int], bool]
SignalSender = Callable[[int, int], None]
Spawner = Callable[[List[str], Path, Dict[str, str]], int]


def _default_http_get(url: str, timeout: float = 5.0) -> Tuple[int, Dict[str, str], bytes]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), hdrs, resp.read()
    except urllib.error.HTTPError as err:
        hdrs = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
        return int(err.code), hdrs, err.read() if err.fp else b""


def _default_find_listening_pids(ports: Sequence[int]) -> Dict[int, List[int]]:
    result: Dict[int, List[int]] = {int(p): [] for p in ports}
    for port in ports:
        try:
            proc = subprocess.run(
                ["lsof", "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-Fp"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            pids: List[int] = []
            for line in proc.stdout.splitlines():
                if line.startswith("p") and line[1:].isdigit():
                    pids.append(int(line[1:]))
            result[int(port)] = sorted(set(pids))
        except Exception:
            result[int(port)] = []
    return result


def _default_inspect_process(pid: int) -> Optional[ProcessInfo]:
    if pid <= 0:
        return None
    try:
        ps_proc = subprocess.run(
            ["ps", "-p", str(pid), "-o", "pid=,ppid=,command="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        line = ps_proc.stdout.strip()
        if not line:
            return None
        parts = line.split(None, 2)
        if len(parts) < 3:
            return None
        parsed_pid = int(parts[0])
        ppid = int(parts[1])
        command = parts[2]
    except Exception:
        return None

    cwd: Optional[str] = None
    try:
        lsof_proc = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        for row in lsof_proc.stdout.splitlines():
            if row.startswith("n"):
                cwd = row[1:].strip() or None
                break
    except Exception:
        cwd = None

    return ProcessInfo(pid=parsed_pid, ppid=ppid, command=command, cwd=cwd)


def _default_git_status(repo_root: Path) -> Tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", "status", "--short"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return int(proc.returncode), proc.stdout.strip()
    except Exception as exc:
        return 1, str(exc)


def _default_is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _default_send_signal(pid: int, sig: int) -> None:
    os.kill(pid, sig)


def _default_spawn(cmd: List[str], cwd: Path, env: Dict[str, str]) -> int:
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return int(proc.pid)


def is_tradelens_command(command: str) -> bool:
    cmd = str(command or "")
    markers = (
        "backend.app.runtime.cli",
        "backend.app.main",
        "backend.app.runtime.frontend_server",
        "backend/app/main.py",
    )
    return any(m in cmd for m in markers)


def classify_process(proc: ProcessInfo, expected_repo_root: Path) -> str:
    """Classify a process as OWNED_TRADELENS, WRONG_CHECKOUT, or UNRELATED_PROCESS."""
    if not is_tradelens_command(proc.command):
        return "UNRELATED_PROCESS"
    if not proc.cwd:
        return "WRONG_CHECKOUT"
    try:
        resolved_cwd = Path(proc.cwd).resolve()
        resolved_expected = expected_repo_root.resolve()
    except Exception:
        return "WRONG_CHECKOUT"
    if ".Trash" in resolved_cwd.parts:
        return "WRONG_CHECKOUT"
    if resolved_cwd == resolved_expected:
        return "OWNED_TRADELENS"
    return "WRONG_CHECKOUT"


def _read_supervisor_pid_file(repo_root: Path) -> Optional[int]:
    pid_path = repo_root / "runtime_state" / "supervisor.pid"
    if not pid_path.exists():
        return None
    try:
        data = json.loads(pid_path.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
        return pid if pid > 0 else None
    except Exception:
        return None


def _collect_processes_and_ports(
    *,
    repo_root: Path,
    expected_repo_root: Path,
    backend_port: int,
    frontend_port: int,
    port_inspector: PortInspector,
    process_inspector: ProcessInspector,
    pid_alive: PidAliveChecker,
) -> Dict[str, Any]:
    port_pids = port_inspector([backend_port, frontend_port])
    all_pids: set[int] = set()
    for pids in port_pids.values():
        all_pids.update(pids)

    sup_pid = _read_supervisor_pid_file(repo_root)
    stale_supervisor_pid: Optional[int] = None
    if sup_pid is not None:
        if pid_alive(sup_pid):
            all_pids.add(sup_pid)
        else:
            stale_supervisor_pid = sup_pid

    classified: List[Dict[str, Any]] = []
    for pid in sorted(all_pids):
        pinfo = process_inspector(pid)
        if pinfo is None:
            continue
        p_ports = sorted(p for p, pids in port_pids.items() if pid in pids)
        cls = classify_process(pinfo, expected_repo_root)
        role = "supervisor" if pid == sup_pid else (
            "backend" if backend_port in p_ports else (
                "frontend" if frontend_port in p_ports else "tradelens_child"
            )
        )
        classified.append(
            {
                "pid": pinfo.pid,
                "ppid": pinfo.ppid,
                "role": role,
                "cwd": pinfo.cwd,
                "listening_ports": p_ports,
                "classification": cls,
                "command": redact_runtime_text(pinfo.command),
            }
        )

    return {
        "port_pids": {str(k): v for k, v in port_pids.items()},
        "supervisor_pid": sup_pid if stale_supervisor_pid is None else None,
        "stale_supervisor_pid": stale_supervisor_pid,
        "processes": classified,
    }


def run_preflight(
    *,
    repo_root: Path,
    expected_repo_root: Path = EXPECTED_REPO_ROOT,
    backend_port: int = DEFAULT_BACKEND_PORT,
    frontend_port: int = DEFAULT_FRONTEND_PORT,
    port_inspector: PortInspector = _default_find_listening_pids,
    process_inspector: ProcessInspector = _default_inspect_process,
    git_status_runner: GitStatusRunner = _default_git_status,
    pid_alive: PidAliveChecker = _default_is_pid_alive,
) -> Dict[str, Any]:
    """Read-only preflight verifying checkout identity, files, venv, Git status, and ports."""
    resolved_root = Path(repo_root).resolve()
    resolved_expected = Path(expected_repo_root).resolve()
    correct_checkout = resolved_root == resolved_expected

    missing_files = [rel for rel in REQUIRED_RUNTIME_FILES if not (resolved_root / rel).is_file()]
    venv_python = resolved_root / "backend" / ".venv" / "bin" / "python3.12"
    venv_ok = venv_python.is_file() and os.access(venv_python, os.X_OK)

    git_rc, git_short = git_status_runner(resolved_root)
    proc_state = _collect_processes_and_ports(
        repo_root=resolved_root,
        expected_repo_root=resolved_expected,
        backend_port=backend_port,
        frontend_port=frontend_port,
        port_inspector=port_inspector,
        process_inspector=process_inspector,
        pid_alive=pid_alive,
    )

    issues: List[str] = []
    if not correct_checkout:
        issues.append(f"WRONG_CHECKOUT: expected '{resolved_expected}', got '{resolved_root}'.")
    if missing_files:
        issues.append(f"MISSING_FILES: {', '.join(missing_files)}")
    if not venv_ok:
        issues.append(f"MISSING_VENV_PYTHON: '{venv_python}' not found or not executable.")
    if proc_state["stale_supervisor_pid"] is not None:
        issues.append(f"STALE_PROCESS: supervisor.pid references dead PID {proc_state['stale_supervisor_pid']}.")

    wrong_checkout_procs = [p for p in proc_state["processes"] if p["classification"] == "WRONG_CHECKOUT"]
    unrelated_procs = [p for p in proc_state["processes"] if p["classification"] == "UNRELATED_PROCESS"]
    owned_procs = [p for p in proc_state["processes"] if p["classification"] == "OWNED_TRADELENS"]

    if wrong_checkout_procs:
        issues.append(
            "WRONG_CHECKOUT_PROCESS: TradeLens process running from another checkout: "
            + ", ".join(f"pid={p['pid']} cwd={p['cwd']}" for p in wrong_checkout_procs)
        )
    if unrelated_procs:
        issues.append(
            "PORT_CONFLICT_UNRELATED: Unrelated process occupying configured port(s): "
            + ", ".join(f"pid={p['pid']} ports={p['listening_ports']}" for p in unrelated_procs)
        )

    safe_to_start = len(issues) == 0 and len(owned_procs) == 0
    return {
        "ok": len(issues) == 0,
        "safe_to_start": safe_to_start,
        "already_running_owned": len(owned_procs) > 0 and len(issues) == 0,
        "checkout_status": "CORRECT_CHECKOUT" if correct_checkout else "WRONG_CHECKOUT",
        "repo_root": str(resolved_root),
        "expected_repo_root": str(resolved_expected),
        "venv_python": str(venv_python),
        "venv_ok": venv_ok,
        "missing_files": missing_files,
        "git_status_ok": git_rc == 0,
        "git_dirty_paths": [ln for ln in git_short.splitlines() if ln.strip()] if git_rc == 0 else [],
        "ports": {"backend": backend_port, "frontend": frontend_port},
        "issues": issues,
        **proc_state,
    }


def run_start(
    *,
    repo_root: Path,
    expected_repo_root: Path = EXPECTED_REPO_ROOT,
    bind_host: str = DEFAULT_BIND_HOST,
    backend_port: int = DEFAULT_BACKEND_PORT,
    frontend_port: int = DEFAULT_FRONTEND_PORT,
    port_inspector: PortInspector = _default_find_listening_pids,
    process_inspector: ProcessInspector = _default_inspect_process,
    git_status_runner: GitStatusRunner = _default_git_status,
    pid_alive: PidAliveChecker = _default_is_pid_alive,
    spawner: Spawner = _default_spawn,
    base_environ: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Start TradeLens supervisor only after passing preflight; never kills unrelated/foreign processes."""
    if bind_host not in {"127.0.0.1", "localhost", "::1"}:
        return {
            "started": False,
            "status": "REFUSED_NON_LOOPBACK",
            "reason": f"Bind host '{bind_host}' refused; runtime start is restricted to loopback.",
            "order_execution_enabled": False,
        }

    pre = run_preflight(
        repo_root=repo_root,
        expected_repo_root=expected_repo_root,
        backend_port=backend_port,
        frontend_port=frontend_port,
        port_inspector=port_inspector,
        process_inspector=process_inspector,
        git_status_runner=git_status_runner,
        pid_alive=pid_alive,
    )
    if pre["already_running_owned"]:
        return {
            "started": False,
            "status": "ALREADY_RUNNING_OWNED",
            "reason": "Owned TradeLens processes are already running on configured ports; no duplicate started.",
            "preflight": pre,
            "order_execution_enabled": False,
        }
    if not pre["safe_to_start"]:
        return {
            "started": False,
            "status": "REFUSED_UNSAFE_PREFLIGHT",
            "reason": "; ".join(pre["issues"]) or "Preflight failed.",
            "preflight": pre,
            "order_execution_enabled": False,
        }

    resolved_root = Path(repo_root).resolve()
    venv_python = resolved_root / "backend" / ".venv" / "bin" / "python3.12"
    cmd = [
        str(venv_python),
        "-m",
        "backend.app.runtime.cli",
        "supervise",
        "--bind-host",
        bind_host,
        "--backend-port",
        str(backend_port),
        "--frontend-port",
        str(frontend_port),
    ]
    env = dict(base_environ if base_environ is not None else os.environ)
    env["PYTHONPATH"] = f"{resolved_root}:{resolved_root / 'backend'}"
    pid = spawner(cmd, resolved_root, env)
    return {
        "started": True,
        "status": "STARTED",
        "supervisor_pid": pid,
        "repo_root": str(resolved_root),
        "bind_host": bind_host,
        "backend_port": backend_port,
        "frontend_port": frontend_port,
        "auto_broker_auth": False,
        "browser_opened": False,
        "order_execution_enabled": False,
    }


def run_status(
    *,
    repo_root: Path,
    expected_repo_root: Path = EXPECTED_REPO_ROOT,
    bind_host: str = DEFAULT_BIND_HOST,
    backend_port: int = DEFAULT_BACKEND_PORT,
    frontend_port: int = DEFAULT_FRONTEND_PORT,
    port_inspector: PortInspector = _default_find_listening_pids,
    process_inspector: ProcessInspector = _default_inspect_process,
    pid_alive: PidAliveChecker = _default_is_pid_alive,
    http_get: HttpRequester = _default_http_get,
) -> Dict[str, Any]:
    """Display runtime PIDs, CWDs, listening ports, health, broker states, and order_execution_enabled."""
    resolved_root = Path(repo_root).resolve()
    proc_state = _collect_processes_and_ports(
        repo_root=resolved_root,
        expected_repo_root=Path(expected_repo_root).resolve(),
        backend_port=backend_port,
        frontend_port=frontend_port,
        port_inspector=port_inspector,
        process_inspector=process_inspector,
        pid_alive=pid_alive,
    )

    def _safe_json_get(url: str) -> Dict[str, Any]:
        try:
            code, _, body = http_get(url, 3.0)
            parsed = json.loads(body.decode("utf-8")) if body else {}
            return {"reachable": True, "http_status": code, "payload": redact_payload(parsed)}
        except Exception:
            return {"reachable": False, "http_status": None, "payload": None}

    be_health = _safe_json_get(f"http://{bind_host}:{backend_port}/api/health")
    fe_health = _safe_json_get(f"http://{bind_host}:{frontend_port}/frontend-health")
    brokers = _safe_json_get(f"http://{bind_host}:{backend_port}/api/brokers/status")

    broker_states: List[Dict[str, Any]] = []
    if isinstance(brokers.get("payload"), dict):
        for p in brokers["payload"].get("providers") or []:
            if isinstance(p, dict):
                broker_states.append(
                    {
                        "provider_id": p.get("provider_id"),
                        "connection_state": p.get("connection_state"),
                        "authenticated": bool(p.get("authenticated", False)),
                        "data_connected": bool(p.get("data_connected", False)),
                    }
                )

    order_exec = False
    if isinstance(be_health.get("payload"), dict) and "order_execution_enabled" in be_health["payload"]:
        order_exec = bool(be_health["payload"]["order_execution_enabled"])

    return redact_payload(
        {
            "repo_root": str(resolved_root),
            "ports": {"backend": backend_port, "frontend": frontend_port},
            "processes": proc_state["processes"],
            "port_pids": proc_state["port_pids"],
            "backend_health": be_health,
            "frontend_health": fe_health,
            "broker_states": broker_states,
            "order_execution_enabled": order_exec,
        }
    )


def run_verify(
    *,
    repo_root: Path,
    expected_repo_root: Path = EXPECTED_REPO_ROOT,
    bind_host: str = DEFAULT_BIND_HOST,
    backend_port: int = DEFAULT_BACKEND_PORT,
    frontend_port: int = DEFAULT_FRONTEND_PORT,
    port_inspector: PortInspector = _default_find_listening_pids,
    process_inspector: ProcessInspector = _default_inspect_process,
    pid_alive: PidAliveChecker = _default_is_pid_alive,
    http_get: HttpRequester = _default_http_get,
) -> Dict[str, Any]:
    """Verify endpoint responses AND confirm the serving processes belong to expected_repo_root."""
    resolved_root = Path(repo_root).resolve()
    resolved_expected = Path(expected_repo_root).resolve()
    proc_state = _collect_processes_and_ports(
        repo_root=resolved_root,
        expected_repo_root=resolved_expected,
        backend_port=backend_port,
        frontend_port=frontend_port,
        port_inspector=port_inspector,
        process_inspector=process_inspector,
        pid_alive=pid_alive,
    )

    be_owned = any(
        backend_port in p["listening_ports"] and p["classification"] == "OWNED_TRADELENS"
        for p in proc_state["processes"]
    )
    fe_owned = any(
        frontend_port in p["listening_ports"] and p["classification"] == "OWNED_TRADELENS"
        for p in proc_state["processes"]
    )
    ownership_ok = be_owned and fe_owned

    checks: List[Dict[str, Any]] = [
        {
            "name": "process_ownership",
            "status": "PASS" if ownership_ok else "FAIL",
            "detail": f"backend_owned={be_owned}, frontend_owned={fe_owned}",
        }
    ]

    targets = [
        ("GET /api/health", f"http://{bind_host}:{backend_port}/api/health", "application/json", "health"),
        ("GET /", f"http://{bind_host}:{frontend_port}/", "text/html", "html"),
        ("GET /frontend-health", f"http://{bind_host}:{frontend_port}/frontend-health", "application/json", "fe_health"),
        ("GET /assets/core/api.js", f"http://{bind_host}:{frontend_port}/assets/core/api.js", "javascript", "js"),
        ("GET /assets/core/ux_mode.js", f"http://{bind_host}:{frontend_port}/assets/core/ux_mode.js", "javascript", "js"),
        ("GET /assets/features/broker_status.js", f"http://{bind_host}:{frontend_port}/assets/features/broker_status.js", "javascript", "js"),
        ("GET /assets/features/stock_research.js", f"http://{bind_host}:{frontend_port}/assets/features/stock_research.js", "javascript", "js"),
        ("GET /api/brokers/status", f"http://{bind_host}:{backend_port}/api/brokers/status", "application/json", "brokers"),
    ]

    for label, url, expected_ct, kind in targets:
        if not ownership_ok:
            checks.append({"name": label, "status": "UNVERIFIED", "detail": "Skipped/unverified because process ownership check failed."})
            continue
        try:
            code, hdrs, body = http_get(url, 5.0)
            ct = hdrs.get("content-type", "")
            ok = code == 200 and expected_ct in ct.lower()
            detail = f"http={code}, content_type={ct}"
            if ok and kind in {"health", "fe_health", "brokers"}:
                data = json.loads(body.decode("utf-8"))
                if kind == "health" and data.get("order_execution_enabled") is not False:
                    ok = False
                    detail += ", order_execution_enabled!=False"
                elif kind == "brokers" and (not isinstance(data.get("providers"), list) or data.get("order_execution_enabled") is not False):
                    ok = False
                    detail += ", invalid brokers payload"
            elif ok and kind == "html" and b"<html" not in body.lower():
                ok = False
                detail += ", missing html root"
            elif ok and kind == "js" and len(body.strip()) == 0:
                ok = False
                detail += ", empty js"
            checks.append({"name": label, "status": "PASS" if ok else "FAIL", "detail": detail})
        except Exception as exc:
            checks.append({"name": label, "status": "FAIL", "detail": redact_runtime_text(str(exc))})

    overall_ok = all(c["status"] == "PASS" for c in checks)
    return {
        "ok": overall_ok,
        "repo_root": str(resolved_root),
        "checks": checks,
        "processes": proc_state["processes"],
    }


def run_stop(
    *,
    repo_root: Path,
    expected_repo_root: Path = EXPECTED_REPO_ROOT,
    backend_port: int = DEFAULT_BACKEND_PORT,
    frontend_port: int = DEFAULT_FRONTEND_PORT,
    timeout_seconds: float = 8.0,
    port_inspector: PortInspector = _default_find_listening_pids,
    process_inspector: ProcessInspector = _default_inspect_process,
    pid_alive: PidAliveChecker = _default_is_pid_alive,
    send_signal: SignalSender = _default_send_signal,
) -> Dict[str, Any]:
    """Gracefully stop only verified OWNED_TRADELENS processes via SIGTERM; never kill unrelated/foreign PIDs."""
    resolved_root = Path(repo_root).resolve()
    resolved_expected = Path(expected_repo_root).resolve()
    proc_state = _collect_processes_and_ports(
        repo_root=resolved_root,
        expected_repo_root=resolved_expected,
        backend_port=backend_port,
        frontend_port=frontend_port,
        port_inspector=port_inspector,
        process_inspector=process_inspector,
        pid_alive=pid_alive,
    )

    owned = [p for p in proc_state["processes"] if p["classification"] == "OWNED_TRADELENS"]
    skipped_foreign = [p for p in proc_state["processes"] if p["classification"] != "OWNED_TRADELENS"]

    if not owned:
        return {
            "stopped": True,
            "status": "NO_OWNED_PROCESSES_RUNNING",
            "terminated_pids": [],
            "skipped_foreign_or_unrelated": skipped_foreign,
            "remaining_port_pids": proc_state["port_pids"],
        }

    # Prefer terminating supervisor first so it stops managed children cleanly.
    supervisors = [p["pid"] for p in owned if p["role"] == "supervisor"]
    targets = supervisors if supervisors else [p["pid"] for p in owned]
    signaled: List[int] = []
    for pid in targets:
        try:
            send_signal(pid, signal.SIGTERM)
            signaled.append(pid)
        except OSError:
            pass

    deadline = time.monotonic() + max(0.2, float(timeout_seconds))
    owned_pids = [p["pid"] for p in owned]
    while time.monotonic() < deadline:
        if not any(pid_alive(pid) for pid in owned_pids):
            break
        time.sleep(0.1)

    still_alive = [pid for pid in owned_pids if pid_alive(pid)]
    remaining_ports = port_inspector([backend_port, frontend_port])
    return {
        "stopped": len(still_alive) == 0,
        "status": "STOPPED_GRACEFULLY" if not still_alive else "STOP_TIMEOUT_STILL_RUNNING",
        "terminated_pids": signaled,
        "still_alive_owned_pids": still_alive,
        "skipped_foreign_or_unrelated": skipped_foreign,
        "remaining_port_pids": {str(k): v for k, v in remaining_ports.items()},
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Safe TradeLens runtime lifecycle tool")
    parser.add_argument("action", choices=("preflight", "start", "status", "verify", "stop"))
    parser.add_argument("--repo-root", default=os.getcwd())
    parser.add_argument("--bind-host", default=DEFAULT_BIND_HOST)
    parser.add_argument("--backend-port", type=int, default=DEFAULT_BACKEND_PORT)
    parser.add_argument("--frontend-port", type=int, default=DEFAULT_FRONTEND_PORT)
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root)
    if args.action == "preflight":
        res = run_preflight(repo_root=repo_root, backend_port=args.backend_port, frontend_port=args.frontend_port)
        print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 1
    if args.action == "start":
        res = run_start(
            repo_root=repo_root,
            bind_host=args.bind_host,
            backend_port=args.backend_port,
            frontend_port=args.frontend_port,
        )
        print(json.dumps(res, indent=2))
        return 0 if res["started"] or res["status"] == "ALREADY_RUNNING_OWNED" else 1
    if args.action == "status":
        res = run_status(
            repo_root=repo_root,
            bind_host=args.bind_host,
            backend_port=args.backend_port,
            frontend_port=args.frontend_port,
        )
        print(json.dumps(res, indent=2))
        return 0
    if args.action == "verify":
        res = run_verify(
            repo_root=repo_root,
            bind_host=args.bind_host,
            backend_port=args.backend_port,
            frontend_port=args.frontend_port,
        )
        print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 1
    res = run_stop(
        repo_root=repo_root,
        backend_port=args.backend_port,
        frontend_port=args.frontend_port,
    )
    print(json.dumps(res, indent=2))
    return 0 if res["stopped"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
