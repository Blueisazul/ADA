# type: ignore
"""
Phase 23: Built-in Governed Tools for ADA 0.3.
Provides typed implementations for list_files, read_file, search_text, inspect_symbol, and run_test.
"""

import ast
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

from ada.core.models import Project, Task, TaskStatus
from ada.execution.sandbox import CancellationSignal, TaskExecutionRequest, TaskExecutor
from ada.security.policy import PathPolicy
from ada.tools.base import BaseTool, ToolCategory, ToolDefinition, ToolRequest, ToolResult


class ListFilesTool(BaseTool):
    """Governed tool to list workspace files."""

    def __init__(self, workspace: Path, max_entries: int = 50) -> None:
        def_meta = ToolDefinition(
            name="list_files",
            description="List relative files in the workspace path.",
            category=ToolCategory.READ_ONLY,
            argument_schema={"path": "str (optional, relative path)"},
        )
        super().__init__(def_meta)
        self.workspace = workspace.resolve()
        self.max_entries = max_entries
        self.path_policy = PathPolicy(self.workspace)

    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        subpath_str = str(request.arguments.get("path", ".")).strip() or "."
        target_dir = (self.workspace / Path(subpath_str)).resolve()
        try:
            self.path_policy.validate_path(target_dir)
        except Exception as ex:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"PathPolicy denied listing path '{subpath_str}': {ex}",
            )

        if not target_dir.exists() or not target_dir.is_dir():
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"Directory '{subpath_str}' does not exist or is not a directory.",
            )

        entries = []
        ignored_dirs = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules"}

        for root, dirs, files in os.walk(target_dir):
            dirs[:] = [d for d in dirs if d not in ignored_dirs and not d.startswith(".")]
            for f in sorted(files):
                if len(entries) >= self.max_entries:
                    break
                abs_p = (Path(root) / f).resolve()
                rel_p = str(abs_p.relative_to(self.workspace)).replace("\\", "/")
                try:
                    self.path_policy.validate_path(abs_p)
                    entries.append(rel_p)
                except Exception:
                    continue
            if len(entries) >= self.max_entries:
                break

        truncated = len(entries) >= self.max_entries
        out_str = "\n".join(entries) if entries else "No files found."
        return ToolResult(
            tool_name=self.definition.name,
            success=True,
            output=out_str,
            truncated=truncated,
            metadata={"files_count": len(entries)},
        )


class ReadFileTool(BaseTool):
    """Governed tool to read workspace file content."""

    def __init__(self, workspace: Path, max_chars: int = 3000) -> None:
        def_meta = ToolDefinition(
            name="read_file",
            description="Read file contents from workspace.",
            category=ToolCategory.READ_ONLY,
            argument_schema={"path": "str (required, relative path)"},
        )
        super().__init__(def_meta)
        self.workspace = workspace.resolve()
        self.max_chars = max_chars
        self.path_policy = PathPolicy(self.workspace)

    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        rel_path_str = str(request.arguments.get("path", "")).strip()
        if not rel_path_str:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error="Argument 'path' is required for read_file.",
            )

        target_file = (self.workspace / Path(rel_path_str)).resolve()
        try:
            self.path_policy.validate_path(target_file)
        except Exception as ex:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"PathPolicy denied reading file '{rel_path_str}': {ex}",
            )

        if not target_file.exists() or not target_file.is_file():
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"File '{rel_path_str}' does not exist or is not a file.",
            )

        try:
            content = target_file.read_text(encoding="utf-8", errors="replace")
        except Exception as ex:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"Failed to read file '{rel_path_str}': {ex}",
            )

        truncated = False
        if len(content) > self.max_chars:
            content = content[: self.max_chars] + "\n... [TRUNCATED_FILE_CONTENT]"
            truncated = True

        return ToolResult(
            tool_name=self.definition.name,
            success=True,
            output=content,
            truncated=truncated,
            metadata={"original_length": len(content)},
        )


class SearchTextTool(BaseTool):
    """Governed tool to perform Python-native text search in workspace files."""

    def __init__(self, workspace: Path, max_matches: int = 30) -> None:
        def_meta = ToolDefinition(
            name="search_text",
            description="Search text query across workspace files.",
            category=ToolCategory.READ_ONLY,
            argument_schema={"query": "str (required)", "path": "str (optional)"},
        )
        super().__init__(def_meta)
        self.workspace = workspace.resolve()
        self.max_matches = max_matches
        self.path_policy = PathPolicy(self.workspace)

    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        query = str(request.arguments.get("query", "")).strip()
        if not query:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error="Argument 'query' is required for search_text.",
            )

        subpath_str = str(request.arguments.get("path", ".")).strip() or "."
        target_dir = (self.workspace / Path(subpath_str)).resolve()
        try:
            self.path_policy.validate_path(target_dir)
        except Exception as ex:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"PathPolicy denied search path '{subpath_str}': {ex}",
            )

        matches = []
        query_lower = query.lower()
        ignored_dirs = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules"}

        for root, dirs, files in os.walk(target_dir):
            dirs[:] = [d for d in dirs if d not in ignored_dirs and not d.startswith(".")]
            for f in sorted(files):
                if len(matches) >= self.max_matches:
                    break
                abs_p = (Path(root) / f).resolve()
                if abs_p.suffix not in {".py", ".json", ".yaml", ".yml", ".md", ".txt"}:
                    continue

                rel_p = str(abs_p.relative_to(self.workspace)).replace("\\", "/")
                try:
                    self.path_policy.validate_path(abs_p)
                    content = abs_p.read_text(encoding="utf-8", errors="replace")
                    for line_idx, line in enumerate(content.splitlines(), start=1):
                        if query_lower in line.lower():
                            matches.append(f"{rel_p}:{line_idx}: {line.strip()}")
                            if len(matches) >= self.max_matches:
                                break
                except Exception:
                    continue
            if len(matches) >= self.max_matches:
                break

        truncated = len(matches) >= self.max_matches
        out_str = "\n".join(matches) if matches else f"No matches found for '{query}'."
        return ToolResult(
            tool_name=self.definition.name,
            success=True,
            output=out_str,
            truncated=truncated,
            metadata={"matches_count": len(matches)},
        )


