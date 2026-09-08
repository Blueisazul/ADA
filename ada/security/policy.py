"""
ADA vNext — Security, Policy & Governance Boundary
Enforces strict workspace confinement, executable whitelisting, secret redaction, auth & RBAC audit logging.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
import json
import threading
from typing import Any, Dict, List, Optional, Set, Union

class PathTraversalError(Exception):
    """Raised when a path traversal attempt (e.g. '../') is detected."""
    pass

class WorkspaceViolationError(Exception):
    """Raised when an operation targets a path outside the allowed workspace boundary."""
    pass

class PathPolicy:
    """Enforces strict workspace confinement and path safety."""

    def __init__(self, workspace: Union[str, Path]) -> None:
        if not workspace:
            raise ValueError("Workspace path must be provided")
        self.workspace = Path(workspace).resolve()

    def validate_path(self, target_path: Union[str, Path]) -> Path:
        raw_str = str(target_path)
        parts = raw_str.replace("\\", "/").split("/")
        if ".." in parts:
            raise PathTraversalError(f"Path traversal sequence '..' detected in '{target_path}'")

        p = Path(target_path)
        if not p.is_absolute():
            resolved = (self.workspace / p).resolve()
        else:
            resolved = p.resolve()

        try:
            resolved.relative_to(self.workspace)
        except ValueError:
            raise WorkspaceViolationError(
                f"Path '{target_path}' (resolved: '{resolved}') escapes workspace boundary '{self.workspace}'"
            )
        return resolved

    def authorize(self, target_path: Union[str, Path]) -> Path:
        """Alias for validate_path to authorize workspace path access."""
        return self.validate_path(target_path)

class CommandPolicyError(Exception):
    """Raised when a command violates security policy execution rules."""
    pass

class CommandPolicy:
    """Validates command execution specifications against security policies."""

    ALLOWED_EXECUTABLES: Set[str] = {
        "python", "python3", "pytest", "git", "echo", "dir", "type", "node", "npm"
    }

    FORBIDDEN_EXECUTABLES: Set[str] = {
        "cmd", "cmd.exe",
        "powershell", "powershell.exe",
        "pwsh", "pwsh.exe",
        "bash", "bash.exe",
        "sh", "sh.exe",
        "zsh", "zsh.exe",
        "wsl", "wsl.exe",
    }

    FORBIDDEN_PATTERNS: Set[str] = {
        "rmdir /s", "del /f /s /q c:", "format", "diskpart", "powershell -enc",
        "shutdown", "taskkill /f /im", "reg delete", "net user"
    }

    SHELL_OPERATORS: Set[str] = {
        "|", ">", "<", ">>", "2>", "&&", "||", ";"
    }

    @classmethod
    def validate_command(cls, executable: str, arguments: List[str]) -> None:
        if not executable or not isinstance(executable, str):
            raise CommandPolicyError("Executable must be a non-empty string")

        clean_exec = executable.strip().strip('"\'')
        if not clean_exec:
            raise CommandPolicyError("Executable must be a non-empty string")

        exec_path = Path(clean_exec)
        exec_name = exec_path.name.lower()
        exec_stem = exec_path.stem.lower()

        # Resolve path safely if applicable
        resolved_name = exec_name
        resolved_stem = exec_stem
        try:
            resolved_p = exec_path.resolve()
            resolved_name = resolved_p.name.lower()
            resolved_stem = resolved_p.stem.lower()
        except Exception:
            pass

        # Check explicit forbidden executables and shells
        if (
            exec_name in cls.FORBIDDEN_EXECUTABLES
            or exec_stem in cls.FORBIDDEN_EXECUTABLES
            or resolved_name in cls.FORBIDDEN_EXECUTABLES
            or resolved_stem in cls.FORBIDDEN_EXECUTABLES
        ):
            raise CommandPolicyError(f"Executable '{executable}' is forbidden by security policy")

        # Check allowed executables or valid .exe extension
        is_allowed = (
            exec_name in cls.ALLOWED_EXECUTABLES
            or exec_stem in cls.ALLOWED_EXECUTABLES
            or resolved_name in cls.ALLOWED_EXECUTABLES
            or resolved_stem in cls.ALLOWED_EXECUTABLES
            or exec_name.endswith(".exe")
        )

        if not is_allowed:
            raise CommandPolicyError(f"Executable '{executable}' is not in allowed executables list")

        # Disallow inline interpreter code execution
        if (exec_stem in ("python", "python3") or exec_name in ("python.exe", "python3.exe")) and "-c" in arguments:
            raise CommandPolicyError("Inline interpreter commands ('python -c') are not allowed by security policy")

        # Check shell operators (pipes, redirections, chaining) in arguments
        for arg in arguments:
            arg_str = str(arg).strip()
            if arg_str in cls.SHELL_OPERATORS:
                raise CommandPolicyError(f"Shell operator '{arg_str}' is forbidden by security policy")
            for op in ("&&", "||", ";", "|", ">>", "2>", ">", "<"):
                if op in arg_str and not (arg_str.startswith('"') or arg_str.startswith("'")):
                    parts = arg_str.split()
                    if op in parts or any(p.startswith(op) or p.endswith(op) for p in parts if len(p) > len(op)):
                        raise CommandPolicyError(f"Shell operator '{op}' in argument '{arg_str}' is forbidden by security policy")

        full_cmd_str = f"{clean_exec} {' '.join(arguments)}".lower()
        for forbidden in cls.FORBIDDEN_PATTERNS:
            if forbidden in full_cmd_str:
                raise CommandPolicyError(f"Command contains forbidden pattern '{forbidden}'")

class SecretRedactor:
    """Redacts sensitive key-value pairs from data dictionaries and text."""

    SENSITIVE_KEYS: Set[str] = {
        "password", "secret", "token", "authorization", "cookie", "api_key", "apikey",
        "access_token", "private_key", "secret_key", "credential"
    }

    @classmethod
    def sanitize_dict(cls, data: Any) -> Any:
        if hasattr(data, "to_dict") and callable(getattr(data, "to_dict")):
            data = data.to_dict()

        if not isinstance(data, dict):
            return data

        sanitized: Dict[str, Any] = {}
        for k, v in data.items():
            k_lower = str(k).lower()
            if any(s_key in k_lower for s_key in cls.SENSITIVE_KEYS):
                sanitized[k] = "[REDACTED]"
            elif hasattr(v, "to_dict") and callable(getattr(v, "to_dict")):
                sanitized[k] = cls.sanitize_dict(v.to_dict())
            elif isinstance(v, dict):
                sanitized[k] = cls.sanitize_dict(v)
            elif isinstance(v, list):
                sanitized[k] = [cls.sanitize_dict(item) if isinstance(item, dict) or hasattr(item, "to_dict") else item for item in v]
            else:
                sanitized[k] = v
        return sanitized

class AuditLogger:
    """Thread-safe security audit logger."""

    def __init__(self, log_path: Optional[Union[str, Path]] = None) -> None:
        self._lock = threading.Lock()
        self.log_path = Path(log_path).resolve() if log_path else None
        self.events: List[Dict[str, Any]] = []

    def record_event(self, event_type: str, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        evt = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "message": message,
            "details": SecretRedactor.sanitize_dict(details or {}),
        }
        with self._lock:
            self.events.append(evt)
            if self.log_path:
                try:
                    with open(self.log_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(evt) + "\n")
                except Exception:
                    pass

@dataclass(frozen=True)
class Principal:
    principal_id: str
    roles: List[str] = field(default_factory=list)

class AuthenticationStatus(str, Enum):
    AUTHENTICATED = "AUTHENTICATED"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    EXPIRED = "EXPIRED"

@dataclass(frozen=True)
class AuthenticationResult:
    status: AuthenticationStatus
    principal: Optional[Principal] = None
    reason: str = ""

class AuthenticationProvider:
    def authenticate(self, credentials: Dict[str, str]) -> AuthenticationResult:
        token = credentials.get("authorization") or credentials.get("token") or credentials.get("X-Dev-Token")
        if not token:
            return AuthenticationResult(AuthenticationStatus.UNAUTHENTICATED, reason="Missing credentials")

        clean_token = token.replace("Bearer ", "").strip()
        if clean_token in ("dev-token-a", "valid-token"):
            return AuthenticationResult(
                AuthenticationStatus.AUTHENTICATED,
                principal=Principal(principal_id="principal-a", roles=["developer"]),
                reason="Development token accepted",
            )
        elif clean_token == "dev-token-b":
            return AuthenticationResult(
                AuthenticationStatus.AUTHENTICATED,
                principal=Principal(principal_id="principal-b", roles=["developer"]),
                reason="Development token accepted",
            )
        return AuthenticationResult(AuthenticationStatus.UNAUTHENTICATED, reason="Invalid token")

class Action(str, Enum):
    REQUEST_CREATE = "REQUEST_CREATE"
    REQUEST_READ = "REQUEST_READ"
    REQUEST_CANCEL = "REQUEST_CANCEL"
    REQUEST_EVENTS_READ = "REQUEST_EVENTS_READ"
    REQUEST_RESULT_READ = "REQUEST_RESULT_READ"

class Resource(str, Enum):
    REQUEST = "REQUEST"
    EVENTS = "EVENTS"
    RESULT = "RESULT"

@dataclass(frozen=True)
class AuthorizationDecision:
    allowed: bool
    reason: str = ""

class AuthorizationPolicy:
    def authorize(
        self,
        principal: Optional[Principal],
        action: Action,
        resource: Resource,
        resource_owner_id: Optional[str] = None,
    ) -> AuthorizationDecision:
        if principal is None:
            return AuthorizationDecision(allowed=False, reason="Unauthenticated principal")

        if resource_owner_id and resource_owner_id != principal.principal_id:
            return AuthorizationDecision(
                allowed=False,
                reason=f"Principal '{principal.principal_id}' does not own resource belonging to '{resource_owner_id}'",
            )

        return AuthorizationDecision(allowed=True, reason="Authorized")
