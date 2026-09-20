"""
Contractual and Physical Unit Tests for ADA 0.5-E.2-A.2 ExecutionSubstrate.
Verifies ExecutionSubstrate protocol, physical OS execution under SANDBOXED and HOST_CONTAINED modes,
Job Object containment, timeout, cancellation, output limits, cleanup, and fail-closed security guarantees.
"""

import os
import sys
import time
import pytest
from pathlib import Path

from ada.core.cancellation import CancellationSignal
from ada.tools.execution.command import CommandSpec, ResourceLimits
from ada.tools.execution.job import ExecutionResult, JobExecutionResult
from ada.tools.execution.sandbox import IsolationProfile, NetworkMode
from ada.tools.execution.sandbox_manager import ExecutionSpec, SandboxManager
from ada.tools.execution.types import ExecutionMode, ExecutionStatus, ExecutionSubstrate


def test_execution_substrate_protocol_conformance() -> None:
    """Verify SandboxManager conforms to ExecutionSubstrate protocol at runtime."""
    manager = SandboxManager()
    assert isinstance(manager, ExecutionSubstrate)
    assert hasattr(manager, "execute")
    assert callable(manager.execute)


def test_execution_mode_host_contained_enum() -> None:
    """Verify ExecutionMode.HOST_CONTAINED enum value and deprecated alias handling."""
    assert ExecutionMode.HOST_CONTAINED == "host_contained"
    assert ExecutionMode.from_str("host_contained") == ExecutionMode.HOST_CONTAINED

    with pytest.deprecated_call():
        legacy_mode = ExecutionMode.from_str("host_interpreter_exceptional")
        assert legacy_mode == ExecutionMode.HOST_CONTAINED


def test_execution_spec_immutability(tmp_path: Path) -> None:
    """Verify ExecutionSpec is frozen and immutable."""
    spec = ExecutionSpec(
        executable="python.exe",
        arguments=("-c", "print(1)"),
        cwd=tmp_path,
        execution_mode=ExecutionMode.HOST_CONTAINED,
    )
    with pytest.raises(AttributeError):
        spec.execution_mode = ExecutionMode.SANDBOXED  # type: ignore[misc]


@pytest.mark.skipif(sys.platform != "win32", reason="ExecutionSubstrate tests require Windows OS")
def test_substrate_host_contained_success(tmp_path: Path) -> None:
    """Verify HOST_CONTAINED mode executes python process successfully with status COMPLETED."""
    manager = SandboxManager()
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "print('SUBSTRATE_HOST_OK')"),
        cwd=tmp_path,
        timeout_seconds=10.0,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.HOST_CONTAINED,
    )
    result = manager.execute(spec)

    assert isinstance(result, JobExecutionResult)
    assert result.exit_code == 0
    assert "SUBSTRATE_HOST_OK" in result.stdout
    assert result.status == ExecutionStatus.COMPLETED
    assert result.sandbox_enabled is False


@pytest.mark.skipif(sys.platform != "win32", reason="ExecutionSubstrate tests require Windows OS")
def test_substrate_host_contained_nonzero_exit_code(tmp_path: Path) -> None:
    """Verify non-zero exit code outputs status COMPLETED without inventing a FAILED status."""
    manager = SandboxManager()
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "import sys; sys.exit(42)"),
        cwd=tmp_path,
        timeout_seconds=5.0,
        execution_mode=ExecutionMode.HOST_CONTAINED,
    )
    result = manager.execute(spec)

    assert result.exit_code == 42
    assert result.status == ExecutionStatus.COMPLETED


@pytest.mark.skipif(sys.platform != "win32", reason="ExecutionSubstrate tests require Windows OS")
def test_substrate_sandboxed_success() -> None:
    """Verify SANDBOXED mode executes process under AppContainer Sandbox."""
    import tempfile
    import shutil
    tmp_dir = Path(tempfile.mkdtemp()).resolve()
    try:
        manager = SandboxManager()
        spec = ExecutionSpec(
            executable=r"C:\Windows\System32\cmd.exe",
            arguments=("/c", "echo SUBSTRATE_SANDBOX_OK"),
            cwd=tmp_dir,
            timeout_seconds=10.0,
            network_mode=NetworkMode.DENY,
            execution_mode=ExecutionMode.SANDBOXED,
        )
        result = manager.execute(spec)

        assert result.exit_code == 0
        assert "SUBSTRATE_SANDBOX_OK" in result.stdout
        assert result.sandbox_enabled is True
        assert result.sandbox_type == "appcontainer+job"
        assert result.appcontainer_sid is not None
        assert result.status == ExecutionStatus.COMPLETED
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.mark.skipif(sys.platform != "win32", reason="ExecutionSubstrate tests require Windows OS")
def test_substrate_timeout_enforcement(tmp_path: Path) -> None:
    """Verify timeout terminates process and outputs ExecutionStatus.TIMED_OUT."""
    manager = SandboxManager()
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "import time; time.sleep(10)"),
        cwd=tmp_path,
        timeout_seconds=1.0,
        execution_mode=ExecutionMode.HOST_CONTAINED,
    )
    start_t = time.monotonic()
    result = manager.execute(spec)
    elapsed = time.monotonic() - start_t

    assert elapsed < 5.0
    assert result.timed_out is True
    assert result.status == ExecutionStatus.TIMED_OUT


