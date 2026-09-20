import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ada.security.git_policy import validate_git_command
from ada.security.path_policy import resolve_workspace_path


NetworkMode = Literal["deny", "inherit"]


@dataclass(frozen=True)
class ResourceLimits:
    max_output_chars: int = 20_000
    max_processes: int | None = None
    max_memory_bytes: int | None = None


@dataclass(frozen=True)
class CommandSpec:
    """
    Specification for running external commands via CommandTool / execute_command.

    Physical OS Security Boundaries:
    - Under SANDBOXED execution, network_mode='deny' is physically enforced at the OS level by AppContainer.
    - Under HOST_CONTAINED execution, network_mode='deny' is a declarative specification
      and is NOT physically enforced at the OS level by the HOST_CONTAINED substrate.
    """
    executable: str
    arguments: tuple[str, ...] = ()
    workspace: Path = Path(".")
    environment: dict[str, str] = field(default_factory=dict)
    timeout_seconds: float = 30.0
    network_mode: NetworkMode = "deny"
    resource_limits: ResourceLimits = field(default_factory=ResourceLimits)

    @classmethod
    def create(
        cls,
        executable: str,
        arguments: list[str] | tuple[str, ...],
        workspace: Path,
        environment: dict[str, str] | None = None,
        timeout_seconds: float = 30.0,
        network_mode: NetworkMode = "deny",
        resource_limits: ResourceLimits | None = None,
    ) -> "CommandSpec":
        if not executable or Path(executable).name != executable:
            raise ValueError("Executable must be a bare approved executable name")
        if any(not isinstance(argument, str) for argument in arguments):
            raise TypeError("Command arguments must be strings")
        if network_mode not in {"deny", "inherit"}:
            raise ValueError("Unsupported network mode")
        if timeout_seconds <= 0:
            raise ValueError("Command timeout must be positive")
        return cls(executable, tuple(arguments), workspace.resolve(), dict(environment or {}), timeout_seconds, network_mode, resource_limits or ResourceLimits())

    def to_execution_spec(self, cancellation_signal: Any = None, execution_mode: Any = None) -> Any:
        from ada.tools.execution.sandbox_manager import ExecutionSpec
        from ada.tools.execution.sandbox import NetworkMode as SBNetworkMode
        from ada.tools.execution.types import ExecutionMode as ExecMode

        net_mode = SBNetworkMode.DENY if self.network_mode == "deny" else SBNetworkMode.ALLOW_INTERNET
        ex_mode = execution_mode if execution_mode is not None else ExecMode.SANDBOXED

        return ExecutionSpec(
            executable=self.executable,
            arguments=self.arguments,
            cwd=self.workspace,
            env=self.environment,
            timeout_seconds=self.timeout_seconds,
            max_output_chars=self.resource_limits.max_output_chars,
            network_mode=net_mode,
            max_processes=self.resource_limits.max_processes,
            max_memory_bytes=self.resource_limits.max_memory_bytes,
            execution_mode=ex_mode,
            cancellation_signal=cancellation_signal,
        )


class CommandPolicyError(PermissionError):
    pass


_DANGEROUS_ENVIRONMENT = {
    "PYTHONPATH", "PYTHONHOME", "NODE_PATH", "RUBYLIB", "PERL5LIB", "CLASSPATH",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
    "ADA_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
}


def resolve_executable(name: str, workspace: Path | None = None) -> str:
    if name.lower() in {"python", "python.exe"}:
        return sys.executable
    if name.lower() in {"py", "py.exe"}:
        raise CommandPolicyError("The Python launcher is not allowed; use the selected Python interpreter")
    if name.lower() in {"git", "git.exe"}:
        raise CommandPolicyError("Git must use the typed Git tool")
    resolved = shutil.which(name)
    if not resolved or Path(resolved).name.lower() != name.lower():
        raise CommandPolicyError(f"Executable is not available from the controlled environment: {name}")
    resolved_path = Path(resolved).resolve()
    if workspace is not None and (workspace == resolved_path or workspace in resolved_path.parents):
        raise CommandPolicyError(f"Workspace-local executable execution is forbidden: {name}")
    return str(resolved_path)


def build_child_environment(spec: CommandSpec) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in _DANGEROUS_ENVIRONMENT
    }
    environment["PYTHONPATH"] = ""
    environment["PYTHONHOME"] = ""
    environment.update({key: value for key, value in spec.environment.items() if key not in _DANGEROUS_ENVIRONMENT})
    if spec.network_mode == "deny":
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            environment.pop(key, None)
    return environment


