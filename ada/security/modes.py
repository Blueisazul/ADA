from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Optional, Set


class Capability(str, Enum):
    READ_WORKSPACE = "READ_WORKSPACE"
    WRITE_WORKSPACE = "WRITE_WORKSPACE"
    DELETE_WORKSPACE = "DELETE_WORKSPACE"
    EXECUTE_COMMAND = "EXECUTE_COMMAND"
    NETWORK_ACCESS = "NETWORK_ACCESS"
    GIT_READ = "GIT_READ"
    GIT_MUTATE = "GIT_MUTATE"


TOOL_CAPABILITY_MAP: Dict[str, Capability] = {
    # Read-only inspection tools
    "read_file": Capability.READ_WORKSPACE,
    "read_files": Capability.READ_WORKSPACE,
    "list_files": Capability.READ_WORKSPACE,
    "search_text": Capability.READ_WORKSPACE,
    "search": Capability.READ_WORKSPACE,
    "inspect_symbol": Capability.READ_WORKSPACE,
    # Workspace mutating tools
    "write_file": Capability.WRITE_WORKSPACE,
    "apply_patch": Capability.WRITE_WORKSPACE,
    "create_file": Capability.WRITE_WORKSPACE,
    "delete_file": Capability.DELETE_WORKSPACE,
    "unlink": Capability.DELETE_WORKSPACE,
    # System execution tools
    "shell": Capability.EXECUTE_COMMAND,
    "run_tests": Capability.EXECUTE_COMMAND,
    "execute_command": Capability.EXECUTE_COMMAND,
    "run_test": Capability.EXECUTE_COMMAND,
    # Network tools
    "fetch_web": Capability.NETWORK_ACCESS,
    "search_web": Capability.NETWORK_ACCESS,
    # Git tools
    "git": Capability.GIT_READ,
    # Data & Knowledge AI tools (Phase 4.3)
    "knowledge_search": Capability.READ_WORKSPACE,
    "dataset_profile": Capability.READ_WORKSPACE,
    "dataset_query": Capability.READ_WORKSPACE,
    "knowledge_ingest": Capability.WRITE_WORKSPACE,
}


# Dynamic governed tool capabilities (e.g., explicitly allowlisted MCP tools).
# Never overrides static built-in entries in TOOL_CAPABILITY_MAP.
_DYNAMIC_TOOL_CAPABILITIES: Dict[str, Capability] = {}


def register_tool_capability(tool_name: str, capability: Capability) -> None:
    """Explicitly registers a governed capability for an external/MCP tool (fail-closed)."""
    if not isinstance(capability, Capability):
        raise TypeError(f"capability must be a Capability enum, got {type(capability).__name__}")
    clean_name = str(tool_name or "").strip().lower()
    if not clean_name:
        raise ValueError("tool_name must be a non-empty string.")
    if clean_name in TOOL_CAPABILITY_MAP:
        raise ValueError(f"Cannot override built-in capability mapping for '{clean_name}'.")
    _DYNAMIC_TOOL_CAPABILITIES[clean_name] = capability


def unregister_tool_capability(tool_name: str) -> None:
    """Removes a dynamically registered external/MCP tool capability."""
    clean_name = str(tool_name or "").strip().lower()
    _DYNAMIC_TOOL_CAPABILITIES.pop(clean_name, None)


def get_tool_capability(tool_name: str, arguments: Optional[Dict] = None) -> Optional[Capability]:
    clean_name = str(tool_name).strip().lower()
    if clean_name == "git" and arguments and isinstance(arguments, dict):
        op = arguments.get("operation", "")
        if op in {"create_branch", "stage", "commit", "checkout"}:
            return Capability.GIT_MUTATE
        return Capability.GIT_READ
    if clean_name in TOOL_CAPABILITY_MAP:
        return TOOL_CAPABILITY_MAP[clean_name]
    return _DYNAMIC_TOOL_CAPABILITIES.get(clean_name)


@dataclass(frozen=True)
class ModeDefinition:
    slug: str
    name: str
    description: str
    allowed_capabilities: Set[Capability]
    approval_required_capabilities: Set[Capability] = field(default_factory=set)
    prompt_guidance: str = ""


class ModeRegistry:
    _modes: Dict[str, ModeDefinition] = {}

    @classmethod
    def register(cls, mode_def: ModeDefinition) -> None:
        cls._modes[mode_def.slug.upper()] = mode_def

    @classmethod
    def get(cls, mode_slug: str) -> Optional[ModeDefinition]:
        if not mode_slug or not isinstance(mode_slug, str):
            return None
        return cls._modes.get(mode_slug.strip().upper())

    @classmethod
    def has(cls, mode_slug: str) -> bool:
        if not mode_slug or not isinstance(mode_slug, str):
            return False
        return mode_slug.strip().upper() in cls._modes


# Register canonical initial modes: ASK, ARCHITECT, CODE
ModeRegistry.register(
    ModeDefinition(
        slug="ASK",
        name="Ask Mode",
        description="Read-only consultation and analysis mode. Workspace mutations and command executions are denied.",
        allowed_capabilities={
            Capability.READ_WORKSPACE,
            Capability.NETWORK_ACCESS,
            Capability.GIT_READ,
        },
        approval_required_capabilities=set(),
        prompt_guidance=(
            "You are operating in ASK mode. You can answer questions, analyze existing code, and inspect the workspace, "
            "but you CANNOT modify files, delete files, execute commands, or mutate Git branches."
        ),
    )
)

ModeRegistry.register(
    ModeDefinition(
        slug="ARCHITECT",
        name="Architect Mode",
        description="Structural analysis and planning mode. Workspace mutations and command executions are denied in MVP.",
        allowed_capabilities={
            Capability.READ_WORKSPACE,
            Capability.NETWORK_ACCESS,
            Capability.GIT_READ,
        },
        approval_required_capabilities=set(),
        prompt_guidance=(
            "You are operating in ARCHITECT mode. Focus on system design, structural analysis, and generating structured execution plans. "
            "Workspace mutations and code edits are prohibited in this mode."
        ),
    )
)

ModeRegistry.register(
    ModeDefinition(
        slug="CODE",
        name="Code Mode",
        description="Implementation mode. Full inspection, editing, test execution, and safe mutation capabilities enabled.",
        allowed_capabilities={
            Capability.READ_WORKSPACE,
            Capability.WRITE_WORKSPACE,
            Capability.DELETE_WORKSPACE,
            Capability.EXECUTE_COMMAND,
            Capability.NETWORK_ACCESS,
            Capability.GIT_READ,
            Capability.GIT_MUTATE,
        },
        approval_required_capabilities={
            Capability.WRITE_WORKSPACE,
            Capability.DELETE_WORKSPACE,
            Capability.EXECUTE_COMMAND,
            Capability.GIT_MUTATE,
        },
        prompt_guidance=(
            "You are operating in CODE mode. You have full permission to read, inspect, modify code, and execute tests "
            "under security policy and checkpoint protection."
        ),
    )
)
