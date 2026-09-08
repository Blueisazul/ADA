# type: ignore
"""
Phase 23: Tool Executor module for ADA 0.3.
Orchestrates ToolPolicy validation, tool execution, secret redaction, and output bounding.
Strictly contains NO direct subprocess/shell/os.system execution methods.
"""

from pathlib import Path
from typing import Any, Dict, Optional

from ada.execution.sandbox import CancellationSignal, TaskExecutor
from ada.tools.base import BaseTool, ToolRequest, ToolResult
from ada.tools.builtins import (
    InspectSymbolTool,
    ListFilesTool,
    ReadFileTool,
    RunTestTool,
    SearchTextTool,
)
from ada.tools.policy import (
    ToolBudgetExceededError,
    ToolPolicy,
    ToolPolicyDeniedError,
    ToolPolicyError,
    UnauthorizedToolPathError,
)
from ada.tools.registry import ToolRegistry, UnknownToolError


class ToolExecutor:
    """
    Governed ToolExecutor for ADA 0.3.
    Executes tools under ToolPolicy validation, secret redaction, and cancellation checks.
    """

    def __init__(
        self,
        workspace: Path,
        registry: Optional[ToolRegistry] = None,
        policy: Optional[ToolPolicy] = None,
        executor: Optional[TaskExecutor] = None,
        max_output_chars: int = 3000,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.executor = executor or TaskExecutor()
        self.policy = policy or ToolPolicy(self.workspace)
        self.max_output_chars = max_output_chars

        if registry is None:
            self.registry = ToolRegistry()
            self.registry.register(ListFilesTool(self.workspace))
            self.registry.register(ReadFileTool(self.workspace))
            self.registry.register(SearchTextTool(self.workspace))
            self.registry.register(InspectSymbolTool(self.workspace))
            self.registry.register(RunTestTool(self.workspace, self.executor))
        else:
            self.registry = registry

    def execute_tool(
        self,
        request: ToolRequest,
        current_call_count: int,
        cancellation_signal: Optional[CancellationSignal] = None,
    ) -> ToolResult:
        """Executes a ToolRequest safely under ToolPolicy governance."""
        if cancellation_signal and cancellation_signal.is_cancelled():
            return ToolResult(
                tool_name=request.name,
                success=False,
                output="",
                error="Tool execution cancelled by signal.",
            )

        try:
            tool = self.policy.validate_request(self.registry, request, current_call_count)
        except (UnknownToolError, ToolBudgetExceededError, UnauthorizedToolPathError, ToolPolicyDeniedError, ToolPolicyError) as ex:
            return ToolResult(
                tool_name=request.name,
                success=False,
                output="",
                error=f"Governance Rejection: {ex}",
            )

        context = {"cancellation_signal": cancellation_signal}
        try:
            result = tool.execute(request, context=context)
        except Exception as ex:
            return ToolResult(
                tool_name=request.name,
                success=False,
                output="",
                error=f"Tool execution exception: {ex}",
            )

        # Sanitize inline secrets in output
        clean_output, redaction_count = self.policy.sanitize_output(result.output)

        # Bound output length
        truncated = result.truncated
        if len(clean_output) > self.max_output_chars:
            clean_output = clean_output[: self.max_output_chars] + "\n... [TRUNCATED_TOOL_OUTPUT]"
            truncated = True

        result.output = clean_output
        result.truncated = truncated
        if redaction_count > 0:
            result.metadata["secret_redactions"] = redaction_count

        return result
