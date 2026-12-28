"""
ADA vNext — Verification Engine
Provides declarative artifact and outcome verification checks, separating execution success from domain validation.
"""

import ast
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
from pathlib import Path
import shutil
import time
import uuid
from typing import Any, Dict, List, Optional, Union

from ada.core.models import Project, Task
from ada.security.policy import PathPolicy
from ada.tools.execution.sandbox_manager import ExecutionSpec, SandboxManager
from ada.tools.execution.sandbox import NetworkMode
from ada.tools.execution.types import ExecutionMode
from ada.checkpoint.git_backend import compute_sha256

class VerificationStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    UNVERIFIED = "UNVERIFIED"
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
    def __init__(
        self,
        name: str,
        required: bool = True,
        check_id: Optional[str] = None,
        criterion_id: Optional[str] = None,
    ) -> None:
        self.check_id = check_id or f"chk_{uuid.uuid4().hex[:8]}"
        self.name = name
        self.required = required
        self.criterion_id = criterion_id

    def run(self, project: Project, task: Task) -> VerificationCheckResult:
        raise NotImplementedError

    def to_dict(self) -> Dict[str, Any]:
        data = {"check_id": self.check_id, "name": self.name, "required": self.required, "type": self.__class__.__name__}
        if self.criterion_id:
            data["criterion_id"] = self.criterion_id
        return data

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
            exe = shutil.which(self.command[0]) or self.command[0]
            spec = ExecutionSpec(
                executable=exe,
                arguments=tuple(self.command[1:]),
                cwd=ws,
                execution_mode=ExecutionMode.HOST_CONTAINED,
                network_mode=NetworkMode.DENY,
                max_output_chars=20_000,
            )
            manager = SandboxManager()
            result = manager.execute(spec)

            passed = (result.exit_code == 0 and not result.timed_out and not result.cancelled)
            if passed:
                details = "Verification command exit code 0"
            elif result.timed_out:
                details = f"Verification command failed (timed_out=True, error={result.stderr or result.stdout})"
            elif result.cancelled:
                details = f"Verification command failed (cancelled=True, error={result.stderr or result.stdout})"
            else:
                details = f"Verification command failed (exit_code={result.exit_code}, error={result.stderr or result.stdout})"
        except Exception as ex:
            passed = False
            details = f"Command check execution error: {ex}"

        return VerificationCheckResult(
            check_id=self.check_id, name=self.name, passed=passed, required=self.required, details=details
        )

class FileModifiedCheck(BaseVerificationCheck):
    """
    Verifies that a file was created or modified.
    If the file existed beforehand (pre_hash is provided or existed_before=True),
    verification FAILS if the current hash equals pre_hash (no mutation detected).
    If the file was not pre-existing (pre_hash is None and existed_before=False),
    verification PASSES if the file now exists as a regular file.
    """
    def __init__(
        self,
        relative_path: str,
        pre_hash: Optional[str] = None,
        existed_before: Optional[bool] = None,
        required: bool = True,
        name: Optional[str] = None,
        check_id: Optional[str] = None,
    ) -> None:
        chk_name = name or f"File Modified: {relative_path}"
        super().__init__(name=chk_name, required=required, check_id=check_id)
        self.relative_path = str(relative_path).strip()
        self.pre_hash = pre_hash.strip().lower() if isinstance(pre_hash, str) and pre_hash.strip() else pre_hash
        self.existed_before = existed_before if existed_before is not None else (pre_hash is not None)

    def run(self, project: Project, task: Task) -> VerificationCheckResult:
        try:
            policy = PathPolicy(project.workspace)
            target = policy.validate_path(Path(project.workspace) / self.relative_path)

            if not target.exists():
                return VerificationCheckResult(
                    check_id=self.check_id,
                    name=self.name,
                    passed=False,
                    required=self.required,
                    details=f"File '{self.relative_path}' does not exist",
                    metadata={"relative_path": self.relative_path, "pre_hash": self.pre_hash, "current_hash": None},
                )

            if not target.is_file():
                return VerificationCheckResult(
                    check_id=self.check_id,
                    name=self.name,
                    passed=False,
                    required=self.required,
                    details=f"Path '{self.relative_path}' is a directory, not a regular file",
                    metadata={"relative_path": self.relative_path, "pre_hash": self.pre_hash, "current_hash": None},
                )

            # Validate pre_hash format if provided
            if self.pre_hash is not None:
                if not isinstance(self.pre_hash, str) or len(self.pre_hash) != 64 or not all(c in "0123456789abcdef" for c in self.pre_hash):
                    return VerificationCheckResult(
                        check_id=self.check_id,
                        name=self.name,
                        passed=False,
                        required=self.required,
                        details=f"Invalid pre_hash format for '{self.relative_path}': expected 64-character hex string",
                        metadata={"relative_path": self.relative_path, "pre_hash": self.pre_hash, "error": "invalid_pre_hash"},
                    )

            current_hash = compute_sha256(target)
            if current_hash is None:
                return VerificationCheckResult(
                    check_id=self.check_id,
                    name=self.name,
                    passed=False,
                    required=self.required,
                    details=f"Could not compute SHA-256 hash for '{self.relative_path}'",
                    metadata={"relative_path": self.relative_path, "pre_hash": self.pre_hash, "current_hash": None},
                )

            if self.existed_before or self.pre_hash is not None:
                if self.pre_hash is None:
                    return VerificationCheckResult(
                        check_id=self.check_id,
                        name=self.name,
                        passed=False,
                        required=self.required,
                        details=f"Invalid pre_hash for '{self.relative_path}': pre_hash is required when existed_before is True",
                        metadata={"relative_path": self.relative_path, "pre_hash": None, "current_hash": current_hash},
                    )

                if current_hash == self.pre_hash:
                    passed = False
                    details = f"File '{self.relative_path}' was not modified (hash unchanged: {current_hash})"
                else:
                    passed = True
                    details = f"File '{self.relative_path}' was modified (hash changed: {self.pre_hash[:8]}... -> {current_hash[:8]}...)"
            else:
                passed = True
                details = f"File '{self.relative_path}' was created (hash: {current_hash[:8]}...)"

            meta = {
                "relative_path": self.relative_path,
                "pre_hash": self.pre_hash,
                "current_hash": current_hash,
                "existed_before": self.existed_before,
            }
        except Exception as ex:
            passed = False
            details = f"Error validating file modification for '{self.relative_path}': {ex}"
            meta = {"relative_path": self.relative_path, "error": str(ex)}

        return VerificationCheckResult(
            check_id=self.check_id,
            name=self.name,
            passed=passed,
            required=self.required,
            details=details,
            metadata=meta,
        )

    def to_dict(self) -> Dict[str, Any]:
        d = super().to_dict()
        d.update({
            "relative_path": self.relative_path,
            "pre_hash": self.pre_hash,
            "existed_before": self.existed_before,
        })
        return d

