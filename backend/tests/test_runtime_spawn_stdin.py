import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend.app.runtime.lifecycle import _default_spawn as lifecycle_default_spawn
from backend.app.runtime.supervisor import SupervisedServiceSpec, TradeLensSupervisor


def test_lifecycle_default_spawn_sets_stdin_devnull(tmp_path: Path) -> None:
    mock_proc = MagicMock()
    mock_proc.pid = 12345
    cmd = ["python3.12", "-m", "backend.app.runtime.cli"]
    env = {"TRADELENS_TEST": "1"}

    with patch("backend.app.runtime.lifecycle.subprocess.Popen", return_value=mock_proc) as mock_popen:
        pid = lifecycle_default_spawn(cmd, tmp_path, env)

    assert pid == 12345
    mock_popen.assert_called_once_with(
        cmd,
        cwd=str(tmp_path),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def test_supervisor_default_spawn_sets_stdin_devnull_for_backend_and_frontend(tmp_path: Path) -> None:
    for service_name, cmd in (
        ("backend", ["python3.12", "-m", "backend.app.main"]),
        ("frontend", ["python3.12", "-m", "backend.app.runtime.frontend_server"]),
    ):
        mock_proc = MagicMock()
        spec = SupervisedServiceSpec(
            name=service_name,
            command=cmd,
            cwd=str(tmp_path),
            env={"TRADELENS_SVC": service_name},
        )

        with patch("backend.app.runtime.supervisor.subprocess.Popen", return_value=mock_proc) as mock_popen:
            proc = TradeLensSupervisor._default_spawn(spec)

        assert proc is mock_proc
        mock_popen.assert_called_once()
        args, kwargs = mock_popen.call_args
        assert args[0] == cmd
        assert kwargs["cwd"] == str(tmp_path)
        assert kwargs["env"]["TRADELENS_SVC"] == service_name
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["stderr"] == subprocess.STDOUT
        assert kwargs["start_new_session"] is True
        assert kwargs["stdout"].name.endswith(f"{service_name}.stdout.log")
