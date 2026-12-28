"""
Native Linux validation suite for `LinuxSandboxSubstrate` with real `bubblewrap` (bwrap).
Marked `@pytest.mark.linux_native` and skipped automatically on non-Linux hosts;
executed in GitHub Actions `ubuntu-latest` CI (`.github/workflows/linux-substrate-ci.yml`)
or local WSL2 Ubuntu with `bubblewrap` installed.
"""

from __future__ import annotations

from pathlib import Path
import os
import shutil
import sys
import pytest

from ada.tools.execution.sandbox import NetworkMode, SandboxConfigurationError
from ada.tools.execution.sandbox_manager import ExecutionSpec
from ada.tools.execution.substrate import LinuxSandboxSubstrate
from ada.tools.execution.types import ExecutionMode

pytestmark = [
    pytest.mark.linux_native,
    pytest.mark.skipif(sys.platform != "linux", reason="Requires native Linux kernel with bubblewrap (bwrap)"),
]


def _require_bwrap() -> None:
    if shutil.which("bwrap") is None:
        pytest.skip("bubblewrap (bwrap) binary is not installed on this Linux host")


def _extract_ro_binds(cmd: list[str]) -> list[str]:
    mounts: list[str] = []
    i = 0
    while i < len(cmd):
        if cmd[i] == "--ro-bind" and i + 2 < len(cmd):
            mounts.append(cmd[i + 1])
            i += 3
        else:
            i += 1
    return mounts


def test_linux_bwrap_sandboxed_execution_native(tmp_path: Path):
    _require_bwrap()

    substrate = LinuxSandboxSubstrate()
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "import ssl, sqlite3, zlib; print('ADA_BWRAP_OK')"),
        cwd=tmp_path,
        timeout_seconds=10.0,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    res = substrate.execute(spec)
    assert res.exit_code == 0, f"stderr={res.stderr}"
    assert "ADA_BWRAP_OK" in res.stdout
    assert res.timed_out is False
    assert res.sandbox_enabled is True
    assert res.sandbox_type == "bubblewrap"


def test_linux_bwrap_network_deny_blocks_outbound(tmp_path: Path):
    _require_bwrap()

    substrate = LinuxSandboxSubstrate()
    code = (
        "import socket\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "s.settimeout(1.0)\n"
        "try:\n"
        "    s.connect(('192.0.2.1', 80))\n"
        "    print('NET_UNEXPECTED_SUCCESS')\n"
        "except OSError as exc:\n"
        "    print(f'NET_BLOCKED:{exc.errno}')\n"
        "finally:\n"
        "    s.close()\n"
    )
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", code),
        cwd=tmp_path,
        timeout_seconds=10.0,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    res = substrate.execute(spec)
    assert res.exit_code == 0, f"stderr={res.stderr}"
    assert "NET_BLOCKED:" in res.stdout
    assert "NET_UNEXPECTED_SUCCESS" not in res.stdout


def test_linux_bwrap_write_confined_to_cwd(tmp_path: Path):
    _require_bwrap()

    work_dir = tmp_path / "allowed_cwd"
    outside_dir = tmp_path / "outside_host_dir"
    work_dir.mkdir()
    outside_dir.mkdir()

    substrate = LinuxSandboxSubstrate()
    code = (
        "from pathlib import Path\n"
        "Path('allowed.txt').write_text('ok', encoding='utf-8')\n"
        "print('CWD_WRITE_OK')\n"
        f"outside = Path({str(outside_dir / 'escaped.txt')!r})\n"
        "try:\n"
        "    outside.write_text('escape', encoding='utf-8')\n"
        "    print('OUTSIDE_WRITE_UNEXPECTED')\n"
        "except OSError as exc:\n"
        "    print(f'OUTSIDE_BLOCKED:{type(exc).__name__}')\n"
        "try:\n"
        "    Path('/usr/ada_ro_probe.txt').write_text('escape', encoding='utf-8')\n"
        "    print('USR_WRITE_UNEXPECTED')\n"
        "except OSError as exc:\n"
        "    print(f'USR_BLOCKED:{type(exc).__name__}')\n"
    )
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", code),
        cwd=work_dir,
        timeout_seconds=10.0,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    res = substrate.execute(spec)
    assert res.exit_code == 0, f"stderr={res.stderr}"
    assert "CWD_WRITE_OK" in res.stdout
    assert "OUTSIDE_BLOCKED:" in res.stdout
    assert "USR_BLOCKED:" in res.stdout
    assert "OUTSIDE_WRITE_UNEXPECTED" not in res.stdout
    assert "USR_WRITE_UNEXPECTED" not in res.stdout
    assert (work_dir / "allowed.txt").read_text(encoding="utf-8") == "ok"
    assert not (outside_dir / "escaped.txt").exists()