class PythonSyntaxCheck(BaseVerificationCheck):
    """
    Statically verifies that a Python file (.py) is syntactically valid via ast.parse().
    Does NOT execute code, import modules, or invoke subprocesses.
    Captures line numbers, column offsets, and error messages upon SyntaxError.
    """
    def __init__(
        self,
        relative_path: str,
        required: bool = True,
        name: Optional[str] = None,
        check_id: Optional[str] = None,
    ) -> None:
        chk_name = name or f"Python Syntax: {relative_path}"
        super().__init__(name=chk_name, required=required, check_id=check_id)
        self.relative_path = str(relative_path).strip()

    def run(self, project: Project, task: Task) -> VerificationCheckResult:
        try:
            policy = PathPolicy(project.workspace)
            target = policy.validate_path(Path(project.workspace) / self.relative_path)

            if not target.exists():
                return VerificationCheckResult(
                    check_id=self.check_id,
                    name=self.name,
                    passed=False,
                    required=self.required,
                    details=f"File '{self.relative_path}' does not exist",
                    metadata={"relative_path": self.relative_path, "error": "file_not_found"},
                )

            if not target.is_file():
                return VerificationCheckResult(
                    check_id=self.check_id,
                    name=self.name,
                    passed=False,
                    required=self.required,
                    details=f"Path '{self.relative_path}' is a directory, not a regular file",
                    metadata={"relative_path": self.relative_path, "error": "is_directory"},
                )

            source_bytes = target.read_bytes()
            source_text = source_bytes.decode("utf-8")
            ast.parse(source_text, filename=str(target))
            passed = True
            details = f"File '{self.relative_path}' is syntactically valid Python"
            meta = {"relative_path": self.relative_path}
        except SyntaxError as syn_err:
            passed = False
            line_no = syn_err.lineno
            col_offset = syn_err.offset
            msg = syn_err.msg
            details = f"SyntaxError in '{self.relative_path}' at line {line_no}, col {col_offset}: {msg}"
            meta = {
                "relative_path": self.relative_path,
                "error": "SyntaxError",
                "lineno": line_no,
                "col_offset": col_offset,
                "msg": msg,
            }
        except UnicodeDecodeError as u_err:
            passed = False
            details = f"Encoding error reading '{self.relative_path}': {u_err}"
            meta = {"relative_path": self.relative_path, "error": "UnicodeDecodeError"}
        except Exception as ex:
            passed = False
            details = f"Error validating Python syntax for '{self.relative_path}': {ex}"
            meta = {"relative_path": self.relative_path, "error": str(ex)}

        return VerificationCheckResult(
            check_id=self.check_id,
            name=self.name,
            passed=passed,
            required=self.required,
            details=details,
            metadata=meta,
        )

    def to_dict(self) -> Dict[str, Any]:
        d = super().to_dict()
        d.update({"relative_path": self.relative_path})
        return d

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
                passed=False,
                status=VerificationStatus.UNVERIFIED,
                summary="No verification checks defined.",
                details="Verification cannot pass without explicit verification checks (UNVERIFIED).",
                checks=[],
                started_at=started_at,
                finished_at=now,
                duration_ms=0,
            )

        check_results: List[VerificationCheckResult] = []
        all_passed = True

        for chk in active_spec.checks:
            c_res = chk.run(project, task)
            if getattr(chk, "criterion_id", None) and "criterion_id" not in c_res.metadata:
                c_res.metadata["criterion_id"] = chk.criterion_id
            check_results.append(c_res)
            if chk.required and not c_res.passed:
                all_passed = False

        duration_ms = int((time.monotonic() - start_mono) * 1000)
        finished_at = datetime.now(timezone.utc).isoformat()
        status = VerificationStatus.PASSED if all_passed else VerificationStatus.FAILED
        summary = "All verification checks passed." if all_passed else "One or more required verification checks failed."

        return VerificationResult(
            task_id=task_id,
            passed=all_passed,
            status=status,
            summary=summary,
            details=f"Passed {len([c for c in check_results if c.passed])}/{len(check_results)} checks.",
            checks=check_results,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
        )