class InspectSymbolTool(BaseTool):
    """Governed tool to inspect Python AST symbols without code execution."""

    def __init__(self, workspace: Path) -> None:
        def_meta = ToolDefinition(
            name="inspect_symbol",
            description="Inspect Python AST classes/functions without executing code.",
            category=ToolCategory.READ_ONLY,
            argument_schema={"path": "str (required)", "symbol": "str (optional)"},
        )
        super().__init__(def_meta)
        self.workspace = workspace.resolve()
        self.path_policy = PathPolicy(self.workspace)

    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        rel_path_str = str(request.arguments.get("path", "")).strip()
        symbol = str(request.arguments.get("symbol", "")).strip()
        if not rel_path_str:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error="Argument 'path' is required for inspect_symbol.",
            )

        target_file = (self.workspace / Path(rel_path_str)).resolve()
        try:
            self.path_policy.validate_path(target_file)
        except Exception as ex:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"PathPolicy denied symbol inspection for file '{rel_path_str}': {ex}",
            )

        if not target_file.exists() or not target_file.is_file():
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"File '{rel_path_str}' does not exist or is not a file.",
            )

        try:
            code = target_file.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(code, filename=rel_path_str)
        except Exception as ex:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"AST parse error for '{rel_path_str}': {ex}",
            )

        symbols_found = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if not symbol or symbol.lower() == node.name.lower():
                    kind = "class" if isinstance(node, ast.ClassDef) else "def"
                    args_list = []
                    if hasattr(node, "args") and hasattr(node.args, "args"):
                        args_list = [a.arg for a in node.args.args]
                    symbols_found.append(
                        f"{kind} {node.name}({', '.join(args_list)}) [line {node.lineno}-{node.end_lineno}]"
                    )

        if not symbols_found:
            out_msg = f"No symbol matching '{symbol}' found in '{rel_path_str}'." if symbol else f"No symbols found in '{rel_path_str}'."
            return ToolResult(
                tool_name=self.definition.name,
                success=True,
                output=out_msg,
            )

        return ToolResult(
            tool_name=self.definition.name,
            success=True,
            output="\n".join(symbols_found),
            metadata={"symbols_count": len(symbols_found)},
        )


class RunTestTool(BaseTool):
    """
    Governed tool to run a test target via TaskExecutor -> SandboxManager -> AppContainerSandbox -> Win32JobManager.
    Strictly forbids arbitrary command/shell execution.
    """

    def __init__(self, workspace: Path, executor: Optional[TaskExecutor] = None) -> None:
        def_meta = ToolDefinition(
            name="run_test",
            description="Run a test target inside AppContainer sandbox.",
            category=ToolCategory.EXECUTION,
            argument_schema={"target": "str (required, relative test file path)"},
        )
        super().__init__(def_meta)
        self.workspace = workspace.resolve()
        self.executor = executor or TaskExecutor()
        self.path_policy = PathPolicy(self.workspace)

    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        # Strictly check for forbidden arbitrary command arguments
        args = request.arguments or {}
        if "command" in args or "cmd" in args or "shell" in args:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error="Arbitrary command execution is strictly forbidden in run_test.",
            )

        target_str = str(args.get("target", "")).strip()
        if not target_str:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error="Argument 'target' is required for run_test.",
            )

        target_file = (self.workspace / Path(target_str)).resolve()
        try:
            self.path_policy.validate_path(target_file)
        except Exception as ex:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"PathPolicy denied test target '{target_str}': {ex}",
            )

        if not target_file.exists():
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"Test target '{target_str}' does not exist.",
            )

        # Build sandboxed execution request
        cancellation_signal = context.get("cancellation_signal") if isinstance(context, dict) else None
        project = Project(name="tool_proj", workspace=self.workspace, project_id="tool_proj")
        task = Task(task_id="tool_run_test", project_id="tool_proj", title=f"Run test {target_str}")
        task.set_status(TaskStatus.READY)

        try:
            exec_req = TaskExecutionRequest.create(
                command=["python", "-B", target_str],
                cwd=self.workspace,
                timeout_seconds=30.0,
            )
            res = self.executor.execute(
                project=project,
                task=task,
                request=exec_req,
                cancellation_signal=cancellation_signal,
            )
            out_parts = []
            if res.stdout.strip():
                out_parts.append(f"stdout:\n{res.stdout.strip()}")
            if res.stderr.strip():
                out_parts.append(f"stderr:\n{res.stderr.strip()}")

            out_text = "\n".join(out_parts) if out_parts else "No output."
            return ToolResult(
                tool_name=self.definition.name,
                success=(res.exit_code == 0),
                output=out_text,
                error=res.error if res.exit_code != 0 else None,
                metadata={"exit_code": res.exit_code, "duration_ms": res.duration_ms},
            )
        except Exception as ex:
            return ToolResult(
                tool_name=self.definition.name,
                success=False,
                output="",
                error=f"Execution error during run_test: {ex}",
            )
