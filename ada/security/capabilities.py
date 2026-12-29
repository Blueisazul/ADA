"""
Legacy Capability Enum and Deterministic Canonical Bridge (AD-23.2 / Block 5.5).

Preserves full backward compatibility for existing consumers of
`ada.security.capabilities.Capability` while providing an explicit, fail-closed
bidirectional bridge to the canonical `ada.security.modes.Capability` used by
`PolicyEngine` and `ModeRegistry`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Optional

from ada.security.modes import Capability as CanonicalCapability


class Capability(StrEnum):
    READ_FILES = "read_files"
    WRITE_FILES = "write_files"
    EXECUTE_COMMANDS = "execute_commands"
    USE_GIT = "use_git"
    ACCESS_NETWORK = "access_network"
    QUERY_MODELS = "query_models"


_LEGACY_TO_CANONICAL: dict[Capability, CanonicalCapability] = {
    Capability.READ_FILES: CanonicalCapability.READ_WORKSPACE,
    Capability.WRITE_FILES: CanonicalCapability.WRITE_WORKSPACE,
    Capability.EXECUTE_COMMANDS: CanonicalCapability.EXECUTE_COMMAND,
    Capability.USE_GIT: CanonicalCapability.GIT_READ,
    Capability.ACCESS_NETWORK: CanonicalCapability.NETWORK_ACCESS,
}

_CANONICAL_TO_LEGACY: dict[CanonicalCapability, Capability] = {
    CanonicalCapability.READ_WORKSPACE: Capability.READ_FILES,
    CanonicalCapability.WRITE_WORKSPACE: Capability.WRITE_FILES,
    CanonicalCapability.DELETE_WORKSPACE: Capability.WRITE_FILES,
    CanonicalCapability.EXECUTE_COMMAND: Capability.EXECUTE_COMMANDS,
    CanonicalCapability.NETWORK_ACCESS: Capability.ACCESS_NETWORK,
    CanonicalCapability.GIT_READ: Capability.USE_GIT,
    CanonicalCapability.GIT_MUTATE: Capability.USE_GIT,
}


def to_canonical_capability(cap: Capability | CanonicalCapability) -> Optional[CanonicalCapability]:
    """Maps a legacy or canonical Capability to the canonical PolicyEngine Capability (fail-closed None if unmapped)."""
    if isinstance(cap, CanonicalCapability):
        return cap
    if isinstance(cap, Capability):
        return _LEGACY_TO_CANONICAL.get(cap)
    return None


def from_canonical_capability(cap: CanonicalCapability | Capability) -> Optional[Capability]:
    """Projects a canonical PolicyEngine Capability to its legacy Capability counterpart."""
    if isinstance(cap, Capability):
        return cap
    if isinstance(cap, CanonicalCapability):
        return _CANONICAL_TO_LEGACY.get(cap)
    return None
