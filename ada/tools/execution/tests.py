from pathlib import Path

from ada.tools.execution.command import CommandSpec, ResourceLimits, execute_command
from ada.tools.execution.shell import CommandResult


def run_tests(workspace: Path, arguments: tuple[str, ...] = ("-m", "unittest", "discover", "-s", "."), timeout: float = 30.0, max_output_chars: int = 20_000) -> str:
    args_list = list(arguments)
    if "-m" not in args_list:
        args_list = ["-m", "unittest"] + args_list
    spec = CommandSpec.create(
        "python",
        args_list,
        workspace,
        timeout_seconds=timeout,
        resource_limits=ResourceLimits(max_output_chars=max_output_chars),
    )
    exit_code, output, truncated, duration_ms = execute_command(spec)
    return CommandResult("python", tuple(args_list), str(workspace.resolve()), exit_code, output, duration_ms, truncated, "deny", timeout)
