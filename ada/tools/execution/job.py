import sys
import os
import time
import ctypes
import threading
import subprocess
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

if sys.platform == "win32":
    import _winapi


class JobError(Exception):
    """Base exception for Win32 Job Object operations."""
    pass


class JobCreationError(JobError):
    """Raised when CreateJobObjectW or CreateProcess fails."""
    pass


class JobLimitError(JobError):
    """Raised when SetInformationJobObject fails or invalid limits are configured."""
    pass


class JobAssignmentError(JobError):
    """Raised when AssignProcessToJobObject or IsProcessInJob fails."""
    pass


class JobClosedError(JobError):
    """Raised when operating on a closed Job Object or Process."""
    pass


class JobPlatformError(JobError):
    """Raised when attempting to use Win32JobManager on non-Windows platforms."""
    pass


@dataclass(frozen=True)
class JobLimits:
    kill_on_close: bool = True
    max_processes: Optional[int] = None
    max_memory_bytes: Optional[int] = None

    def __post_init__(self) -> None:
        if not self.kill_on_close:
            raise ValueError("kill_on_close must be True and cannot be disabled")

        if self.max_processes is not None:
            if isinstance(self.max_processes, bool) or not isinstance(self.max_processes, int) or self.max_processes <= 0:
                raise ValueError(f"max_processes must be a positive integer, got {self.max_processes!r}")

        if self.max_memory_bytes is not None:
            if isinstance(self.max_memory_bytes, bool) or not isinstance(self.max_memory_bytes, int) or self.max_memory_bytes <= 0:
                raise ValueError(f"max_memory_bytes must be a positive integer, got {self.max_memory_bytes!r}")


@dataclass(frozen=True)
class JobExecutionResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    output_truncated: bool
    duration_ms: int
    sandbox_enabled: bool = False
    sandbox_type: str | None = None
    appcontainer_sid: str | None = None
    job_object: bool = True
    cancelled: bool = False

    @property
    def status(self) -> Any:
        from ada.tools.execution.types import ExecutionStatus
        if self.cancelled:
            return ExecutionStatus.CANCELLED
        if self.timed_out:
            return ExecutionStatus.TIMED_OUT
        return ExecutionStatus.COMPLETED


# Canonical alias for physical process execution result
ExecutionResult = JobExecutionResult


# Win32 Constants and Structures (Windows only)
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200

JobObjectExtendedLimitInformation = 9
CREATE_SUSPENDED = 0x00000004
HANDLE_FLAG_INHERIT = 0x00000001
CREATE_UNICODE_ENVIRONMENT = 0x00000400
EXTENDED_STARTUPINFO_PRESENT = 0x00080000


if sys.platform == "win32":
    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE

    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL

    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

    kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel32.IsProcessInJob.restype = wintypes.BOOL

    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD

    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL

    kernel32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    kernel32.SetHandleInformation.restype = wintypes.BOOL

    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateJobObject.restype = wintypes.BOOL

    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL


class Win32JobProcess:
    """Represents a process contained within a Win32JobManager."""

    def __init__(
        self,
        pid: int,
        tid: int,
        process_handle: int,
        thread_handle: int,
        job_manager: "Win32JobManager",
    ) -> None:
        self._pid = pid
        self._tid = tid
        self._process_handle: Optional[int] = process_handle
        self._thread_handle: Optional[int] = thread_handle
        self._job_manager = job_manager
        self._closed: bool = False

    @property
    def pid(self) -> int:
        return self._pid

    @property
    def tid(self) -> int:
        return self._tid

    @property
    def process_handle(self) -> Optional[int]:
        if self._closed:
            return None
        return self._process_handle

    @property
    def thread_handle(self) -> Optional[int]:
        if self._closed:
            return None
        return self._thread_handle

    @property
    def is_closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """Closes process and thread handles idempotently."""
        if self._closed:
            return

        self._closed = True

        if self._thread_handle:
            try:
                kernel32.CloseHandle(self._thread_handle)
            except Exception:
                pass
            self._thread_handle = None

        if self._process_handle:
            try:
                kernel32.CloseHandle(self._process_handle)
            except Exception:
                pass
            self._process_handle = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


