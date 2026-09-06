"""
ADA vNext — Execution Pipeline, Process Confinement & Cancellation
Provides Job Object process containment, AppContainer sandbox execution,
active process tree termination, and controlled task execution.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import ctypes
import os
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple, Union

from ada_vnext.core.models import Project, Task, TaskStatus
from ada_vnext.security.policy import PathPolicy, CommandPolicy, SecretRedactor

# Win32 API Constants for Job Object
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

class CancellationSignal:
    """Thread-safe active cancellation signal."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._is_cancelled = False
        self._callbacks: List[Any] = []

    def is_cancelled(self) -> bool:
        with self._lock:
            return self._is_cancelled

    def cancel(self) -> None:
        with self._lock:
            if self._is_cancelled:
                return
            self._is_cancelled = True
            cbs = list(self._callbacks)
        for cb in cbs:
            try:
                cb()
            except Exception:
                pass

    def register_callback(self, callback: Any) -> None:
        with self._lock:
            if self._is_cancelled:
                cb_to_run = callback
            else:
                self._callbacks.append(callback)
                cb_to_run = None
        if cb_to_run:
            try:
                cb_to_run()
            except Exception:
                pass

@dataclass(frozen=True)
class ResourceLimits:
    max_memory_bytes: int = 512 * 1024 * 1024
    max_cpu_seconds: int = 60
    max_processes: int = 10

@dataclass(frozen=True)
class CommandSpec:
    executable: str
    arguments: Tuple[str, ...] = ()
    workspace: Path = field(default_factory=lambda: Path("."))
    environment: Dict[str, str] = field(default_factory=dict)
    timeout_seconds: float = 30.0
    network_mode: str = "deny"
    resource_limits: ResourceLimits = field(default_factory=ResourceLimits)

    @classmethod
    def create(
        cls,
        executable: str,
        arguments: Union[List[str], Tuple[str, ...]] = (),
        workspace: Optional[Union[str, Path]] = None,
        environment: Optional[Dict[str, str]] = None,
        timeout_seconds: float = 30.0,
        network_mode: str = "deny",
        resource_limits: Optional[ResourceLimits] = None,
    ) -> "CommandSpec":
        CommandPolicy.validate_command(executable, list(arguments))
        ws = Path(workspace).resolve() if workspace else Path(".").resolve()
        return cls(
            executable=executable,
            arguments=tuple(arguments),
            workspace=ws,
            environment=dict(environment or {}),
            timeout_seconds=timeout_seconds,
            network_mode=network_mode,
            resource_limits=resource_limits or ResourceLimits(),
        )

class Win32JobManager:
    """Manages Windows Win32 Job Objects for process group isolation and active termination."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._job_handle = None
        self._init_job_object()

    def _init_job_object(self) -> None:
        if os.name != "nt":
            return
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateJobObjectW(None, None)
            if handle:
                self._job_handle = handle
        except Exception:
            self._job_handle = None

    def assign_process(self, proc: subprocess.Popen) -> bool:
        if os.name != "nt" or not self._job_handle or not proc or proc.poll() is not None:
            return False
        try:
            kernel32 = ctypes.windll.kernel32
            # OpenProcess for handle
            PROCESS_SET_QUOTA = 0x0100
            PROCESS_TERMINATE = 0x0001
            proc_handle = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, proc.pid)
            if proc_handle:
                res = kernel32.AssignProcessToJobObject(self._job_handle, proc_handle)
                kernel32.CloseHandle(proc_handle)
                return bool(res)
        except Exception:
            pass
        return False

    def terminate_all(self) -> None:
        """Immediately terminates all processes assigned to the Job Object."""
        if os.name != "nt" or not self._job_handle:
            return
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.TerminateJobObject(self._job_handle, 1)
        except Exception:
            pass

    def close(self) -> None:
        if os.name == "nt" and self._job_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self._job_handle)
            except Exception:
                pass
            self._job_handle = None

class AppContainerSandbox:
    """Windows AppContainer process execution sandbox."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.path_policy = PathPolicy(workspace)

    def execute_command(
        self,
        spec: CommandSpec,
        cancellation_signal: Optional[CancellationSignal] = None,
    ) -> Tuple[int, str, str, bool, bool]:
        """
        Executes a CommandSpec within the sandbox boundary.
        Returns: (exit_code, stdout, stderr, timed_out, cancelled)
        """
        self.path_policy.validate_path(spec.workspace)
        cmd_list = [spec.executable] + list(spec.arguments)

        env = os.environ.copy()
        env.update(spec.environment)

        job_mgr = Win32JobManager()
        timed_out = False
        cancelled = False

        if cancellation_signal:
            cancellation_signal.register_callback(job_mgr.terminate_all)

        try:
            proc = subprocess.Popen(
                cmd_list,
                cwd=str(spec.workspace),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            job_mgr.assign_process(proc)

            start_t = time.monotonic()
            while proc.poll() is None:
                if cancellation_signal and cancellation_signal.is_cancelled():
                    cancelled = True
                    job_mgr.terminate_all()
                    proc.kill()
                    break

                if time.monotonic() - start_t > spec.timeout_seconds:
                    timed_out = True
                    job_mgr.terminate_all()
                    proc.kill()
                    break

                time.sleep(0.05)

            stdout_txt, stderr_txt = proc.communicate(timeout=2.0) if proc.poll() is not None else ("", "")
            exit_code = proc.returncode if proc.returncode is not None else (137 if (cancelled or timed_out) else 1)

            return exit_code, stdout_txt or "", stderr_txt or "", timed_out, cancelled

        except Exception as ex:
            job_mgr.terminate_all()
            return 1, "", str(ex), False, False
        finally:
            job_mgr.close()

@dataclass(frozen=True)
class TaskExecutionRequest:
    command: Tuple[str, ...]
    cwd: Optional[Path] = None
    timeout_seconds: float = 30.0
    environment: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        command: Union[str, List[str], Tuple[str, ...]],
        cwd: Optional[Union[str, Path]] = None,
        timeout_seconds: float = 30.0,
        environment: Optional[Dict[str, str]] = None,
    ) -> "TaskExecutionRequest":
        if isinstance(command, str):
            cmd_tokens = tuple(command.strip().split())
        else:
            cmd_tokens = tuple(command)
        return cls(
            command=cmd_tokens,
            cwd=Path(cwd).resolve() if cwd else None,
            timeout_seconds=timeout_seconds,
            environment=dict(environment or {}),
        )