@pytest.mark.skipif(sys.platform != "win32", reason="ExecutionSubstrate tests require Windows OS")
def test_substrate_cancellation_enforcement(tmp_path: Path) -> None:
    """Verify active CancellationSignal terminates process and outputs ExecutionStatus.CANCELLED."""
    manager = SandboxManager()
    signal = CancellationSignal()

    import threading

    def _cancel_async():
        time.sleep(0.3)
        signal.cancel()

    thread = threading.Thread(target=_cancel_async, daemon=True)
    thread.start()

    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "import time; time.sleep(10)"),
        cwd=tmp_path,
        timeout_seconds=15.0,
        execution_mode=ExecutionMode.HOST_CONTAINED,
        cancellation_signal=signal,
    )
    result = manager.execute(spec)
    thread.join(timeout=2.0)

    assert result.cancelled is True
    assert result.status == ExecutionStatus.CANCELLED


@pytest.mark.skipif(sys.platform != "win32", reason="ExecutionSubstrate tests require Windows OS")
def test_substrate_output_truncation(tmp_path: Path) -> None:
    """Verify max_output_chars truncates large stdout/stderr output."""
    manager = SandboxManager()
    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "print('A' * 5000)"),
        cwd=tmp_path,
        max_output_chars=500,
        execution_mode=ExecutionMode.HOST_CONTAINED,
    )
    result = manager.execute(spec)

    assert len(result.stdout) <= 600
    assert result.output_truncated is True


def test_substrate_invalid_executable() -> None:
    """Verify empty executable path raises ValueError."""
    with pytest.raises(ValueError):
        ExecutionSpec(executable="", arguments=())


def test_substrate_no_automatic_sandbox_fallback(tmp_path: Path) -> None:
    """Verify SANDBOXED mode failure does NOT fall back to HOST_CONTAINED automatically."""
    manager = SandboxManager()
    # Path to file, which causes AppContainerSandbox setup to fail
    file_as_cwd = tmp_path / "not_a_dir.txt"
    file_as_cwd.write_text("file_content", encoding="utf-8")

    spec = ExecutionSpec(
        executable=sys.executable,
        arguments=("-c", "print(1)"),
        cwd=file_as_cwd,
        execution_mode=ExecutionMode.SANDBOXED,
    )

    with pytest.raises(Exception):
        manager.execute(spec)


def test_host_contained_network_mode_contract(tmp_path: Path) -> None:
    """
    Contractual Test: Verify HOST_CONTAINED accepts NetworkMode.DENY in ExecutionSpec as a declarative spec,
    while confirming that IsolationProfile.enabled is False (no AppContainer OS network SID filtering).
    """
    spec = ExecutionSpec(
        executable="git.exe",
        cwd=tmp_path,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.HOST_CONTAINED,
    )
    assert spec.execution_mode == ExecutionMode.HOST_CONTAINED
    assert spec.network_mode == NetworkMode.DENY

    profile = IsolationProfile(
        execution_mode=spec.execution_mode,
        network_mode=spec.network_mode,
        workspace_root=spec.cwd,
    )
    assert profile.enabled is False


@pytest.mark.skipif(sys.platform != "win32", reason="Network boundary tests require Windows OS")
def test_host_contained_versus_sandboxed_network_enforcement_boundary(tmp_path: Path) -> None:
    """
    Physical OS Contract Test:
    - SANDBOXED + NetworkMode.DENY physically blocks TCP connections at OS level via AppContainer SID filtering.
    - HOST_CONTAINED + NetworkMode.DENY executes under host token + Job Object, which does NOT physically
      block IP sockets at the OS level (demonstrating why NetworkMode.DENY in HOST_CONTAINED is declarative only).
    """
    import socket
    import threading

    def _create_server() -> tuple[int, list[bool], threading.Thread, socket.socket]:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.listen(1)
        server.settimeout(2.5)

        accepted = [False]

        def _accept():
            try:
                conn, _ = server.accept()
                accepted[0] = True
                conn.close()
            except OSError:
                pass
            finally:
                try:
                    server.close()
                except Exception:
                    pass

        t = threading.Thread(target=_accept, daemon=True)
        t.start()
        return port, accepted, t, server

    manager = SandboxManager()

    # 1. Test SANDBOXED mode: AppContainer physically blocks network connection
    port1, accepted1, t1, s1 = _create_server()
    try:
        spec_sb = ExecutionSpec(
            executable=r"C:\Windows\System32\curl.exe",
            arguments=("-v", "--connect-timeout", "2", f"http://127.0.0.1:{port1}"),
            cwd=tmp_path,
            timeout_seconds=5.0,
            network_mode=NetworkMode.DENY,
            execution_mode=ExecutionMode.SANDBOXED,
        )
        res_sb = manager.execute(spec_sb)
        assert res_sb.exit_code != 0
        assert accepted1[0] is False, "SANDBOXED mode must physically block local socket connections"
    finally:
        t1.join(timeout=3.0)
        try:
            s1.close()
        except Exception:
            pass

    # 2. Test HOST_CONTAINED mode: Host token executes under Job Object without OS socket filtering
    # Demonstrating that NetworkMode.DENY is a declarative spec, not OS-filtered in HOST_CONTAINED.
    port2, accepted2, t2, s2 = _create_server()
    try:
        spec_hc = ExecutionSpec(
            executable=sys.executable,
            arguments=("-c", f"import socket; s = socket.socket(); s.connect(('127.0.0.1', {port2})); s.close(); print('CONNECTED')"),
            cwd=tmp_path,
            timeout_seconds=5.0,
            network_mode=NetworkMode.DENY,
            execution_mode=ExecutionMode.HOST_CONTAINED,
        )
        res_hc = manager.execute(spec_hc)
        assert res_hc.exit_code == 0
        assert "CONNECTED" in res_hc.stdout
        assert accepted2[0] is True, "HOST_CONTAINED mode does not physically block sockets at OS level"
    finally:
        t2.join(timeout=3.0)
        try:
            s2.close()
        except Exception:
            pass