def validate_command_spec(spec: CommandSpec) -> None:
    if spec.workspace != spec.workspace.resolve():
        raise CommandPolicyError("Command workspace must be resolved")
    if not spec.workspace.is_dir():
        raise CommandPolicyError("Command workspace is not a directory")
    if spec.executable.lower() in {"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "node", "node.exe"}:
        raise CommandPolicyError("Interpreter or shell executable is not allowed by the generic command tool")
    if spec.executable.lower() in {"git", "git.exe"}:
        raise CommandPolicyError("Git must use the typed Git tool")
    if any(argument in {"-c", "--command", "/c", "-Command", "-command"} for argument in spec.arguments):
        raise CommandPolicyError("Inline interpreter commands are not allowed")
    validate_git_command(" ".join((spec.executable, *spec.arguments)))
    for argument in spec.arguments:
        if any(token in argument for token in ("&&", "||", ";", ">", "<", "|", "`")):
            raise CommandPolicyError("Shell syntax is not representable in CommandSpec")
        if argument.startswith(("\\", "/")) or (len(argument) > 1 and argument[1] == ":"):
            try:
                resolved = Path(argument).resolve(strict=False)
            except OSError as error:
                raise CommandPolicyError(f"Invalid command path: {argument}") from error
            if spec.workspace != resolved and spec.workspace not in resolved.parents:
                raise CommandPolicyError("Command argument path is outside the workspace")
            from ada.security.secret_policy import is_secret_file
            if is_secret_file(resolved):
                raise CommandPolicyError(f"Access denied to sensitive file '{resolved.name}' in command arguments")
        else:
            from ada.security.secret_policy import is_secret_file
            candidate = (spec.workspace / argument).resolve(strict=False)
            if is_secret_file(candidate) or is_secret_file(argument):
                raise CommandPolicyError(f"Access denied to sensitive file '{argument}' in command arguments")


def execute_command(spec: CommandSpec, cancellation_signal= None) -> tuple[int, str, bool, int]:
    """
    Executes an approved command using SandboxManager execution substrate.
    Determines execution_mode (SANDBOXED vs HOST_CONTAINED) based on executable origin.

    Substrate Contract:
    - Python host tools execute in HOST_CONTAINED mode under Win32 Job Object limits.
    - Generic tools execute in SANDBOXED mode under AppContainer + Job Object isolation.
    - NetworkMode.DENY is NOT physically enforced at the OS level when executing in HOST_CONTAINED mode.
    """
    import subprocess
    import time

    validate_command_spec(spec)
    executable = resolve_executable(spec.executable, spec.workspace)
    env = build_child_environment(spec)

    if sys.platform == "win32":
        from ada.tools.execution.sandbox_manager import SandboxManager, ExecutionSpec
        from ada.tools.execution.sandbox import NetworkMode

        from ada.tools.execution.types import ExecutionMode

        net_mode = NetworkMode.DENY if spec.network_mode == "deny" else NetworkMode.ALLOW_INTERNET

        exec_mode = ExecutionMode.SANDBOXED
        try:
            p_exec = Path(executable).resolve()
            p_prefix = Path(sys.prefix).resolve()
            if p_exec == p_prefix or p_prefix in p_exec.parents:
                exec_mode = ExecutionMode.HOST_CONTAINED
        except Exception:
            pass

        exec_spec = ExecutionSpec(
            executable=executable,
            arguments=spec.arguments,
            cwd=spec.workspace,
            env=env,
            timeout_seconds=spec.timeout_seconds,
            max_output_chars=spec.resource_limits.max_output_chars,
            network_mode=net_mode,
            max_processes=spec.resource_limits.max_processes,
            execution_mode=exec_mode,
        )

        manager = SandboxManager()
        res = manager.execute(exec_spec, cancellation_signal=cancellation_signal)

        if res.timed_out:
            raise TimeoutError(f"Command timed out after {spec.timeout_seconds:g}s")

        output = (res.stdout + res.stderr).strip()
        truncated = res.output_truncated or len(output) > spec.resource_limits.max_output_chars
        if truncated:
            if len(output) > spec.resource_limits.max_output_chars:
                output = output[:spec.resource_limits.max_output_chars]
            if not output.endswith("[OUTPUT TRUNCATED]"):
                output = output + "\n[OUTPUT TRUNCATED]"

        return res.exit_code, output, truncated, res.duration_ms
    else:
        started = time.monotonic()
        try:
            completed = subprocess.run(
                [executable, *spec.arguments],
                cwd=spec.workspace,
                env=env,
                shell=False,
                capture_output=True,
                text=True,
                timeout=spec.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise TimeoutError(f"Command timed out after {spec.timeout_seconds:g}s") from error
        output = (completed.stdout + completed.stderr).strip()
        truncated = len(output) > spec.resource_limits.max_output_chars
        if truncated:
            output = output[:spec.resource_limits.max_output_chars] + "\n[OUTPUT TRUNCATED]"
        return completed.returncode, output, truncated, int((time.monotonic() - started) * 1000)