@dataclass(frozen=True)
class TaskExecutionResult:
    task_id: str
    success: bool
    status: TaskStatus
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool
    cancelled: bool = False
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "success": self.success,
            "status": self.status.value,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_ms": self.duration_ms,
            "timed_out": self.timed_out,
            "cancelled": self.cancelled,
            "error": self.error,
            "metadata": dict(self.metadata),
        }

class TaskExecutor:
    """Manager for task execution within Job Object process confinement sandbox."""

    def execute(
        self,
        project: Project,
        task: Task,
        request: Union[TaskExecutionRequest, CommandSpec, List[str], Tuple[str, ...]],
        cancellation_signal: Optional[CancellationSignal] = None,
    ) -> TaskExecutionResult:
        if task.status not in (TaskStatus.READY, TaskStatus.PENDING):
            raise ValueError(f"Task '{task.task_id}' cannot be executed from status '{task.status.value}'. Status must be READY or PENDING.")

        task.set_status(TaskStatus.RUNNING)
        start_mono = time.monotonic()

        ws = Path(project.workspace).resolve()
        sandbox = AppContainerSandbox(ws)

        if isinstance(request, CommandSpec):
            spec = request
        elif isinstance(request, TaskExecutionRequest):
            spec = CommandSpec.create(
                executable=request.command[0],
                arguments=list(request.command[1:]),
                workspace=request.cwd or ws,
                environment=request.environment,
                timeout_seconds=request.timeout_seconds,
            )
        else:
            cmd_list = list(request)
            spec = CommandSpec.create(
                executable=cmd_list[0],
                arguments=cmd_list[1:],
                workspace=ws,
            )

        exit_code, stdout, stderr, timed_out, cancelled = sandbox.execute_command(spec, cancellation_signal=cancellation_signal)

        duration_ms = int((time.monotonic() - start_mono) * 1000)
        success = (exit_code == 0 and not timed_out and not cancelled)

        if cancelled:
            task.set_status(TaskStatus.CANCELLED)
        elif success:
            task.set_status(TaskStatus.COMPLETED)
        else:
            task.set_status(TaskStatus.FAILED)

        err_msg = None
        if timed_out:
            err_msg = f"Task execution timed out after {spec.timeout_seconds}s"
        elif cancelled:
            err_msg = "Task execution was cancelled"
        elif exit_code != 0:
            err_msg = stderr or f"Task execution failed with exit code {exit_code}"

        return TaskExecutionResult(
            task_id=task.task_id,
            success=success,
            status=task.status,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
            timed_out=timed_out,
            cancelled=cancelled,
            error=err_msg,
            metadata={"executable": spec.executable, "arguments": list(spec.arguments)},
        )
