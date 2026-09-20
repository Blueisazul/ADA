"""
Unit tests for ADA 0.5-E.2-A.1 Contract & Type Consolidation.
Validates ExecutionMode, ExecutionStatus, IsolationProfile, evolved ExecutionSpec,
ResourceLimits, CancellationSignal relocation, and ExecutionResult status mapping.
"""

from pathlib import Path
import pytest

from ada.core.cancellation import CancellationSignal
from ada.execution.sandbox import CancellationSignal as LegacyCancellationSignal
from ada.tools.execution.command import CommandSpec, ResourceLimits
from ada.tools.execution.job import ExecutionResult, JobExecutionResult
from ada.tools.execution.sandbox import IsolationProfile, NetworkMode, SandboxPolicy
from ada.tools.execution.sandbox_manager import ExecutionSpec
from ada.tools.execution.types import ExecutionMode, ExecutionStatus


def test_execution_mode_enum() -> None:
    assert ExecutionMode.SANDBOXED == "sandboxed"
    assert ExecutionMode.HOST_CONTAINED == "host_contained"
    assert ExecutionMode.from_str("sandboxed") == ExecutionMode.SANDBOXED
    assert ExecutionMode.from_str("host_contained") == ExecutionMode.HOST_CONTAINED
    with pytest.deprecated_call():
        assert ExecutionMode.from_str("HOST_INTERPRETER_EXCEPTIONAL") == ExecutionMode.HOST_CONTAINED
    with pytest.raises(ValueError):
        ExecutionMode.from_str("invalid_mode")


def test_execution_status_enum() -> None:
    assert ExecutionStatus.COMPLETED == "completed"
    assert ExecutionStatus.TIMED_OUT == "timed_out"
    assert ExecutionStatus.CANCELLED == "cancelled"


def test_isolation_profile_evolution(tmp_path: Path) -> None:
    profile = IsolationProfile(
        workspace_root=tmp_path,
        network_mode=NetworkMode.DENY,
        execution_mode=ExecutionMode.SANDBOXED,
    )
    assert profile.workspace_root == tmp_path.resolve()
    assert profile.workspace_path == tmp_path.resolve()
    assert profile.network_mode == NetworkMode.DENY
    assert profile.execution_mode == ExecutionMode.SANDBOXED
    assert profile.enabled is True

    # Verify enabled is a derived property and constructor parameter is rejected
    policy_host = SandboxPolicy(
        execution_mode=ExecutionMode.HOST_INTERPRETER_EXCEPTIONAL,
        network_mode="allow_internet",
        workspace_path=tmp_path,
    )
    assert policy_host.execution_mode == ExecutionMode.HOST_INTERPRETER_EXCEPTIONAL
    assert policy_host.enabled is False
    assert policy_host.network_mode == NetworkMode.ALLOW_INTERNET
    assert policy_host.workspace_root == tmp_path.resolve()

    with pytest.raises(TypeError):
        SandboxPolicy(enabled=False)  # type: ignore[call-arg]


def test_resource_limits_evolution() -> None:
    limits = ResourceLimits(
        max_output_chars=10_000,
        max_processes=5,
        max_memory_bytes=256 * 1024 * 1024,
    )
    assert limits.max_output_chars == 10_000
    assert limits.max_processes == 5
    assert limits.max_memory_bytes == 256 * 1024 * 1024


def test_execution_spec_evolution(tmp_path: Path) -> None:
    signal = CancellationSignal()
    spec = ExecutionSpec(
        executable="python.exe",
        arguments=("-c", "print(1)"),
        cwd=tmp_path,
        timeout_seconds=15.0,
        max_output_chars=5_000,
        network_mode=NetworkMode.DENY,
        max_processes=2,
        max_memory_bytes=128 * 1024 * 1024,
        execution_mode=ExecutionMode.HOST_INTERPRETER_EXCEPTIONAL,
        cancellation_signal=signal,
    )
    assert spec.executable == "python.exe"
    assert spec.execution_mode == ExecutionMode.HOST_INTERPRETER_EXCEPTIONAL
    assert spec.sandbox_enabled is False
    assert spec.cancellation_signal is signal
    assert spec.max_memory_bytes == 128 * 1024 * 1024

    # Verify sandbox_enabled is derived and constructor parameter is rejected
    default_spec = ExecutionSpec(executable="git.exe")
    assert default_spec.execution_mode == ExecutionMode.SANDBOXED
    assert default_spec.sandbox_enabled is True

    with pytest.raises(TypeError):
        ExecutionSpec(executable="git.exe", sandbox_enabled=True)  # type: ignore[call-arg]


def test_command_spec_to_execution_spec(tmp_path: Path) -> None:
    cmd_spec = CommandSpec.create(
        executable="python",
        arguments=["-m", "unittest"],
        workspace=tmp_path,
        timeout_seconds=20.0,
        network_mode="deny",
        resource_limits=ResourceLimits(max_output_chars=8_000, max_processes=3, max_memory_bytes=512 * 1024 * 1024),
    )
    exec_spec = cmd_spec.to_execution_spec(execution_mode=ExecutionMode.HOST_INTERPRETER_EXCEPTIONAL)

    assert exec_spec.executable == "python"
    assert exec_spec.arguments == ("-m", "unittest")
    assert exec_spec.cwd == tmp_path.resolve()
    assert exec_spec.timeout_seconds == 20.0
    assert exec_spec.max_output_chars == 8_000
    assert exec_spec.max_processes == 3
    assert exec_spec.max_memory_bytes == 512 * 1024 * 1024
    assert exec_spec.network_mode == NetworkMode.DENY
    assert exec_spec.execution_mode == ExecutionMode.HOST_INTERPRETER_EXCEPTIONAL


def test_cancellation_signal_reexport() -> None:
    signal = CancellationSignal()
    assert isinstance(signal, LegacyCancellationSignal)
    assert signal.is_cancelled() is False
    assert signal.is_requested() is False

    cb_run = [False]
    def _cb():
        cb_run[0] = True

    signal.register_callback(_cb)
    signal.cancel()
    assert signal.is_cancelled() is True
    assert signal.is_requested() is True
    assert cb_run[0] is True


def test_execution_result_status_mapping() -> None:
    res_completed = ExecutionResult(
        exit_code=0,
        stdout="ok",
        stderr="",
        timed_out=False,
        output_truncated=False,
        duration_ms=100,
        cancelled=False,
    )
    assert res_completed.status == ExecutionStatus.COMPLETED

    res_timeout = JobExecutionResult(
        exit_code=137,
        stdout="",
        stderr="timeout",
        timed_out=True,
        output_truncated=False,
        duration_ms=5000,
        cancelled=False,
    )
    assert res_timeout.status == ExecutionStatus.TIMED_OUT

    res_cancelled = ExecutionResult(
        exit_code=1,
        stdout="",
        stderr="",
        timed_out=False,
        output_truncated=False,
        duration_ms=50,
        cancelled=True,
    )
    assert res_cancelled.status == ExecutionStatus.CANCELLED
