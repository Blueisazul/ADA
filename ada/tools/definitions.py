"""
Canonical Tool Definition and Metadata Models for ADA 0.5-C.
Provides typed, immutable, declarative models for tool capabilities, effects,
risk levels, approval metadata, and abstract runtime requirements.

Independent of physical execution runtimes, PolicyEngine, AgentLoop,
sessions, and Orchestrator.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, Mapping, Optional


def _freeze_deep(value: Any) -> Any:
    """
    Recursively freezes nested collections into immutable structures using stdlib.
    - dict -> MappingProxyType
    - list -> tuple
    - set -> frozenset
    """
    if isinstance(value, (dict, MappingProxyType)):
        return MappingProxyType({k: _freeze_deep(v) for k, v in value.items()})
    elif isinstance(value, (list, tuple)):
        return tuple(_freeze_deep(v) for v in value)
    elif isinstance(value, (set, frozenset)):
        return frozenset(_freeze_deep(v) for v in value)
    return value


def _unfreeze_deep(value: Any) -> Any:
    """
    Recursively converts frozen structures back into standard mutable dicts/lists
    for serialization or backward-compatible schema consumers.
    """
    if isinstance(value, (dict, MappingProxyType)):
        return {k: _unfreeze_deep(v) for k, v in value.items()}
    elif isinstance(value, (list, tuple)):
        return [_unfreeze_deep(v) for v in value]
    elif isinstance(value, (set, frozenset)):
        return [_unfreeze_deep(v) for v in value]
    return value


class ToolCapability(str, Enum):
    """
    Technical OS or subsystem capability required by a tool.
    Describes technical requirements; does NOT imply authorization or permission.
    """
    # Filesystem
    FS_READ = "fs.read"
    FS_WRITE = "fs.write"
    FS_DELETE = "fs.delete"

    # Execution & Process Control
    PROCESS_SPAWN = "process.spawn"
    PROCESS_KILL = "process.kill"

    # Network
    NET_OUTBOUND = "net.outbound"

    # Version Control System
    VCS_READ = "vcs.read"
    VCS_MUTATE = "vcs.mutate"

    # Environment
    ENV_READ = "env.read"


class ToolEffect(str, Enum):
    """
    Concrete consequence or mutation on external or workspace state.
    Orthogonal to ToolCapability.
    """
    NONE = "none"
    WORKSPACE_MODIFY = "workspace.modify"
    WORKSPACE_DELETE = "workspace.delete"
    SYSTEM_EXECUTE = "system.execute"
    NETWORK_TRANSMIT = "network.transmit"
    VCS_STATE_CHANGE = "vcs.state_change"


class ToolRisk(str, Enum):
    """
    Intrinsic risk classification level for audit and governance metadata.
    Does NOT grant authorization or automatically forbid execution.
    """
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ToolApprovalRequirement(str, Enum):
    """
    Declarative metadata describing human confirmation propensity.
    Does NOT decide actual approval; PolicyEngine decides PolicyVerdict.
    """
    NEVER = "never"
    CONTEXTUAL = "contextual"
    ALWAYS = "always"


ALLOWED_EXECUTION_TYPES: FrozenSet[str] = frozenset({
    "in_process",
    "subprocess",
    "isolated",
})


@dataclass(frozen=True)
class RuntimeRequirements:
    """
    Abstract execution environment requirements for a tool.
    Decoupled from specific sandbox engines (Win32JobManager, AppContainer, Docker).
    """
    execution_type: str = "in_process"
    requires_network: bool = False
    requires_workspace_write: bool = False
    timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.execution_type not in ALLOWED_EXECUTION_TYPES:
            raise ValueError(
                f"Invalid execution_type '{self.execution_type}'. "
                f"Allowed values: {sorted(list(ALLOWED_EXECUTION_TYPES))}"
            )
        if self.timeout_seconds <= 0:
            raise ValueError(f"timeout_seconds must be positive, got {self.timeout_seconds}")


CANONICAL_TARGET_PATH_PARAMS: Dict[str, Tuple[str, ...]] = {
    "read_files": ("paths",),
    "list_files": ("path",),
    "search": ("path",),
    "apply_patch": ("path",),
    "shell": ("cwd",),
    "run_tests": ("paths",),
    "git": ("path", "repo_path"),
    "fetch_web": (),
    "search_web": (),
}


@dataclass(frozen=True)
class ToolDefinition:
    """
    Canonical, immutable specification of an available tool in ADA.

    INVARIANTS:
    - Purely declarative metadata.
    - Does NOT grant authorization.
    - Does NOT perform physical execution.
    - Collections and attributes are deeply immutable.
    """
    name: str
    description: str
    input_schema: Mapping[str, Any] = field(default_factory=dict)
    capabilities: FrozenSet[ToolCapability] = field(default_factory=frozenset)
    effects: FrozenSet[ToolEffect] = field(default_factory=frozenset)
    risk: ToolRisk = ToolRisk.LOW
    approval: ToolApprovalRequirement = ToolApprovalRequirement.NEVER
    runtime_requirements: RuntimeRequirements = field(default_factory=RuntimeRequirements)
    tags: FrozenSet[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        clean_name = str(self.name).strip().lower()
        if not clean_name:
            raise ValueError("ToolDefinition name cannot be empty.")
        object.__setattr__(self, "name", clean_name)

        # Enforce deep immutability for input_schema
        frozen_schema = _freeze_deep(self.input_schema)
        object.__setattr__(self, "input_schema", frozen_schema)

        # Enforce FrozenSet for collections with type coercion
        if not isinstance(self.capabilities, frozenset):
            coerced_caps = frozenset(
                ToolCapability(c) if isinstance(c, str) and not isinstance(c, ToolCapability) else c
                for c in self.capabilities
            )
            object.__setattr__(self, "capabilities", coerced_caps)
        else:
            coerced_caps = frozenset(
                ToolCapability(c) if isinstance(c, str) and not isinstance(c, ToolCapability) else c
                for c in self.capabilities
            )
            object.__setattr__(self, "capabilities", coerced_caps)

        if not isinstance(self.effects, frozenset):
            coerced_effects = frozenset(
                ToolEffect(e) if isinstance(e, str) and not isinstance(e, ToolEffect) else e
                for e in self.effects
            )
            object.__setattr__(self, "effects", coerced_effects)
        else:
            coerced_effects = frozenset(
                ToolEffect(e) if isinstance(e, str) and not isinstance(e, ToolEffect) else e
                for e in self.effects
            )
            object.__setattr__(self, "effects", coerced_effects)

        if not isinstance(self.tags, frozenset):
            object.__setattr__(self, "tags", frozenset(str(t).strip().lower() for t in self.tags if str(t).strip()))
        else:
            object.__setattr__(self, "tags", frozenset(str(t).strip().lower() for t in self.tags if str(t).strip()))

        # Enforce Enum types
        if isinstance(self.risk, str) and not isinstance(self.risk, ToolRisk):
            object.__setattr__(self, "risk", ToolRisk(self.risk.lower()))
        if isinstance(self.approval, str) and not isinstance(self.approval, ToolApprovalRequirement):
            object.__setattr__(self, "approval", ToolApprovalRequirement(self.approval.lower()))

        # Enforce RuntimeRequirements type
        if not isinstance(self.runtime_requirements, RuntimeRequirements):
            raise TypeError(
                f"runtime_requirements must be a RuntimeRequirements instance, got {type(self.runtime_requirements).__name__}"
            )


    @property
    def is_mutating(self) -> bool:
        """Derived property indicating whether any effect mutates the workspace."""
        return any(e in (ToolEffect.WORKSPACE_MODIFY, ToolEffect.WORKSPACE_DELETE) for e in self.effects)

    @property
    def target_path_params(self) -> Tuple[str, ...]:
        """Parameter names in tool arguments that contain target file/directory paths."""
        clean_name = str(self.name).strip().lower()
        return CANONICAL_TARGET_PATH_PARAMS.get(clean_name, ())

    def extract_target_paths(self, arguments: Dict[str, Any]) -> Tuple[str, ...]:
        """
        Deterministically extracts target paths from tool invocation arguments
        based on target_path_params declared for this tool definition.
        """
        if not isinstance(arguments, dict):
            return ()
        paths: List[str] = []
        for param in self.target_path_params:
            if param in arguments:
                val = arguments[param]
                if isinstance(val, str) and val.strip():
                    paths.append(val.strip())
                elif isinstance(val, (list, tuple)):
                    for item in val:
                        if isinstance(item, str) and item.strip():
                            paths.append(item.strip())
        return tuple(paths)


    @property
    def argument_schema(self) -> Dict[str, Any]:
        """Backward-compatibility alias returning mutable dictionary representation of input_schema."""
        return _unfreeze_deep(self.input_schema)

    @property
    def parameters(self) -> Dict[str, Any]:
        """Backward-compatibility alias returning mutable dictionary representation of input_schema."""
        return _unfreeze_deep(self.input_schema)

    def to_dict(self) -> Dict[str, Any]:
        """Returns serializable dictionary for dispatcher / model completion."""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": _unfreeze_deep(self.input_schema),
            "capabilities": [c.value for c in self.capabilities],
            "effects": [e.value for e in self.effects],
            "risk": self.risk.value,
            "approval": self.approval.value,
            "is_mutating": self.is_mutating,
        }


def create_canonical_tool_definitions() -> Dict[str, ToolDefinition]:
    """
    Constructs the canonical ToolDefinitions for the 9 built-in tools of ADA.
    """
    from ada.tools.schemas import (
        APPLY_PATCH,
        FETCH_WEB,
        GIT,
        LIST_FILES,
        READ_FILES,
        RUN_TESTS,
        SEARCH,
        SEARCH_WEB,
        SHELL,
    )

    return {
        "read_files": ToolDefinition(
            name="read_files",
            description="Read text files inside the workspace.",
            input_schema=READ_FILES,
            capabilities=frozenset({ToolCapability.FS_READ}),
            effects=frozenset({ToolEffect.NONE}),
            risk=ToolRisk.LOW,
            approval=ToolApprovalRequirement.NEVER,
            runtime_requirements=RuntimeRequirements(
                execution_type="in_process",
                requires_network=False,
                requires_workspace_write=False,
                timeout_seconds=30.0,
            ),
            tags=frozenset({"filesystem", "read"}),
        ),
        "list_files": ToolDefinition(
            name="list_files",
            description="List files inside the workspace.",
            input_schema=LIST_FILES,
            capabilities=frozenset({ToolCapability.FS_READ}),
            effects=frozenset({ToolEffect.NONE}),
            risk=ToolRisk.LOW,
            approval=ToolApprovalRequirement.NEVER,
            runtime_requirements=RuntimeRequirements(
                execution_type="in_process",
                requires_network=False,
                requires_workspace_write=False,
                timeout_seconds=30.0,
            ),
            tags=frozenset({"filesystem", "read"}),
        ),
        "search": ToolDefinition(
            name="search",
            description="Search text in workspace files.",
            input_schema=SEARCH,
            capabilities=frozenset({ToolCapability.FS_READ}),
            effects=frozenset({ToolEffect.NONE}),
            risk=ToolRisk.LOW,
            approval=ToolApprovalRequirement.NEVER,
            runtime_requirements=RuntimeRequirements(
                execution_type="in_process",
                requires_network=False,
                requires_workspace_write=False,
                timeout_seconds=30.0,
            ),
            tags=frozenset({"filesystem", "search"}),
        ),
        "apply_patch": ToolDefinition(
            name="apply_patch",
            description="Apply a guarded content patch to one workspace file.",
            input_schema=APPLY_PATCH,
            capabilities=frozenset({ToolCapability.FS_WRITE}),
            effects=frozenset({ToolEffect.WORKSPACE_MODIFY}),
            risk=ToolRisk.HIGH,
            approval=ToolApprovalRequirement.CONTEXTUAL,
            runtime_requirements=RuntimeRequirements(
                execution_type="in_process",
                requires_network=False,
                requires_workspace_write=True,
                timeout_seconds=30.0,
            ),
            tags=frozenset({"filesystem", "write", "patch"}),
        ),
        "shell": ToolDefinition(
            name="shell",
            description="Run one approved executable with structured arguments.",
            input_schema=SHELL,
            capabilities=frozenset({ToolCapability.PROCESS_SPAWN}),
            effects=frozenset({ToolEffect.SYSTEM_EXECUTE}),
            risk=ToolRisk.CRITICAL,
            approval=ToolApprovalRequirement.ALWAYS,
            runtime_requirements=RuntimeRequirements(
                execution_type="subprocess",
                requires_network=False,
                requires_workspace_write=False,
                timeout_seconds=30.0,
            ),
            tags=frozenset({"execution", "process", "shell"}),
        ),
        "run_tests": ToolDefinition(
            name="run_tests",
            description="Run Python unittest in the authorized workspace.",
            input_schema=RUN_TESTS,
            capabilities=frozenset({ToolCapability.PROCESS_SPAWN}),
            effects=frozenset({ToolEffect.SYSTEM_EXECUTE}),
            risk=ToolRisk.MEDIUM,
            approval=ToolApprovalRequirement.CONTEXTUAL,
            runtime_requirements=RuntimeRequirements(
                execution_type="subprocess",
                requires_network=False,
                requires_workspace_write=False,
                timeout_seconds=30.0,
            ),
            tags=frozenset({"execution", "testing"}),
        ),
        "git": ToolDefinition(
            name="git",
            description="Inspect the authorized Git workspace or create a reviewed branch.",
            input_schema=GIT,
            capabilities=frozenset({ToolCapability.VCS_READ, ToolCapability.VCS_MUTATE}),
            effects=frozenset({ToolEffect.NONE, ToolEffect.VCS_STATE_CHANGE}),
            risk=ToolRisk.HIGH,
            approval=ToolApprovalRequirement.CONTEXTUAL,
            runtime_requirements=RuntimeRequirements(
                execution_type="subprocess",
                requires_network=False,
                requires_workspace_write=False,
                timeout_seconds=30.0,
            ),
            tags=frozenset({"vcs", "git"}),
        ),
        "fetch_web": ToolDefinition(
            name="fetch_web",
            description="Fetch HTTP/HTTPS content as untrusted external data.",
            input_schema=FETCH_WEB,
            capabilities=frozenset({ToolCapability.NET_OUTBOUND}),
            effects=frozenset({ToolEffect.NETWORK_TRANSMIT}),
            risk=ToolRisk.MEDIUM,
            approval=ToolApprovalRequirement.CONTEXTUAL,
            runtime_requirements=RuntimeRequirements(
                execution_type="in_process",
                requires_network=True,
                requires_workspace_write=False,
                timeout_seconds=15.0,
            ),
            tags=frozenset({"network", "web"}),
        ),
        "search_web": ToolDefinition(
            name="search_web",
            description="Search configured sources and return untrusted URL results.",
            input_schema=SEARCH_WEB,
            capabilities=frozenset({ToolCapability.NET_OUTBOUND}),
            effects=frozenset({ToolEffect.NETWORK_TRANSMIT}),
            risk=ToolRisk.LOW,
            approval=ToolApprovalRequirement.NEVER,
            runtime_requirements=RuntimeRequirements(
                execution_type="in_process",
                requires_network=True,
                requires_workspace_write=False,
                timeout_seconds=15.0,
            ),
            tags=frozenset({"network", "web", "search"}),
        ),
    }


CANONICAL_TOOL_DEFINITIONS = create_canonical_tool_definitions()


def get_canonical_tool_definition(name: str) -> Optional[ToolDefinition]:
    """Returns canonical ToolDefinition for a given tool name, or None if not a built-in."""
    clean = str(name).strip().lower()
    return CANONICAL_TOOL_DEFINITIONS.get(clean)


__all__ = [
    "ToolCapability",
    "ToolEffect",
    "ToolRisk",
    "ToolApprovalRequirement",
    "ALLOWED_EXECUTION_TYPES",
    "RuntimeRequirements",
    "ToolDefinition",
    "CANONICAL_TOOL_DEFINITIONS",
    "create_canonical_tool_definitions",
    "get_canonical_tool_definition",
]
