"""
ADA vNext — Verification Engine
Provides declarative artifact and outcome verification checks, separating execution success from domain validation.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
import time
import uuid
from typing import Any, Dict, List, Optional, Union

from ada.core.models import Project, Task
from ada.security.policy import PathPolicy
from ada.execution.sandbox import AppContainerSandbox, CommandSpec, TaskExecutor, TaskExecutionResult

class VerificationStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    ERROR = "ERROR"

@dataclass
class VerificationCheckResult:
    check_id: str
    name: str
    passed: bool
    required: bool
    details: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_id": self.check_id,
            "name": self.name,
            "passed": self.passed,
            "required": self.required,
            "details": self.details,
            "metadata": dict(self.metadata),
        }

class BaseVerificationCheck:
    def __init__(self, name: str, required: bool = True, check_id: Optional[str] = None) -> None:
        self.check_id = check_id or f"chk_{uuid.uuid4().hex[:8]}"
        self.name = name
        self.required = required

    def run(self, project: Project, task: Task) -> VerificationCheckResult:
        raise NotImplementedError

    def to_dict(self) -> Dict[str, Any]:
        return {"check_id": self.check_id, "name": self.name, "required": self.required, "type": self.__class__.__name__}

class FileExistsCheck(BaseVerificationCheck):
    def __init__(self, relative_path: str, required: bool = True) -> None:
        super().__init__(name=f"File Exists: {relative_path}", required=required)
        self.relative_path = relative_path

    def run(self, project: Project, task: Task) -> VerificationCheckResult:
        try:
            policy = PathPolicy(project.workspace)
            target = policy.validate_path(Path(project.workspace) / self.relative_path)
            passed = target.exists() and target.is_file()
            details = f"File '{self.relative_path}' exists" if passed else f"File '{self.relative_path}' missing or not a file"
        except Exception as ex:
            passed = False
            details = f"Error validating path: {ex}"

        return VerificationCheckResult(
            check_id=self.check_id, name=self.name, passed=passed, required=self.required, details=details
        )

class DirectoryExistsCheck(BaseVerificationCheck):
    def __init__(self, relative_path: str, required: bool = True) -> None:
        super().__init__(name=f"Directory Exists: {relative_path}", required=required)
        self.relative_path = relative_path

    def run(self, project: Project, task: Task) -> VerificationCheckResult:
        try:
            policy = PathPolicy(project.workspace)
            target = policy.validate_path(Path(project.workspace) / self.relative_path)
            passed = target.exists() and target.is_dir()
            details = f"Directory '{self.relative_path}' exists" if passed else f"Directory '{self.relative_path}' missing"
        except Exception as ex:
            passed = False
            details = f"Error validating path: {ex}"

        return VerificationCheckResult(
            check_id=self.check_id, name=self.name, passed=passed, required=self.required, details=details
        )

class FileContainsCheck(BaseVerificationCheck):
    def __init__(self, relative_path: str, marker: str, required: bool = True) -> None:
        super().__init__(name=f"File Contains: {relative_path}", required=required)
        self.relative_path = relative_path
        self.marker = marker

    def run(self, project: Project, task: Task) -> VerificationCheckResult:
        try:
            policy = PathPolicy(project.workspace)
            target = policy.validate_path(Path(project.workspace) / self.relative_path)
            if not target.exists() or not target.is_file():
                return VerificationCheckResult(
                    check_id=self.check_id, name=self.name, passed=False, required=self.required, details=f"File '{self.relative_path}' does not exist"
                )
            with open(target, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            passed = self.marker in content
            details = f"Marker found in '{self.relative_path}'" if passed else f"Marker '{self.marker}' missing in '{self.relative_path}'"
        except Exception as ex:
            passed = False
            details = f"Error checking file content: {ex}"

        return VerificationCheckResult(
            check_id=self.check_id, name=self.name, passed=passed, required=self.required, details=details
        )

class CommandCheck(BaseVerificationCheck):
    def __init__(self, command: List[str], required: bool = True) -> None:
        cmd_str = " ".join(command)
        super().__init__(name=f"Command Check: {cmd_str}", required=required)
        self.command = command

    def run(self, project: Project, task: Task) -> VerificationCheckResult:
        try:
            ws = Path(project.workspace).resolve()
            sandbox = AppContainerSandbox(ws)
            spec = CommandSpec.create(executable=self.command[0], arguments=self.command[1:], workspace=ws)
            exit_code, stdout, stderr, timed_out, cancelled = sandbox.execute_command(spec)

            passed = (exit_code == 0 and not timed_out and not cancelled)
            details = f"Verification command exit code 0" if passed else f"Verification command failed (exit_code={exit_code}, error={stderr or stdout})"
        except Exception as ex:
            passed = False
            details = f"Command check execution error: {ex}"

        return VerificationCheckResult(
            check_id=self.check_id, name=self.name, passed=passed, required=self.required, details=details
        )

class VerificationSpec:
    def __init__(self, checks: Optional[List[BaseVerificationCheck]] = None) -> None:
        self.checks: List[BaseVerificationCheck] = list(checks or [])

    def add_check(self, check: BaseVerificationCheck) -> None:
        self.checks.append(check)

    def to_dict(self) -> Dict[str, Any]:
        return {"checks": [c.to_dict() for c in self.checks]}

@dataclass
class VerificationResult:
    task_id: str
    passed: bool
    status: VerificationStatus
    summary: str
    details: str
    checks: List[VerificationCheckResult]
    started_at: str = ""
    finished_at: str = ""
    duration_ms: int = 0

    def to_dict(self) -> Dict[str, Any]:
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
        }

class VerificationEngine:
    def __init__(self, executor: Any = None, spec: Optional[VerificationSpec] = None) -> None:
        self.executor = executor
        self.spec = spec

    def verify(
        self,
        project: Optional[Project] = None,
        task: Optional[Task] = None,
        spec: Optional[VerificationSpec] = None,
        execution_result: Optional[Any] = None,
        project_id: Optional[str] = None,
    ) -> VerificationResult:
        started_at = datetime.now(timezone.utc).isoformat()
        start_mono = time.monotonic()

        task_id = task.task_id if task else (project_id or "default_task")
        active_spec = spec or self.spec

        if not active_spec or not active_spec.checks:
            now = datetime.now(timezone.utc).isoformat()
            return VerificationResult(
                task_id=task_id,
                passed=True,
                status=VerificationStatus.PASSED,
                summary="No verification checks defined.",
                details="Auto-passed default verification.",
                checks=[],
                started_at=started_at,
                finished_at=now,
                duration_ms=0,
            )

        check_results: List[VerificationCheckResult] = []
        all_passed = True

        for chk in active_spec.checks:
            c_res = chk.run(project, task)
            check_results.append(c_res)
            if chk.required and not c_res.passed:
                all_passed = False

        duration_ms = int((time.monotonic() - start_mono) * 1000)
        finished_at = datetime.now(timezone.utc).isoformat()
        status = VerificationStatus.PASSED if all_passed else VerificationStatus.FAILED
        summary = "All verification checks passed." if all_passed else "One or more required verification checks failed."

        return VerificationResult(
            task_id=task.task_id,
            passed=all_passed,
            status=status,
            summary=summary,
            details=f"Passed {len([c for c in check_results if c.passed])}/{len(check_results)} checks.",
            checks=check_results,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
        )
