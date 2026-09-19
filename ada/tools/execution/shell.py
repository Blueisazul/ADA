from dataclasses import dataclass
from pathlib import Path

from ada.security.capabilities import Capability
from ada.security.permissions import Policy
from ada.tools.execution.command import CommandSpec, ResourceLimits, execute_command


@dataclass(frozen=True)
class CommandResult:
    executable: str
    arguments: tuple[str, ...]
    workspace: str
    returncode: int
    output: str
    duration_ms: int
    truncated: bool
    network_mode: str
    timeout_seconds: float
    cancelled: bool = False

    def __str__(self) -> str:
        return f"exit_code={self.returncode}\nduration_ms={self.duration_ms}\ntruncated={self.truncated}\n{self.output}"

    def audit_metadata(self) -> dict[str, object]:
        return {"executable": self.executable, "arguments": list(self.arguments), "workspace": self.workspace, "exit_code": self.returncode, "duration_ms": self.duration_ms, "timeout": self.timeout_seconds, "output_truncated": self.truncated, "network_mode": self.network_mode, "cancelled": self.cancelled}


def shell(workspace: Path, policy: Policy, executable: str, arguments: list[str] | tuple[str, ...] = (), timeout: float = 30.0, max_output_chars: int = 20_000, network_mode: str = "deny", cancellation_signal=None) -> CommandResult:
    if not policy.allows(Capability.EXECUTE_COMMANDS):
        raise PermissionError("Command execution capability is disabled")
    spec = CommandSpec.create(executable, arguments, workspace, timeout_seconds=timeout, network_mode=network_mode, resource_limits=ResourceLimits(max_output_chars=max_output_chars))
    exit_code, output, truncated, duration_ms = execute_command(spec, cancellation_signal=cancellation_signal)
    was_cancelled = False
    if cancellation_signal is not None:
        if hasattr(cancellation_signal, "is_requested") and callable(cancellation_signal.is_requested):
            was_cancelled = cancellation_signal.is_requested()
        elif hasattr(cancellation_signal, "is_cancelled") and callable(cancellation_signal.is_cancelled):
            was_cancelled = cancellation_signal.is_cancelled()
    return CommandResult(executable, tuple(arguments), str(workspace.resolve()), exit_code, output, duration_ms, truncated, network_mode, timeout, cancelled=was_cancelled)
