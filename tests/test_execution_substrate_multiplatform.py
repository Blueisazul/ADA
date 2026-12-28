"""
Phase 1.2-C — Multiplatform ExecutionSubstrate Tests (Windows + Linux bubblewrap/POSIX).
Verifies platform selection, bubblewrap command construction, fail-closed missing bwrap,
timeout/cancellation termination, output truncation, and Windows backward compatibility.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from ada.core.cancellation import CancellationSignal
from ada.tools.execution.job import JobExecutionResult
from ada.tools.execution.sandbox import NetworkMode, SandboxConfigurationError
from ada.tools.execution.sandbox_manager import (
    ExecutionSpec,
    ExecutionSubstrate,
    LinuxSandboxSubstrate,
    SandboxManager,
    WindowsSandboxSubstrate,
    select_substrate,
)
from ada.tools.execution.types import ExecutionMode


def test_select_substrate_by_platform() -> None:
    assert isinstance(select_substrate("win32"), WindowsSandboxSubstrate)
    assert isinstance(select_substrate("linux"), LinuxSandboxSubstrate)
    assert isinstance(select_substrate("linux2"), LinuxSandboxSubstrate)
    with pytest.raises(NotImplementedError):
        select_substrate("plan9")


def test_linux_bwrap_command_network_deny_and_workspace_confinement(tmp_path: Path) -> None:
    substrate = LinuxSandboxSubstrate()
    spec = ExecutionSpec(
        executable="/usr/bin/python3",
        arguments=("-c", "print('ok')"),
        cwd=tmp_path,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    cmd = substrate.build_bwrap_command(
        spec,
        bwrap_path="/usr/bin/bwrap",
        existing_system_paths=("/usr", "/bin"),
    )
    assert cmd[0] == "/usr/bin/bwrap"
    assert "--die-with-parent" in cmd
    assert "--unshare-pid" in cmd
    assert "--unshare-net" in cmd
    assert "--bind" in cmd
    bind_idx = cmd.index("--bind")
    assert cmd[bind_idx + 1] == str(tmp_path.resolve())
    assert cmd[bind_idx + 2] == str(tmp_path.resolve())
    assert cmd[-4:] == ["--", "/usr/bin/python3", "-c", "print('ok')"]


def test_linux_bwrap_command_network_allow_omits_unshare_net(tmp_path: Path) -> None:
    substrate = LinuxSandboxSubstrate()
    spec = ExecutionSpec(
        executable="python3",
        arguments=("--version",),
        cwd=tmp_path,
        network_mode=NetworkMode.ALLOW_INTERNET,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    cmd = substrate.build_bwrap_command(spec, bwrap_path="/usr/bin/bwrap", existing_system_paths=("/usr",))
    assert "--unshare-net" not in cmd


def test_linux_sandboxed_fail_closed_when_bwrap_missing(tmp_path: Path) -> None:
    """Must raise SandboxConfigurationError and NEVER silently degrade when bwrap is absent."""
    substrate = LinuxSandboxSubstrate(which_fn=lambda _name: None)
    spec = ExecutionSpec(
        executable="python3",
        arguments=("--version",),
        cwd=tmp_path,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    with pytest.raises(SandboxConfigurationError, match="bubblewrap"):
        substrate.execute(spec)


def test_linux_sandboxed_executes_via_bwrap_and_truncates_output(tmp_path: Path) -> None:
    captured_argv = []

    class FakeProc:
        pid = 4242
        returncode = 0

        def communicate(self, timeout=None):
            return ("A" * 500, "")

        def kill(self):
            pass

    def fake_popen(argv, **kwargs):
        captured_argv.extend(argv)
        return FakeProc()

    substrate = LinuxSandboxSubstrate(
        which_fn=lambda _name: "/usr/bin/bwrap",
        popen_factory=fake_popen,
    )
    spec = ExecutionSpec(
        executable="python3",
        arguments=("-c", "print('A'*500)"),
        cwd=tmp_path,
        max_output_chars=100,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    res = substrate.execute(spec)
    assert captured_argv[0] == "/usr/bin/bwrap"
    assert res.exit_code == 0
    assert res.sandbox_enabled is True
    assert res.sandbox_type == "bubblewrap"
    assert res.output_truncated is True
    assert len(res.stdout) == 100


def test_linux_host_contained_timeout_and_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Pre-start cancellation
    sig = CancellationSignal()
    sig.cancel()
    substrate = LinuxSandboxSubstrate()
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "print('never')"),
        cwd=tmp_path,
        execution_mode=ExecutionMode.HOST_CONTAINED,
    )
    res_canc = substrate.execute(spec, cancellation_signal=sig)
    assert res_canc.cancelled is True
    assert res_canc.exit_code == -1

    # 2. Timeout enforcement with mocked hanging process
    killed = {"flag": False}

    class HangingProc:
        pid = 9999
        returncode = None

        def communicate(self, timeout=None):
            if not killed["flag"]:
                raise subprocess.TimeoutExpired(cmd="hang", timeout=timeout or 0.05)
            return ("", "killed on timeout")

        def kill(self):
            killed["flag"] = True

    import os as _os
    if hasattr(_os, "killpg"):
        monkeypatch.setattr(_os, "killpg", lambda pid, sig: killed.__setitem__("flag", True))

    sub_timeout = LinuxSandboxSubstrate(popen_factory=lambda argv, **kw: HangingProc())
    spec_t = ExecutionSpec(
        executable="sleep",
        arguments=("10",),
        cwd=tmp_path,
        timeout_seconds=0.1,
        execution_mode=ExecutionMode.HOST_CONTAINED,
    )
    res_to = sub_timeout.execute(spec_t)
    assert res_to.timed_out is True
    assert killed["flag"] is True
    assert res_to.exit_code == -1


def test_sandbox_manager_delegates_to_injected_substrate(tmp_path: Path) -> None:
    expected = JobExecutionResult(
        exit_code=0,
        stdout="delegated",
        stderr="",
        timed_out=False,
        output_truncated=False,
        duration_ms=5,
        sandbox_enabled=True,
        sandbox_type="bubblewrap",
        job_object=False,
    )
    mock_sub = MagicMock(spec=ExecutionSubstrate)
    mock_sub.execute.return_value = expected

    mgr = SandboxManager(default_workspace=tmp_path, substrate=mock_sub)
    spec = ExecutionSpec(executable="echo", arguments=("hi",), cwd=tmp_path)
    res = mgr.execute(spec)
    assert res is expected
    mock_sub.execute.assert_called_once()


# ---------------------------------------------------------------------------
# AD-14 Contract Tests: Minimal Read-Only Executable Mount Resolution in bwrap
# ---------------------------------------------------------------------------

def _extract_ro_binds(cmd: list[str]) -> list[tuple[str, str]]:
    binds: list[tuple[str, str]] = []
    i = 0
    while i < len(cmd):
        if cmd[i] == "--ro-bind" and i + 2 < len(cmd):
            binds.append((cmd[i + 1], cmd[i + 2]))
            i += 3
        else:
            i += 1
    return binds


def test_ad14_python_in_usr_adds_no_extra_ro_bind(tmp_path: Path) -> None:
    substrate = LinuxSandboxSubstrate(
        path_exists_fn=lambda p: p == "/usr/bin/python3",
        realpath_fn=lambda p: "/usr/bin/python3.12" if p == "/usr/bin/python3" else p,
    )
    spec = ExecutionSpec(
        executable="/usr/bin/python3",
        arguments=("-c", "print(1)"),
        cwd=tmp_path,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    cmd = substrate.build_bwrap_command(spec, "/usr/bin/bwrap", existing_system_paths=("/usr", "/bin", "/lib"))
    ro_binds = _extract_ro_binds(cmd)
    assert ro_binds == [("/usr", "/usr"), ("/bin", "/bin"), ("/lib", "/lib")]
    assert "--unshare-net" in cmd


def test_ad14_python_in_hostedtoolcache_mounts_narrow_prefix_not_opt(tmp_path: Path) -> None:
    py_path = "/opt/hostedtoolcache/Python/3.12.8/x64/bin/python"
    expected_prefix = "/opt/hostedtoolcache/Python/3.12.8/x64"
    substrate = LinuxSandboxSubstrate(
        path_exists_fn=lambda p: p == py_path,
        realpath_fn=lambda p: p,
    )
    spec = ExecutionSpec(
        executable=py_path,
        arguments=("-c", "print('ok')"),
        cwd=tmp_path,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    cmd = substrate.build_bwrap_command(spec, "/usr/bin/bwrap", existing_system_paths=("/usr", "/bin"))
    ro_binds = _extract_ro_binds(cmd)
    assert (expected_prefix, expected_prefix) in ro_binds
    assert ("/opt", "/opt") not in ro_binds
    assert "--unshare-net" in cmd
    # Only cwd is writable via --bind
    assert cmd.count("--bind") == 1


def test_ad14_external_venv_symlink_mounts_both_minimal_prefixes_without_duplicates(tmp_path: Path) -> None:
    venv_py = "/home/runner/venvs/ada-env/bin/python"
    real_py = "/opt/hostedtoolcache/Python/3.13.0/x64/bin/python3.13"
    substrate = LinuxSandboxSubstrate(
        path_exists_fn=lambda p: p in (venv_py, real_py),
        realpath_fn=lambda p: real_py if p == venv_py else p,
    )
    spec = ExecutionSpec(
        executable=venv_py,
        arguments=("--version",),
        cwd=tmp_path,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    cmd = substrate.build_bwrap_command(spec, "/usr/bin/bwrap", existing_system_paths=("/usr", "/bin", "/usr"))
    ro_binds = _extract_ro_binds(cmd)
    assert len(ro_binds) == len(set(ro_binds)), "Must never emit duplicate --ro-bind mounts"
    assert ("/home/runner/venvs/ada-env", "/home/runner/venvs/ada-env") in ro_binds
    assert ("/opt/hostedtoolcache/Python/3.13.0/x64", "/opt/hostedtoolcache/Python/3.13.0/x64") in ro_binds
    assert ("/home", "/home") not in ro_binds
    assert ("/opt", "/opt") not in ro_binds


def test_ad14_usr_local_covered_by_system_mounts_not_duplicated(tmp_path: Path) -> None:
    py_local = "/usr/local/bin/python3"
    substrate = LinuxSandboxSubstrate(
        path_exists_fn=lambda p: p == py_local,
        realpath_fn=lambda p: p,
    )
    spec = ExecutionSpec(
        executable=py_local,
        arguments=("--version",),
        cwd=tmp_path,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    cmd = substrate.build_bwrap_command(spec, "/usr/bin/bwrap", existing_system_paths=("/usr", "/bin"))
    ro_binds = _extract_ro_binds(cmd)
    assert ro_binds == [("/usr", "/usr"), ("/bin", "/bin")]


@pytest.mark.parametrize(
    "bad_exec",
    [
        "",
        "/nonexistent/tool/bin/python",
        "/opt/../etc/bin/python",
        "/opt/bin/python",
        "/home/bin/python",
    ],
)
def test_ad14_invalid_nonexistent_or_broad_root_executables_add_no_unsafe_mount(tmp_path: Path, bad_exec: str) -> None:
    substrate = LinuxSandboxSubstrate(
        which_fn=lambda _n: None,
        path_exists_fn=lambda p: p in ("/opt/bin/python", "/home/bin/python"),
        realpath_fn=lambda p: p,
    )
    spec = ExecutionSpec(
        executable=bad_exec or "python3",
        arguments=("--version",),
        cwd=tmp_path,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    cmd = substrate.build_bwrap_command(spec, "/usr/bin/bwrap", existing_system_paths=("/usr", "/bin"))
    ro_binds = _extract_ro_binds(cmd)
    assert ro_binds == [("/usr", "/usr"), ("/bin", "/bin")]
    assert ("/opt", "/opt") not in ro_binds
    assert ("/home", "/home") not in ro_binds