class Win32JobManager:
    """Manages Windows Job Objects for process containment."""

    def __init__(self, limits: Optional[JobLimits] = None) -> None:
        if sys.platform != "win32":
            raise JobPlatformError("Win32JobManager is only supported on Windows platforms")

        self._limits = limits or JobLimits()
        self._closed = False

        job_handle = kernel32.CreateJobObjectW(None, None)
        err = ctypes.get_last_error() if not job_handle else 0

        if not job_handle:
            raise JobCreationError(f"CreateJobObjectW failed with Win32 Error: {err}")

        self._handle: Optional[int] = job_handle

        try:
            self._apply_limits()
        except Exception:
            self.close()
            raise

    @property
    def handle(self) -> Optional[int]:
        if self._closed:
            return None
        return self._handle

    @property
    def limits(self) -> JobLimits:
        return self._limits

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _apply_limits(self) -> None:
        if self._closed or self._handle is None:
            raise JobClosedError("Cannot apply limits to a closed Job Object")

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

        if self._limits.max_processes is not None:
            limit_flags |= JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            info.BasicLimitInformation.ActiveProcessLimit = self._limits.max_processes

        if self._limits.max_memory_bytes is not None:
            limit_flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
            info.JobMemoryLimit = self._limits.max_memory_bytes

        info.BasicLimitInformation.LimitFlags = limit_flags

        res = kernel32.SetInformationJobObject(
            self._handle,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        err = ctypes.get_last_error() if not res else 0

        if not res:
            raise JobLimitError(f"SetInformationJobObject failed with Win32 Error: {err}")

    def assign_process_handle(self, process_handle: int) -> None:
        """Assigns an existing process handle to the Job Object and verifies membership."""
        if self._closed or self._handle is None:
            raise JobClosedError("Cannot assign process to a closed Job Object")

        res_assign = kernel32.AssignProcessToJobObject(self._handle, process_handle)
        err_assign = ctypes.get_last_error() if not res_assign else 0
        if not res_assign:
            raise JobAssignmentError(
                f"Failed to assign process handle {process_handle} to Job Object (Win32 Error: {err_assign})"
            )

        in_job = wintypes.BOOL(False)
        res_verify = kernel32.IsProcessInJob(process_handle, self._handle, ctypes.byref(in_job))
        err_verify = ctypes.get_last_error() if not res_verify else 0
        if not res_verify or not in_job.value:
            raise JobAssignmentError(
                f"Verification failed: Process handle {process_handle} is not in Job Object (Win32 Error: {err_verify})"
            )

    def execute_process(
        self,
        executable: str,
        arguments: Optional[list[str]] = None,
        cwd: Optional[Path] = None,
        env: Optional[dict[str, str]] = None,
        timeout_seconds: float = 30.0,
        max_output_chars: int = 100_000,
        sandbox: Optional[Any] = None,
        cancellation_signal: Optional[Any] = None,
    ) -> JobExecutionResult:
        """
        Executes a process confined within the Job Object and optionally under an AppContainer sandbox.
        Maintains strict fail-closed guarantees across all creation and assignment stages.
        """
        if sys.platform != "win32":
            raise JobPlatformError("Win32JobManager process execution is only supported on Windows platforms")

        if self._closed or self._handle is None:
            raise JobClosedError("Cannot execute process in a closed Job Object")

        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive (> 0)")

        if max_output_chars <= 0:
            raise ValueError("max_output_chars must be positive (> 0)")

        # Pre-execution cancellation check: prevent process spawn if cancellation is already active
        is_pre_cancelled = False
        if cancellation_signal is not None:
            if hasattr(cancellation_signal, "is_requested") and callable(cancellation_signal.is_requested):
                is_pre_cancelled = cancellation_signal.is_requested()
            elif hasattr(cancellation_signal, "is_cancelled") and callable(cancellation_signal.is_cancelled):
                is_pre_cancelled = cancellation_signal.is_cancelled()

        if is_pre_cancelled:
            sb_enabled = bool(sandbox and getattr(sandbox, "is_prepared", False))
            sb_type = "appcontainer+job" if sb_enabled else "job"
            sb_sid = getattr(sandbox, "sid_string", None) if sb_enabled else None
            return JobExecutionResult(
                exit_code=1,
                stdout="",
                stderr="",
                timed_out=False,
                output_truncated=False,
                duration_ms=0,
                sandbox_enabled=sb_enabled,
                sandbox_type=sb_type,
                appcontainer_sid=sb_sid,
                job_object=True,
                cancelled=True,
            )

        cmd_line = subprocess.list2cmdline([executable, *(arguments or [])])

        cwd_str = str(cwd) if cwd is not None else None

        # Step 1: Create I/O Pipes
        try:
            r_in, w_in = _winapi.CreatePipe(None, 0)
            r_out, w_out = _winapi.CreatePipe(None, 0)
            r_err, w_err = _winapi.CreatePipe(None, 0)
            if not kernel32.SetHandleInformation(r_in, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT):
                raise JobError("Failed to set handle inheritance for stdin pipe")
            if not kernel32.SetHandleInformation(w_out, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT):
                raise JobError("Failed to set handle inheritance for stdout pipe")
            if not kernel32.SetHandleInformation(w_err, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT):
                raise JobError("Failed to set handle inheritance for stderr pipe")
            _winapi.CloseHandle(w_in)
        except Exception as e:
            raise JobError(f"Failed to create I/O pipes: {e}") from e

        # Prepare Environment Block
        env_buf = None
        if env is not None:
            env_str = "".join(f"{k}={v}\0" for k, v in sorted(env.items())) + "\0"
            env_buf = ctypes.create_unicode_buffer(env_str)
            env_ptr = ctypes.byref(env_buf)
        else:
            env_ptr = None

        # Fail closed cleanup for execution setup
        def cleanup_failed_setup(hp_val=None, ht_val=None):
            if hp_val:
                try:
                    kernel32.TerminateProcess(hp_val, 1)
                except Exception:
                    pass
                try:
                    kernel32.CloseHandle(hp_val)
                except Exception:
                    pass
            if ht_val:
                try:
                    kernel32.CloseHandle(ht_val)
                except Exception:
                    pass
            for h in (r_in, w_out, w_err, r_out, r_err):
                try:
                    kernel32.CloseHandle(h)
                except Exception:
                    pass
            if sandbox:
                try:
                    sandbox.cleanup()
                except Exception:
                    pass

        # Helper to launch process suspended
        def _launch_suspended(si_ptr, extra_flags: int = 0) -> tuple[int, int, int, int]:
            creation_flags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | extra_flags
            pi = PROCESS_INFORMATION()

            res = kernel32.CreateProcessW(
                executable,
                cmd_line,
                None,
                None,
                True,
                creation_flags,
                env_ptr,
                cwd_str,
                si_ptr,
                ctypes.byref(pi),
            )
            err = ctypes.get_last_error() if not res else 0

            if not res:
                raise JobCreationError(
                    f"CreateProcessW failed for '{executable}' (Win32 Error: {err})"
                )
            return pi.hProcess, pi.hThread, pi.dwProcessId, pi.dwThreadId

        # Step 2: Prepare Sandbox & Create Process
        base_si = STARTUPINFOW()
        base_si.cb = ctypes.sizeof(STARTUPINFOW)
        base_si.dwFlags = _winapi.STARTF_USESTDHANDLES
        base_si.hStdInput = r_in
        base_si.hStdOutput = w_out
        base_si.hStdError = w_err

        hp, ht, pid, tid = None, None, None, None

        if sandbox and getattr(sandbox.policy, "enabled", True):
            try:
                sandbox.prepare()
                with sandbox.create_startup_info_ex(base_startup_info=base_si) as (si_ex, flags):
                    hp, ht, pid, tid = _launch_suspended(ctypes.byref(si_ex), flags)
            except Exception as e:
                cleanup_failed_setup(hp, ht)
                if not isinstance(e, JobError):
                    raise JobCreationError(f"Failed preparing or creating sandboxed process: {e}") from e
                raise
        else:
            try:
                hp, ht, pid, tid = _launch_suspended(ctypes.byref(base_si), 0)
            except Exception as e:
                cleanup_failed_setup()
                raise JobCreationError(f"Failed to create suspended process '{executable}': {e}") from e

        # Close parent unused handles immediately
        _winapi.CloseHandle(r_in)
        _winapi.CloseHandle(w_out)
        _winapi.CloseHandle(w_err)

        # Step 3: Assign & Verify Job Membership
        res_assign = kernel32.AssignProcessToJobObject(self._handle, hp)
        err_assign = ctypes.get_last_error() if not res_assign else 0
        if not res_assign:
            cleanup_failed_setup(hp, ht)
            raise JobAssignmentError(
                f"Failed to assign process PID {pid} to Job Object (Win32 Error: {err_assign})"
            )

        in_job = wintypes.BOOL(False)
        res_verify = kernel32.IsProcessInJob(hp, self._handle, ctypes.byref(in_job))
        err_verify = ctypes.get_last_error() if not res_verify else 0
        if not res_verify or not in_job.value:
            cleanup_failed_setup(hp, ht)
            raise JobAssignmentError(
                f"Verification failed: Process PID {pid} is not in Job Object (Win32 Error: {err_verify})"
            )

        # Step 4: Resume Thread
        suspend_count = kernel32.ResumeThread(ht)
        err_resume = ctypes.get_last_error() if suspend_count == 0xFFFFFFFF else 0
        if suspend_count == 0xFFFFFFFF:
            cleanup_failed_setup(hp, ht)
            raise JobError(
                f"Failed to resume process thread PID {pid} (Win32 Error: {err_resume})"
            )

        # Reader Threads & Bounded Memory Accumulation
        out_chunks: list[str] = []
        err_chunks: list[str] = []
        out_truncated = [False]
        err_truncated = [False]

        def _reader(r_handle: int, chunks_list: list[str], max_len: int, trunc_flag: list[bool]) -> None:
            collected_len = 0
            while True:
                try:
                    buf, err = _winapi.ReadFile(r_handle, 4096)
                except OSError:
                    break
                if not buf:
                    break
                text = buf.decode("utf-8", errors="replace")
                if collected_len < max_len:
                    available = max_len - collected_len
                    chunks_list.append(text[:available])
                    collected_len += len(text[:available])
                    if len(text) > available:
                        trunc_flag[0] = True
                else:
                    trunc_flag[0] = True

        t_out = threading.Thread(
            target=_reader,
            args=(r_out, out_chunks, max_output_chars, out_truncated),
            daemon=True,
        )
        t_err = threading.Thread(
            target=_reader,
            args=(r_err, err_chunks, max_output_chars, err_truncated),
            daemon=True,
        )

        t_out.start()
        t_err.start()

        # Step 5: Wait with Timeout or Cancellation
        cancelled_by_signal = [False]
        def _on_cancel_job():
            cancelled_by_signal[0] = True
            try:
                kernel32.TerminateJobObject(self._handle, 1)
            except Exception:
                pass

        if cancellation_signal and hasattr(cancellation_signal, "register_callback"):
            cancellation_signal.register_callback(_on_cancel_job)

        started_at = time.monotonic()
        timeout_ms = int(timeout_seconds * 1000)
        wait_res = _winapi.WaitForSingleObject(hp, timeout_ms)
        duration_ms = int((time.monotonic() - started_at) * 1000)

        timed_out = (wait_res == _winapi.WAIT_TIMEOUT)

        if timed_out:
            kernel32.TerminateJobObject(self._handle, 1)
            _winapi.WaitForSingleObject(hp, 5000)

        # Retrieve exit code
        exit_code_var = wintypes.DWORD()
        res_exit = kernel32.GetExitCodeProcess(hp, ctypes.byref(exit_code_var))
        exit_code = exit_code_var.value if res_exit else (1 if timed_out else -1)

        # Step 6: Cleanup Handles & Join Reader Threads
        _winapi.CloseHandle(r_out)
        _winapi.CloseHandle(r_err)

        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

        _winapi.CloseHandle(ht)
        _winapi.CloseHandle(hp)

        if cancellation_signal and hasattr(cancellation_signal, "unregister_callback"):
            cancellation_signal.unregister_callback(_on_cancel_job)

        sb_enabled = bool(sandbox and getattr(sandbox, "is_prepared", False))
        sb_type = "appcontainer+job" if sb_enabled else "job"
        sb_sid = getattr(sandbox, "sid_string", None) if sb_enabled else None

        is_cancelled = cancelled_by_signal[0] or (cancellation_signal and hasattr(cancellation_signal, "is_requested") and cancellation_signal.is_requested())
        if is_cancelled:
            timed_out = False

        return JobExecutionResult(
            exit_code=exit_code if not is_cancelled else 1,
            stdout="".join(out_chunks),
            stderr="".join(err_chunks),
            timed_out=timed_out,
            output_truncated=(out_truncated[0] or err_truncated[0]),
            duration_ms=duration_ms,
            sandbox_enabled=sb_enabled,
            sandbox_type=sb_type,
            appcontainer_sid=sb_sid,
            job_object=True,
            cancelled=is_cancelled,
        )

    spawn_process = execute_process

    def terminate(self, exit_code: int = 1) -> None:
        """Terminates all processes assigned to the Job Object."""
        if self._closed or self._handle is None:
            raise JobClosedError("Cannot terminate a closed Job Object")

        res = kernel32.TerminateJobObject(self._handle, exit_code)
        err = ctypes.get_last_error() if not res else 0
        if not res:
            raise JobError(f"Failed to terminate Job Object (Win32 Error: {err})")

    def close(self) -> None:
        """Closes the Job Object handle idempotently."""
        if self._closed:
            return

        self._closed = True
        h = self._handle
        self._handle = None

        if h:
            res = kernel32.CloseHandle(h)
            err = ctypes.get_last_error() if not res else 0
            if not res:
                pass

    def __enter__(self) -> "Win32JobManager":
        if self._closed:
            raise JobClosedError("Cannot enter context with a closed Job Object")
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