def test_linux_bwrap_process_isolation_unshare_pid(tmp_path: Path):
    _require_bwrap()

    host_pid = os.getpid()
    substrate = LinuxSandboxSubstrate()
    code = (
        "import os\n"
        "from pathlib import Path\n"
        "pids = [int(p.name) for p in Path('/proc').iterdir() if p.name.isdigit()]\n"
        "print(f'SANDBOX_PID={os.getpid()}')\n"
        "print(f'PROC_COUNT={len(pids)}')\n"
        f"print(f'HOST_PID_VISIBLE={{{host_pid} in pids}}')\n"
    )
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", code),
        cwd=tmp_path,
        timeout_seconds=10.0,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    res = substrate.execute(spec)
    assert res.exit_code == 0, f"stderr={res.stderr}"
    assert "SANDBOX_PID=2" in res.stdout or "SANDBOX_PID=1" in res.stdout
    assert "HOST_PID_VISIBLE=False" in res.stdout


def test_linux_bwrap_fail_closed_when_missing(tmp_path: Path):
    substrate = LinuxSandboxSubstrate(bwrap_binary="nonexistent-ada-bwrap-binary-42")
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "print('SHOULD_NOT_RUN')"),
        cwd=tmp_path,
        timeout_seconds=5.0,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    with pytest.raises(SandboxConfigurationError):
        substrate.execute(spec)


def test_linux_bwrap_ad14_usr_python_minimal_mounts(tmp_path: Path):
    _require_bwrap()
    usr_py = "/usr/bin/python3"
    if not Path(usr_py).exists():
        pytest.skip("/usr/bin/python3 not present")

    substrate = LinuxSandboxSubstrate()
    spec = ExecutionSpec(
        executable=usr_py,
        arguments=("-c", "import sys; print('USR_PY_OK', sys.executable)"),
        cwd=tmp_path,
        timeout_seconds=10.0,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    bwrap_path = shutil.which("bwrap") or "bwrap"
    cmd = substrate.build_bwrap_command(spec, bwrap_path)
    ro_binds = _extract_ro_binds(cmd)
    assert len(ro_binds) == len(set(ro_binds)), f"Duplicate --ro-bind mounts: {ro_binds}"
    for broad in ("/", "/home", "/opt", "/var", "/tmp", "/root"):
        assert broad not in ro_binds

    res = substrate.execute(spec)
    assert res.exit_code == 0, f"stderr={res.stderr}"
    assert "USR_PY_OK" in res.stdout


def test_linux_bwrap_ad14_external_venv_and_symlink_execution(tmp_path: Path):
    _require_bwrap()
    # Exercises AD-14 minimal prefix mount for an external venv outside /usr (e.g. /home/ada/ada-venv/bin/python)
    exec_path = Path(sys.executable)
    if str(exec_path).startswith("/usr/"):
        pytest.skip("Current test interpreter is under /usr; external venv test requires non-/usr venv")

    substrate = LinuxSandboxSubstrate()
    spec = ExecutionSpec(
        executable=str(exec_path),
        arguments=("-c", "import sys, ssl, sqlite3; print('VENV_PY_OK', sys.prefix)"),
        cwd=tmp_path,
        timeout_seconds=10.0,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    bwrap_path = shutil.which("bwrap") or "bwrap"
    cmd = substrate.build_bwrap_command(spec, bwrap_path)
    ro_binds = _extract_ro_binds(cmd)
    expected_prefix = str(exec_path.parent.parent)
    assert expected_prefix in ro_binds, f"Expected minimal prefix {expected_prefix} in {ro_binds}"
    assert len(ro_binds) == len(set(ro_binds)), f"Duplicate --ro-bind mounts: {ro_binds}"
    for broad in ("/", "/home", "/opt", "/var", "/tmp", "/root"):
        assert broad not in ro_binds

    res = substrate.execute(spec)
    assert res.exit_code == 0, f"stderr={res.stderr}"
    assert "VENV_PY_OK" in res.stdout


def test_linux_host_contained_timeout_kills_process_group(tmp_path: Path):
    substrate = LinuxSandboxSubstrate()
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "import time; time.sleep(10)"),
        cwd=tmp_path,
        timeout_seconds=0.5,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.HOST_CONTAINED,
    )
    res = substrate.execute(spec)
    assert res.timed_out is True
