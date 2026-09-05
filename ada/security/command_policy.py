import shlex

from ada.security.git_policy import validate_git_command
from ada.security.permissions import Policy
from ada.security.capabilities import Capability


def validate_command(command: str, policy: Policy) -> None:
    if not policy.allows(Capability.EXECUTE_COMMANDS):
        raise PermissionError("Command execution capability is disabled")
    tokens = [token.lower() for token in shlex.split(command, posix=False)]
    if any(word in command.lower() for word in policy.denied_commands):
        raise PermissionError("Command is denied by policy")
    validate_git_command(command)
    if policy.allowed_commands and not tokens:
        raise PermissionError("Empty command")
    if policy.allowed_commands and tokens[0] not in {item.lower() for item in policy.allowed_commands}:
        raise PermissionError("Command executable is not allowed")
