"""
Multiplatform ExecutionSubstrate backends for ADA (Phase 1.2-C).

Provides a unified, fail-closed OS process containment boundary across Windows and Linux:
- WindowsSandboxSubstrate: AppContainer + Win32 Job Object + temporary workspace ACE.
- LinuxSandboxSubstrate:
    * SANDBOXED: bubblewrap (bwrap) namespace isolation (fail-closed if bwrap is absent).
    * HOST_CONTAINED: POSIX process group containment + resource.setrlimit + cooperative cancellation.

100% OSS / stdlib-only Python implementation with zero external SaaS or paid dependencies.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import logging
import os
from pathlib import Path, PurePosixPath
import shutil
import signal
import subprocess
import sys
import time
from typing import Any, Callable, Optional, TYPE_CHECKING

from ada.tools.execution.job import JobExecutionResult, JobLimits, Win32JobManager
from ada.tools.execution.sandbox import (
    AppContainerSandbox,
    IsolationProfile,
    NetworkMode,
    SandboxConfigurationError,
)
from ada.tools.execution.types import ExecutionMode

if TYPE_CHECKING:
    from ada.tools.execution.sandbox_manager import ExecutionSpec

logger = logging.getLogger(__name__)


def _is_cancelled(cancellation_signal: Any) -> bool:
    if cancellation_signal is None:
        return False
    if hasattr(cancellation_signal, "is_requested") and callable(cancellation_signal.is_requested):
        return bool(cancellation_signal.is_requested())
    if hasattr(cancellation_signal, "is_cancelled") and callable(cancellation_signal.is_cancelled):
        return bool(cancellation_signal.is_cancelled())
    return False


def _truncate_output(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


class ExecutionSubstrate(ABC):
    """Canonical multiplatform physical process execution contract."""

    @abstractmethod
    def execute(self, spec: "ExecutionSpec", cancellation_signal: Any = None) -> JobExecutionResult:
        """Executes an external process under OS containment and fail-closed policies."""
        raise NotImplementedError


class WindowsSandboxSubstrate(ExecutionSubstrate):
    """
    Windows physical execution substrate combining AppContainer isolation,
    temporary workspace ACL grants, and Win32 Job Object containment.
    """

    def execute(self, spec: "ExecutionSpec", cancellation_signal: Any = None) -> JobExecutionResult:
        if sys.platform != "win32":
            raise NotImplementedError("WindowsSandboxSubstrate requires Windows (win32)")

        canc_sig = cancellation_signal if cancellation_signal is not None else spec.cancellation_signal

        profile = IsolationProfile(
            execution_mode=spec.execution_mode,
            network_mode=spec.network_mode,
            workspace_root=spec.cwd,
        )

        limits = JobLimits(
            kill_on_close=True,
            max_processes=spec.max_processes,
            max_memory_bytes=spec.max_memory_bytes,
        )

        sandbox = AppContainerSandbox(policy=profile) if profile.enabled else None
        ace_granted = False
        sid_str = None

        try:
            if sandbox:
                sandbox.prepare()
                sid_str = sandbox.sid_string
                if sid_str and spec.cwd.exists() and spec.cwd.is_dir():
                    res_grant = subprocess.run(
                        ["icacls", str(spec.cwd), "/grant", f"*{sid_str}:(OI)(CI)(F)"],
                        capture_output=True,
                        text=True,
                    )
                    if res_grant.returncode == 0:
                        ace_granted = True
                    else:
                        logger.warning("icacls grant returned non-zero exit code: %s", res_grant.stderr)

            with Win32JobManager(limits=limits) as job:
                return job.execute_process(
                    executable=spec.executable,
                    arguments=list(spec.arguments),
                    cwd=spec.cwd,
                    env=spec.env,
                    timeout_seconds=spec.timeout_seconds,
                    max_output_chars=spec.max_output_chars,
                    sandbox=sandbox,
                    cancellation_signal=canc_sig,
                )

        finally:
            if ace_granted and sid_str and spec.cwd.exists():
                try:
                    subprocess.run(
                        ["icacls", str(spec.cwd), "/remove", f"*{sid_str}"],
                        capture_output=True,
                        text=True,
                    )
                except Exception as e:
                    logger.warning("Failed to remove ACE for %s: %s", sid_str, e)

            if sandbox:
                try:
                    sandbox.cleanup()
                except Exception as e:
                    logger.warning("Failed cleaning up sandbox: %s", e)


class LinuxSandboxSubstrate(ExecutionSubstrate):
    """
    Linux OSS physical execution substrate.

    - SANDBOXED: Enforces namespace isolation via bubblewrap (bwrap), including
      --unshare-net when NetworkMode.DENY is requested and writable bind strictly
      confined to spec.cwd. Fails closed with SandboxConfigurationError if bwrap
      is unavailable (never silently degrades to unsandboxed execution).
    - HOST_CONTAINED: Runs in an isolated POSIX process group with RLIMIT_AS /
      RLIMIT_NPROC resource bounds, strict timeout, output truncation, and
      process-group termination (os.killpg) on timeout or cancellation.
    """

    SYSTEM_RO_MOUNTS: tuple[str, ...] = ("/usr", "/bin", "/lib", "/lib64", "/sbin", "/etc")
    FORBIDDEN_BROAD_PREFIXES: frozenset[str] = frozenset({
        "/",
        "/opt",
        "/home",
        "/var",
        "/tmp",
        "/root",
        "/etc",
        "/proc",
        "/dev",
        "/sys",
        "/run",
        "/mnt",
        "/media",
    })

    def __init__(
        self,
        bwrap_binary: str = "bwrap",
        which_fn: Callable[[str], Optional[str]] = shutil.which,
        popen_factory: Callable[..., Any] = subprocess.Popen,
        realpath_fn: Callable[[str], str] = os.path.realpath,
        path_exists_fn: Callable[[str], bool] = os.path.exists,
    ) -> None:
        self._bwrap_binary = bwrap_binary
        self._which = which_fn
        self._popen = popen_factory
        self._realpath = realpath_fn
        self._path_exists = path_exists_fn

    @classmethod
    def _is_covered_by_mount(cls, candidate: str, existing_mounts: tuple[str, ...]) -> bool:
        try:
            cand_p = PurePosixPath(candidate)
        except Exception:
            return True
        for m in existing_mounts:
            if not m or not m.startswith("/"):
                continue
            try:
                mp = PurePosixPath(m)
                if cand_p == mp or mp in cand_p.parents:
                    return True
            except Exception:
                continue
        return False

    @classmethod
    def _extract_minimal_prefix(cls, posix_exec: str) -> Optional[str]:
        """
        Derives the narrowest read-only runtime prefix for an absolute POSIX executable.
        - `/opt/hostedtoolcache/Python/3.12.8/x64/bin/python` -> `/opt/hostedtoolcache/Python/3.12.8/x64`
        - `/home/user/proj/.venv/bin/python` -> `/home/user/proj/.venv`
        Never returns broad host roots (`/`, `/opt`, `/home`, `/var`, `/tmp`, `/root`).
        """
        raw = (posix_exec or "").strip()
        if not raw or not raw.startswith("/"):
            return None
        if ".." in raw.split("/"):
            return None
        p = PurePosixPath(raw)
        parent = p.parent
        prefix = parent.parent if parent.name == "bin" else parent
        prefix_str = str(prefix)
        if prefix_str in cls.FORBIDDEN_BROAD_PREFIXES:
            return None
        if len(prefix.parts) < 3:
            return None
        return prefix_str

    def _resolve_executable_ro_mounts(
        self,
        executable: str,
        ro_mounts: tuple[str, ...],
        cwd_str: str,
    ) -> list[str]:
        """
        Returns minimal, deduplicated read-only mounts needed so `executable` (and its
        symlink target, e.g. a venv pointing to `/opt/hostedtoolcache/...`) is accessible
        inside bubblewrap without broadening access to unrelated host directories.
        """
        raw_exec = (executable or "").strip()
        if not raw_exec or ".." in raw_exec.replace("\\", "/").split("/"):
            return []

        resolved_exec = raw_exec
        if not raw_exec.startswith("/"):
            found = self._which(raw_exec)
            if not found or not str(found).startswith("/"):
                return []
            resolved_exec = str(found)

        if not self._path_exists(resolved_exec):
            return []

        candidate_execs: list[str] = [resolved_exec]
        try:
            real_target = self._realpath(resolved_exec)
            if (
                real_target
                and real_target.startswith("/")
                and real_target != resolved_exec
                and ".." not in real_target.split("/")
                and self._path_exists(real_target)
            ):
                candidate_execs.append(real_target)
        except Exception:
            pass

        cwd_posix = cwd_str.replace("\\", "/")
        extra_mounts: list[str] = []
        covered = tuple(ro_mounts)
        for exec_path in candidate_execs:
            prefix = self._extract_minimal_prefix(exec_path)
            if not prefix:
                continue
            if self._is_covered_by_mount(prefix, covered):
                continue
            if cwd_posix.startswith("/") and self._is_covered_by_mount(prefix, (cwd_posix,)):
                continue
            if prefix not in extra_mounts:
                extra_mounts.append(prefix)
                covered = covered + (prefix,)
        return extra_mounts

    def build_bwrap_command(
        self,
        spec: "ExecutionSpec",
        bwrap_path: str,
        existing_system_paths: Optional[tuple[str, ...]] = None,
    ) -> list[str]:
        """Builds a deterministic bubblewrap command list confining filesystem and network."""
        cwd_str = str(spec.cwd)
        cmd: list[str] = [
            bwrap_path,
            "--die-with-parent",
            "--new-session",
            "--unshare-pid",
        ]
        if spec.network_mode == NetworkMode.DENY:
            cmd.append("--unshare-net")

        ro_mounts = existing_system_paths
        if ro_mounts is None:
            ro_mounts = tuple(p for p in self.SYSTEM_RO_MOUNTS if Path(p).exists())

        # Deduplicate base system ro_mounts while preserving order
        seen_ro: list[str] = []
        for mount_path in ro_mounts:
            if mount_path and mount_path not in seen_ro:
                seen_ro.append(mount_path)

        extra_exec_mounts = self._resolve_executable_ro_mounts(
            spec.executable,
            tuple(seen_ro),
            cwd_str,
        )
        for mount_path in (*seen_ro, *extra_exec_mounts):
            cmd.extend(["--ro-bind", mount_path, mount_path])

        cmd.extend([
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--bind", cwd_str, cwd_str,
            "--chdir", cwd_str,
            "--",
            spec.executable,
            *spec.arguments,
        ])
        return cmd

    def _build_preexec_limits(self, spec: "ExecutionSpec") -> Optional[Callable[[], None]]:
        if sys.platform == "win32":
            return None
        if spec.max_memory_bytes is None and spec.max_processes is None:
            return None

        def _apply_limits() -> None:
            import resource
            if spec.max_memory_bytes is not None:
                resource.setrlimit(resource.RLIMIT_AS, (spec.max_memory_bytes, spec.max_memory_bytes))
            if spec.max_processes is not None and hasattr(resource, "RLIMIT_NPROC"):
                resource.setrlimit(resource.RLIMIT_NPROC, (spec.max_processes, spec.max_processes))

        return _apply_limits

    def _terminate_process_group(self, proc: Any) -> None:
        try:
            if sys.platform != "win32" and hasattr(os, "killpg") and getattr(proc, "pid", None):
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            pass
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def execute(self, spec: "ExecutionSpec", cancellation_signal: Any = None) -> JobExecutionResult:
        canc_sig = cancellation_signal if cancellation_signal is not None else spec.cancellation_signal
        start_mono = time.monotonic()
        is_sandboxed = spec.execution_mode == ExecutionMode.SANDBOXED

        if _is_cancelled(canc_sig):
            return JobExecutionResult(
                exit_code=-1,
                stdout="",
                stderr="Execution cancelled before start.",
                timed_out=False,
                output_truncated=False,
                duration_ms=0,
                sandbox_enabled=is_sandboxed,
                sandbox_type="bubblewrap" if is_sandboxed else "posix_contained",
                job_object=False,
                cancelled=True,
            )

        if is_sandboxed:
            bwrap_path = self._which(self._bwrap_binary)
            if not bwrap_path:
                raise SandboxConfigurationError(
                    f"Linux SANDBOXED execution requires '{self._bwrap_binary}' (bubblewrap), "
                    "which was not found in PATH. Fail-closed: refusing to execute without isolation."
                )
            argv = self.build_bwrap_command(spec, bwrap_path)
            sandbox_type = "bubblewrap"
        else:
            argv = [spec.executable, *spec.arguments]
            sandbox_type = "posix_contained"

        popen_kwargs: dict[str, Any] = {
            "cwd": str(spec.cwd),
            "env": spec.env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if sys.platform != "win32":
            popen_kwargs["start_new_session"] = True
            preexec = self._build_preexec_limits(spec)
            if preexec is not None:
                popen_kwargs["preexec_fn"] = preexec

        proc = self._popen(argv, **popen_kwargs)
        timed_out = False
        cancelled = False
        stdout_raw = ""
        stderr_raw = ""

        deadline = start_mono + spec.timeout_seconds
        poll_step = 0.05

        while True:
            if _is_cancelled(canc_sig):
                cancelled = True
                self._terminate_process_group(proc)
                try:
                    stdout_raw, stderr_raw = proc.communicate(timeout=1.0)
                except Exception:
                    stdout_raw, stderr_raw = "", "Execution cancelled."
                break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                self._terminate_process_group(proc)
                try:
                    stdout_raw, stderr_raw = proc.communicate(timeout=1.0)
                except Exception:
                    stdout_raw, stderr_raw = "", f"Process timed out after {spec.timeout_seconds}s."
                break

            try:
                stdout_raw, stderr_raw = proc.communicate(timeout=min(poll_step, remaining))
                break
            except subprocess.TimeoutExpired:
                continue

        duration_ms = int((time.monotonic() - start_mono) * 1000)
        stdout_text, out_trunc = _truncate_output(stdout_raw or "", spec.max_output_chars)
        stderr_text, err_trunc = _truncate_output(stderr_raw or "", spec.max_output_chars)
        exit_code = -1 if (timed_out or cancelled) else int(proc.returncode if proc.returncode is not None else -1)

        return JobExecutionResult(
            exit_code=exit_code,
            stdout=stdout_text,
            stderr=stderr_text,
            timed_out=timed_out,
            output_truncated=(out_trunc or err_trunc),
            duration_ms=duration_ms,
            sandbox_enabled=is_sandboxed,
            sandbox_type=sandbox_type,
            job_object=False,
            cancelled=cancelled,
        )


def select_substrate(platform: Optional[str] = None) -> ExecutionSubstrate:
    """Selects the canonical OS ExecutionSubstrate for the target platform (fail-closed)."""
    plat = (platform or sys.platform).lower()
    if plat == "win32":
        return WindowsSandboxSubstrate()
    if plat.startswith("linux"):
        return LinuxSandboxSubstrate()
    raise NotImplementedError(
        f"No fail-closed ExecutionSubstrate implemented for platform '{plat}'."
    )
