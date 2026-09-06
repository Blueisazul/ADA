"""
Verification Engine for ADA (Phase 11.5).

Verifies task outcomes and artifacts after execution.
Separates execution success (exit_code == 0) from domain verification pass.
Enforces workspace confinement, path traversal protection, and declarative check specifications.

Does NOT invoke low-level process execution functions directly or mutate Task status.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
import time
import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union

if TYPE_CHECKING:
    from ada.project import Project
    from ada.task import Task
    from ada.executor import TaskExecutor, TaskExecutionResult


class VerificationStatus(Enum):
    """Lifecycle and result states for verification."""
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    ERROR = "ERROR"

    @classmethod
    def from_str(cls, value: Union[str, VerificationStatus]) -> VerificationStatus:
        """Parses a string or enum into a valid VerificationStatus."""
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise TypeError(f"VerificationStatus must be string or VerificationStatus enum, got {type(value).__name__}")
        cleaned = value.strip().upper()
        try:
            return cls[cleaned]
        except KeyError:
            allowed = [s.value for s in cls]
            raise ValueError(f"Invalid VerificationStatus: '{value}'. Allowed: {allowed}") from None


@dataclass(frozen=True)
class VerificationCheckResult:
    """Result of an individual verification check."""
    check_id: str
    name: str
    passed: bool
    required: bool
    details: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serializes VerificationCheckResult to a dictionary."""
        return {
            "check_id": self.check_id,
            "name": self.name,
            "passed": self.passed,
            "required": self.required,
            "details": self.details,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> VerificationCheckResult:
        """Deserializes VerificationCheckResult from a dictionary."""
        return cls(
            check_id=data["check_id"],
            name=data["name"],
            passed=data["passed"],
            required=data.get("required", True),
            details=data.get("details", ""),
            metadata=dict(data.get("metadata", {})),
        )


def _safe_resolve_path(workspace: Path, relative_path: str) -> Path:
    """
    Safely resolves a path relative to workspace root.
    Rejects path traversal, absolute paths outside workspace, and symlinks/junctions resolving outside.
    Raises PermissionError if invalid.
    """
    if not relative_path or not isinstance(relative_path, str) or not relative_path.strip():
        raise ValueError("Relative path must be a non-empty string")

    clean_rel = relative_path.strip()
    target = Path(clean_rel)
    resolved_ws = workspace.resolve()

    if target.is_absolute():
        candidate = target.resolve(strict=False)
    else:
        candidate = (resolved_ws / target).resolve(strict=False)

    if candidate != resolved_ws and resolved_ws not in candidate.parents:
        raise PermissionError(f"Path '{relative_path}' resolves outside workspace '{workspace}'")

    # Symlink / junction traversal check
    if candidate.is_symlink():
        symlink_target = candidate.resolve(strict=False)
        if symlink_target != resolved_ws and resolved_ws not in symlink_target.parents:
            raise PermissionError(f"Symlink target for '{relative_path}' resolves outside workspace")

    return candidate


class BaseVerificationCheck:
    """Base class for all verification checks."""

    def __init__(self, name: str, required: bool = True, check_id: Optional[str] = None) -> None:
        self.name = name
        self.required = required
        self.check_id = check_id or f"chk_{uuid.uuid4().hex[:8]}"

    def run(
        self,
        project: Project,
        task: Task,
        execution_result: Optional[TaskExecutionResult] = None,
        executor: Optional[TaskExecutor] = None,
    ) -> VerificationCheckResult:
        raise NotImplementedError

    def to_dict(self) -> Dict[str, Any]:
        raise NotImplementedError

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> BaseVerificationCheck:
        check_type = data.get("type")
        if check_type == "ExecutionCheck":
            return ExecutionCheck.from_dict(data)
        elif check_type == "FileExistsCheck":
            return FileExistsCheck.from_dict(data)
        elif check_type == "DirectoryExistsCheck":
            return DirectoryExistsCheck.from_dict(data)
        elif check_type == "FileContainsCheck":
            return FileContainsCheck.from_dict(data)
        elif check_type == "CommandCheck":
            return CommandCheck.from_dict(data)
        else:
            raise ValueError(f"Unknown verification check type: '{check_type}'")


class ExecutionCheck(BaseVerificationCheck):
    """Verifies that the task execution completed successfully (exit_code == 0)."""

    def __init__(self, name: str = "Execution Success", required: bool = True, check_id: Optional[str] = None) -> None:
        super().__init__(name=name, required=required, check_id=check_id)

    def run(
        self,
        project: Project,
        task: Task,
        execution_result: Optional[TaskExecutionResult] = None,
        executor: Optional[TaskExecutor] = None,
    ) -> VerificationCheckResult:
        if execution_result is None:
            return VerificationCheckResult(
                check_id=self.check_id,
                name=self.name,
                passed=False,
                required=self.required,
                details="No execution result provided",
            )

        passed = execution_result.success and execution_result.exit_code == 0 and not execution_result.timed_out
        details = (
            f"Execution exit code {execution_result.exit_code}"
            if passed
            else f"Execution failed (exit_code={execution_result.exit_code}, timed_out={execution_result.timed_out}, error={execution_result.error})"
        )

        return VerificationCheckResult(
            check_id=self.check_id,
            name=self.name,
            passed=passed,
            required=self.required,
            details=details,
            metadata={"exit_code": execution_result.exit_code, "timed_out": execution_result.timed_out},
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "ExecutionCheck",
            "name": self.name,
            "required": self.required,
            "check_id": self.check_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ExecutionCheck:
        return cls(
            name=data.get("name", "Execution Success"),
            required=data.get("required", True),
            check_id=data.get("check_id"),
        )


class FileExistsCheck(BaseVerificationCheck):
    """Verifies that a specific file exists within the project workspace."""

    def __init__(self, relative_path: str, name: Optional[str] = None, required: bool = True, check_id: Optional[str] = None) -> None:
        chk_name = name or f"File Exists: {relative_path}"
        super().__init__(name=chk_name, required=required, check_id=check_id)
        self.relative_path = relative_path

    def run(
        self,
        project: Project,
        task: Task,
        execution_result: Optional[TaskExecutionResult] = None,
        executor: Optional[TaskExecutor] = None,
    ) -> VerificationCheckResult:
        try:
            target_path = _safe_resolve_path(project.workspace, self.relative_path)
            passed = target_path.exists() and target_path.is_file()
            details = f"File '{self.relative_path}' exists" if passed else f"File '{self.relative_path}' missing or not a file"
        except Exception as err:
            passed = False
            details = f"Path error: {err}"

        return VerificationCheckResult(
            check_id=self.check_id,
            name=self.name,
            passed=passed,
            required=self.required,
            details=details,
            metadata={"relative_path": self.relative_path},
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "FileExistsCheck",
            "relative_path": self.relative_path,
            "name": self.name,
            "required": self.required,
            "check_id": self.check_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> FileExistsCheck:
        return cls(
            relative_path=data["relative_path"],
            name=data.get("name"),
            required=data.get("required", True),
            check_id=data.get("check_id"),
        )


class DirectoryExistsCheck(BaseVerificationCheck):
    """Verifies that a specific directory exists within the project workspace."""

    def __init__(self, relative_path: str, name: Optional[str] = None, required: bool = True, check_id: Optional[str] = None) -> None:
        chk_name = name or f"Directory Exists: {relative_path}"
        super().__init__(name=chk_name, required=required, check_id=check_id)
        self.relative_path = relative_path

    def run(
        self,
        project: Project,
        task: Task,
        execution_result: Optional[TaskExecutionResult] = None,
        executor: Optional[TaskExecutor] = None,
    ) -> VerificationCheckResult:
        try:
            target_path = _safe_resolve_path(project.workspace, self.relative_path)
            passed = target_path.exists() and target_path.is_dir()
            details = f"Directory '{self.relative_path}' exists" if passed else f"Directory '{self.relative_path}' missing or not a directory"
        except Exception as err:
            passed = False
            details = f"Path error: {err}"

        return VerificationCheckResult(
            check_id=self.check_id,
            name=self.name,
            passed=passed,
            required=self.required,
            details=details,
            metadata={"relative_path": self.relative_path},
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "DirectoryExistsCheck",
            "relative_path": self.relative_path,
            "name": self.name,
            "required": self.required,
            "check_id": self.check_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> DirectoryExistsCheck:
        return cls(
            relative_path=data["relative_path"],
            name=data.get("name"),
            required=data.get("required", True),
            check_id=data.get("check_id"),
        )


class FileContainsCheck(BaseVerificationCheck):
    """Verifies that a file in workspace contains expected content."""

    def __init__(self, relative_path: str, expected_content: str, name: Optional[str] = None, required: bool = True, check_id: Optional[str] = None) -> None:
        chk_name = name or f"File Contains: {relative_path}"
        super().__init__(name=chk_name, required=required, check_id=check_id)
        self.relative_path = relative_path
        self.expected_content = expected_content

    def run(
        self,
        project: Project,
        task: Task,
        execution_result: Optional[TaskExecutionResult] = None,
        executor: Optional[TaskExecutor] = None,
    ) -> VerificationCheckResult:
        try:
            target_path = _safe_resolve_path(project.workspace, self.relative_path)
            if not target_path.exists() or not target_path.is_file():
                passed = False
                details = f"File '{self.relative_path}' does not exist"
            else:
                content = target_path.read_text(encoding="utf-8", errors="replace")
                passed = self.expected_content in content
                details = (
                    f"File '{self.relative_path}' contains expected marker"
                    if passed
                    else f"File '{self.relative_path}' missing expected text '{self.expected_content[:40]}...'"
                )
        except Exception as err:
            passed = False
            details = f"Content check error: {err}"

        return VerificationCheckResult(
            check_id=self.check_id,
            name=self.name,
            passed=passed,
            required=self.required,
            details=details,
            metadata={"relative_path": self.relative_path},
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "FileContainsCheck",
            "relative_path": self.relative_path,
            "expected_content": self.expected_content,
            "name": self.name,
            "required": self.required,
            "check_id": self.check_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> FileContainsCheck:
        return cls(
            relative_path=data["relative_path"],
            expected_content=data["expected_content"],
            name=data.get("name"),
            required=data.get("required", True),
            check_id=data.get("check_id"),
        )


class CommandCheck(BaseVerificationCheck):
    """Verifies task by executing a verification command through the TaskExecutor layer."""

    def __init__(self, command: Union[List[str], Tuple[str, ...], str], name: Optional[str] = None, required: bool = True, timeout_seconds: float = 30.0, check_id: Optional[str] = None) -> None:
        cmd_tuple = tuple(command.split()) if isinstance(command, str) else tuple(command)
        chk_name = name or f"Command Check: {' '.join(cmd_tuple)}"
        super().__init__(name=chk_name, required=required, check_id=check_id)
        self.command = cmd_tuple
        self.timeout_seconds = timeout_seconds

    def run(
        self,
        project: Project,
        task: Task,
        execution_result: Optional[TaskExecutionResult] = None,
        executor: Optional[TaskExecutor] = None,
    ) -> VerificationCheckResult:
        if executor is None:
            from ada.executor import TaskExecutor
            executor = TaskExecutor()

        # To execute a verification command safely via TaskExecutor, we create a temporary verification task
        # in READY status or temporarily set task to READY if caller approves
        from ada.task import Task, TaskStatus
        temp_task = Task.create(project_id=project.project_id, title=f"Verification Cmd: {self.name}")
        temp_task.set_status(TaskStatus.READY)

        try:
            res = executor.execute(
                project=project,
                task=temp_task,
                request=list(self.command),
            )
            passed = res.success and res.exit_code == 0
            details = f"Verification command exit code {res.exit_code}" if passed else f"Verification command failed (exit_code={res.exit_code}, error={res.error})"
        except Exception as err:
            passed = False
            details = f"Verification command execution error: {err}"

        return VerificationCheckResult(
            check_id=self.check_id,
            name=self.name,
            passed=passed,
            required=self.required,
            details=details,
            metadata={"command": list(self.command)},
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": "CommandCheck",
            "command": list(self.command),
            "name": self.name,
            "required": self.required,
            "timeout_seconds": self.timeout_seconds,
            "check_id": self.check_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> CommandCheck:
        return cls(
            command=data["command"],
            name=data.get("name"),
            required=data.get("required", True),
            timeout_seconds=data.get("timeout_seconds", 30.0),
            check_id=data.get("check_id"),
        )


class VerificationSpec:
    """Declarative specification containing a set of verification checks."""

    def __init__(self, checks: Optional[List[BaseVerificationCheck]] = None) -> None:
        self._checks: List[BaseVerificationCheck] = list(checks or [])

    @property
    def checks(self) -> List[BaseVerificationCheck]:
        return list(self._checks)

    def add_check(self, check: BaseVerificationCheck) -> None:
        if not isinstance(check, BaseVerificationCheck):
            raise TypeError(f"Expected BaseVerificationCheck instance, got {type(check).__name__}")
        self._checks.append(check)

    def to_dict(self) -> Dict[str, Any]:
        return {"checks": [c.to_dict() for c in self._checks]}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> VerificationSpec:
        checks_data = data.get("checks", [])
        checks = [BaseVerificationCheck.from_dict(cd) for cd in checks_data]
        return cls(checks=checks)


class VerificationResult:
    """Structured, serializable result of a task verification."""

    def __init__(
        self,
        task_id: str,
        passed: bool,
        status: Union[str, VerificationStatus],
        summary: str,
        details: str,
        checks: List[Union[VerificationCheckResult, Dict[str, Any]]],
        started_at: Optional[str] = None,
        finished_at: Optional[str] = None,
        duration_ms: int = 0,
        error: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.task_id = task_id
        self.passed = bool(passed)
        self.status = VerificationStatus.from_str(status)
        self.summary = summary
        self.details = details

        parsed_checks: List[VerificationCheckResult] = []
        for c in checks:
            if isinstance(c, VerificationCheckResult):
                parsed_checks.append(c)
            elif isinstance(c, dict):
                parsed_checks.append(VerificationCheckResult.from_dict(c))
        self.checks = parsed_checks

        self.started_at = started_at or now
        self.finished_at = finished_at or now
        self.duration_ms = duration_ms
        self.error = error
        self.metadata = dict(metadata or {})

    def to_dict(self) -> Dict[str, Any]:
        """Serializes VerificationResult to a dictionary."""
        return {
            "task_id": self.task_id,
            "passed": self.passed,
            "status": self.status.value,
            "summary": self.summary,
            "details": self.details,
            "checks": [c.to_dict() for c in self.checks],
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> VerificationResult:
        """Deserializes VerificationResult from a dictionary."""
        return cls(
            task_id=data["task_id"],
            passed=data["passed"],
            status=data["status"],
            summary=data.get("summary", ""),
            details=data.get("details", ""),
            checks=data.get("checks", []),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            duration_ms=data.get("duration_ms", 0),
            error=data.get("error"),
            metadata=dict(data.get("metadata", {})),
        )


class VerificationEngine:
    """
    Independent Verification Manager for ADA.
    Verifies task outputs against declarative VerificationSpecs using deterministic checks.
    Does NOT mutate Task status, retry tasks automatically, or call low-level process functions.
    """

    def __init__(self, executor: Optional[TaskExecutor] = None) -> None:
        self._executor = executor

    def verify(
        self,
        project: Project,
        task: Task,
        execution_result: Optional[TaskExecutionResult] = None,
        spec: Optional[VerificationSpec] = None,
        **kwargs: Any,
    ) -> VerificationResult:
        """
        Verifies task output against a VerificationSpec.
        """
        started_at = datetime.now(timezone.utc).isoformat()
        start_mono = time.monotonic()

        if project is None or not hasattr(project, "workspace"):
            raise ValueError("Invalid Project instance")
        if task is None or not hasattr(task, "task_id"):
            raise ValueError("Invalid Task instance")
        if task.project_id != project.project_id:
            raise ValueError(f"Task project_id '{task.project_id}' does not match Project '{project.project_id}'")

        actual_spec = spec
        if actual_spec is None:
            if execution_result is not None:
                actual_spec = VerificationSpec(checks=[ExecutionCheck()])
            else:
                actual_spec = VerificationSpec(checks=[])

        check_results: List[VerificationCheckResult] = []
        error_msg: Optional[str] = None

        for chk in actual_spec.checks:
            try:
                res = chk.run(
                    project=project,
                    task=task,
                    execution_result=execution_result,
                    executor=self._executor,
                )
            except Exception as ex:
                res = VerificationCheckResult(
                    check_id=getattr(chk, "check_id", "chk_err"),
                    name=getattr(chk, "name", "Check Error"),
                    passed=False,
                    required=getattr(chk, "required", True),
                    details=f"Check raised exception: {ex}",
                    metadata={"error": str(ex)},
                )
            check_results.append(res)

        required_checks = [c for c in check_results if c.required]
        if not required_checks and not check_results:
            overall_passed = True
            summary = "No verification checks specified."
        else:
            if required_checks:
                overall_passed = all(c.passed for c in required_checks)
            else:
                overall_passed = all(c.passed for c in check_results)

            passed_count = sum(1 for c in check_results if c.passed)
            total_count = len(check_results)
            summary = f"{passed_count}/{total_count} verification checks passed."

        finished_at = datetime.now(timezone.utc).isoformat()
        duration_ms = int((time.monotonic() - start_mono) * 1000)

        overall_status = VerificationStatus.PASSED if overall_passed else VerificationStatus.FAILED

        details_lines = [f"- [PASS if c.passed else FAIL] {c.name}: {c.details}" for c in check_results]
        details_str = "\n".join(details_lines)

        return VerificationResult(
            task_id=task.task_id,
            passed=overall_passed,
            status=overall_status,
            summary=summary,
            details=details_str,
            checks=check_results,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
            error=error_msg,
            metadata={
                "project_id": project.project_id,
                "total_checks": len(check_results),
                "required_checks": len(required_checks),
            },
        )
