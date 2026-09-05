from dataclasses import dataclass, field
from pathlib import Path

from ada.security.capabilities import Capability


@dataclass(frozen=True)
class Policy:
    workspace_root: Path
    allowed_paths: tuple[Path, ...] = ()
    denied_paths: tuple[Path, ...] = ()
    capabilities: frozenset[Capability] = frozenset({Capability.READ_FILES, Capability.QUERY_MODELS})
    allowed_commands: tuple[str, ...] = ()
    denied_commands: tuple[str, ...] = ("format", "shutdown", "reboot", "diskpart")
    approval_required: frozenset[Capability] = frozenset({Capability.WRITE_FILES, Capability.EXECUTE_COMMANDS})
    auto_approve: bool = False

    def allows(self, capability: Capability) -> bool:
        return capability in self.capabilities

    def needs_approval(self, capability: Capability) -> bool:
        return capability in self.approval_required and not self.auto_approve

    def path_allowed(self, path: Path) -> bool:
        resolved = path.resolve(strict=False)
        if resolved == self.workspace_root or self.workspace_root not in resolved.parents:
            return False
        if any(resolved == denied or denied in resolved.parents for denied in self.denied_paths):
            return False
        return not self.allowed_paths or any(resolved == allowed or allowed in resolved.parents for allowed in self.allowed_paths)
