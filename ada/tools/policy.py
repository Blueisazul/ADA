# type: ignore
"""
Phase 23: Tool Policy module for ADA 0.3.
Enforces deny-by-default governance, path authorization, argument validation, and call budget limits.
"""

from pathlib import Path
import re
from typing import Any, Dict, Optional, Tuple, Union

from ada.security.policy import PathPolicy, PathTraversalError, WorkspaceViolationError
from ada.tools.base import BaseTool, ToolRequest, ToolResult
from ada.tools.registry import ToolRegistry, UnknownToolError


class ToolPolicyError(Exception):
    """Base exception for ToolPolicy failures."""
    pass


class ToolPolicyDeniedError(ToolPolicyError):
    """Raised when a tool request violates policy or governance."""
    pass


class ToolBudgetExceededError(ToolPolicyError):
    """Raised when tool call count exceeds maximum budget."""
    pass


class UnauthorizedToolPathError(ToolPolicyError):
    """Raised when a tool argument contains an unauthorized path."""
    pass


class ToolPolicy:
    """
    Deny-by-default policy engine for tool invocation governance.
    """

    SECRET_FILENAME_PATTERNS = {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519"}
    SECRET_EXTENSIONS = {".pem", ".key", ".pfx", ".p12"}
    SECRET_INLINE_PATTERNS = [
        re.compile(r"""(?i)\b(api[_-]?key|secret[_-]?key|password|passwd|bearer|private[_-]?key)\b\s*[:=]\s*["']?([A-Za-z0-9_\-\.\/]{8,})["']?"""),
    ]

    def __init__(self, workspace: Path, max_tool_calls: int = 10) -> None:
        self.workspace = Path(workspace).resolve()
        self.max_tool_calls = max_tool_calls
        self.path_policy = PathPolicy(self.workspace)

    def validate_request(
        self,
        registry: ToolRegistry,
        request: ToolRequest,
        current_call_count: int,
    ) -> BaseTool:
        """
        Validates tool request against registry, call budget, and PathPolicy.
        Returns the resolved BaseTool if authorized, else raises ToolPolicyError.
        """
        # Budget check
        if current_call_count >= self.max_tool_calls:
            raise ToolBudgetExceededError(
                f"Tool call budget exceeded ({current_call_count}/{self.max_tool_calls})."
            )

        # Registry check
        try:
            tool = registry.get(request.name)
        except UnknownToolError as ex:
            raise UnknownToolError(f"Unknown or unauthorized tool requested: '{request.name}'") from ex

        # Path argument security checks
        args = request.arguments or {}
        for key in ("path", "target", "file", "directory"):
            if key in args and args[key]:
                path_val = str(args[key]).strip()
                if not path_val:
                    continue

                target_p = Path(path_val)
                if target_p.is_absolute():
                    resolved_p = target_p.resolve()
                else:
                    resolved_p = (self.workspace / target_p).resolve()

                try:
                    self.path_policy.validate_path(resolved_p)
                except (PathTraversalError, WorkspaceViolationError) as ex:
                    raise UnauthorizedToolPathError(
                        f"PathPolicy denied path '{path_val}' in tool argument '{key}': {ex}"
                    ) from ex

                # Secret filename check
                if resolved_p.name in self.SECRET_FILENAME_PATTERNS or resolved_p.suffix.lower() in self.SECRET_EXTENSIONS:
                    raise UnauthorizedToolPathError(
                        f"Access denied to sensitive file '{path_val}' by ToolPolicy."
                    )

        return tool

    def sanitize_output(self, output: str) -> Tuple[str, int]:
        """Redacts inline secrets in tool outputs."""
        cleaned = output
        redactions = 0
        for pattern in self.SECRET_INLINE_PATTERNS:
            matches = list(pattern.finditer(cleaned))
            if matches:
                redactions += len(matches)
                cleaned = pattern.sub(r'\1="[REDACTED_SECRET]"', cleaned)
        return cleaned, redactions
