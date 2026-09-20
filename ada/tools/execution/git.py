import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ada.security.capabilities import Capability
from ada.security.git_policy import GitPolicyError, validate_git_operation
from ada.security.permissions import Policy


_SENSITIVE_PATH = re.compile(r"(?:^|[\s/])(?:\.env(?:\..*)?|.*(?:secret|credential|token|password).*|.*\.pem|.*\.key)$", re.IGNORECASE)
_SENSITIVE_CONTENT = re.compile(r"(?i)(?:api[_-]?key|authorization|bearer|password|secret|token)\s*[=:]\s*[^\s]+|-----BEGIN [A-Z ]+PRIVATE KEY-----")


class GitExecutionError(RuntimeError):
    def __init__(self, message: str, metadata: dict[str, object] | None = None):
        super().__init__(message)
        self.metadata = metadata or {}

    def audit_metadata(self) -> dict[str, object]:
        return self.metadata


@dataclass(frozen=True)
class GitResult:
    operation: str
    workspace: str
    branch: str
    output: str
    returncode: int
    duration_ms: int
    sensitive_content: bool = False

    def __str__(self) -> str:
        return self.output

    def audit_metadata(self) -> dict[str, object]:
        return {"operation": self.operation, "workspace": self.workspace, "branch": self.branch, "exit_code": self.returncode, "duration_ms": self.duration_ms, "sensitive_content_redacted": self.sensitive_content}


def _sanitize_git_output(text: str, max_chars: int) -> tuple[str, bool]:
    sensitive = bool(_SENSITIVE_CONTENT.search(text)) or bool(_SENSITIVE_PATH.search(text))
    sanitized = _SENSITIVE_CONTENT.sub("[REDACTED]", text)
    if len(sanitized) > max_chars:
        sanitized = sanitized[:max_chars] + "\n[OUTPUT TRUNCATED]"
    return sanitized, sensitive


class GitTool:
    def __init__(self, workspace: Path, policy: Policy, timeout: float = 30.0, max_output_chars: int = 20_000):
        self.workspace = workspace.resolve()
        self.policy = policy
        self.timeout = timeout
        self.max_output_chars = max_output_chars

    def execute(self, operation: str, limit: int = 10, name: str | None = None) -> GitResult:
        if not self.policy.allows(Capability.USE_GIT):
            raise PermissionError("Git capability is disabled")
        validate_git_operation(operation, name)
        self._validate_repository()
        args = {
            "status": ["status", "--short"],
            "diff": ["diff", "--no-ext-diff"],
            "diff_stat": ["diff", "--stat", "--no-ext-diff"],
            "branch": ["branch", "--show-current"],
            "log": ["log", f"-{max(1, min(limit, 50))}", "--oneline", "--decorate"],
            "create_branch": ["branch", name or ""],
        }[operation]
        return self._run(operation, args)

    def _validate_repository(self) -> None:
        completed = self._run_process(["rev-parse", "--show-toplevel"])
        if completed.returncode != 0:
            raise GitExecutionError("Workspace is not a Git repository", {"operation": "validate_repository", "workspace": str(self.workspace), "exit_code": completed.returncode})
        repo_root = Path(completed.stdout.strip()).resolve()
        if repo_root != self.workspace:
            raise GitExecutionError("Git repository root must equal the authorized workspace", {"operation": "validate_repository", "workspace": str(self.workspace), "repository": str(repo_root), "exit_code": 0})

    def _run(self, operation: str, args: list[str]) -> GitResult:
        started = time.monotonic()
        completed = self._run_process(args)
        duration_ms = int((time.monotonic() - started) * 1000)
        branch = self._current_branch() if operation != "branch" else (completed.stdout.strip() or "(detached)")
        output, sensitive = _sanitize_git_output((completed.stdout + completed.stderr).strip(), self.max_output_chars)
        if completed.returncode != 0:
            raise GitExecutionError(f"Git {operation} failed: {output or 'unknown error'}", {"operation": operation, "workspace": str(self.workspace), "branch": branch, "exit_code": completed.returncode, "duration_ms": duration_ms, "sensitive_content_redacted": sensitive})
        return GitResult(operation, str(self.workspace), branch, output, completed.returncode, duration_ms, sensitive)

    def _current_branch(self) -> str:
        completed = self._run_process(["branch", "--show-current"])
        return completed.stdout.strip() if completed.returncode == 0 and completed.stdout.strip() else "(detached)"

    def _run_process(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        """
        Executes git executable under HOST_CONTAINED mode with Win32 Job Object limits.

        Substrate Contract Note:
        - Git operates in HOST_CONTAINED mode because Windows Git dependencies (DLLs in Program Files)
          cannot run inside AppContainer without system-wide ACL modifications.
        - NetworkMode.DENY specified in ExecutionSpec is a declarative requirement and is NOT
          physically enforced at the OS level by the HOST_CONTAINED substrate.
        """
        if sys.platform == "win32":
            from ada.tools.execution.sandbox_manager import SandboxManager, ExecutionSpec
            from ada.tools.execution.sandbox import NetworkMode

            from ada.tools.execution.types import ExecutionMode

            git_executable = shutil.which("git")
            if not git_executable:
                raise GitExecutionError(
                    "Git executable is not available in environment",
                    {"operation": args[0] if args else "unknown", "workspace": str(self.workspace), "error": "executable_not_found"},
                )
            try:
                exec_spec = ExecutionSpec(
                    executable=git_executable,
                    arguments=tuple(args),
                    cwd=self.workspace,
                    env=None,
                    timeout_seconds=self.timeout,
                    max_output_chars=self.max_output_chars,
                    network_mode=NetworkMode.DENY,
                    execution_mode=ExecutionMode.HOST_CONTAINED,
                )
                manager = SandboxManager()
                res = manager.execute(exec_spec)

                if res.timed_out:
                    raise GitExecutionError(
                        f"Git command timed out after {self.timeout:g}s",
                        {"operation": args[0] if args else "unknown", "workspace": str(self.workspace), "error": "timeout"},
                    )
                return subprocess.CompletedProcess(["git", *args], res.exit_code, res.stdout, res.stderr)
            except GitExecutionError:
                raise
            except Exception as error:
                raise GitExecutionError(
                    f"Git execution failed: {error}",
                    {"operation": args[0] if args else "unknown", "workspace": str(self.workspace), "error": str(error)},
                ) from error
        else:
            try:
                return subprocess.run(["git", *args], cwd=self.workspace, capture_output=True, text=True, timeout=self.timeout, check=False)
            except subprocess.TimeoutExpired as error:
                raise GitExecutionError(
                    f"Git command timed out after {self.timeout:g}s",
                    {"operation": args[0] if args else "unknown", "workspace": str(self.workspace), "error": "timeout"},
                ) from error


def git(workspace: Path, policy: Policy, command_str: str) -> str:
    from ada.security.git_policy import validate_git_command
    validate_git_command(command_str)
    raise GitPolicyError("Arbitrary git helper command is disabled; use GitTool")
