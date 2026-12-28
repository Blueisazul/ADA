"""
Canonical Production Tool Bootstrap for ADA 0.5-C.
Centralizes the composition, wiring, validation, and freezing of the 9 production tools.
"""

from __future__ import annotations

from pathlib import Path
import os
from typing import Any, Callable, Dict, Optional

from ada.security.capabilities import Capability
from ada.security.network_policy import NetworkPolicy
from ada.security.permissions import Policy
from ada.tools.base import Tool
from ada.tools.definitions import (
    CANONICAL_TOOL_DEFINITIONS,
    ToolApprovalRequirement,
    ToolCapability,
    ToolDefinition,
)
from ada.tools.execution.git import GitTool
from ada.tools.execution.shell import shell
from ada.tools.execution.tests import run_tests
from ada.tools.filesystem.list import list_files
from ada.tools.filesystem.patch import apply_patch
from ada.tools.filesystem.read import read_files
from ada.tools.registry import ToolRegistry, ToolRegistryError
from ada.tools.search.text import search
from ada.tools.web.fetch import ControlledWebTool
from ada.tools.web.search import (
    DisabledSearchProvider,
    JsonFileSearchProvider,
    MockSearchProvider,
    SearXNGSearchProvider,
    normalize_search_results,
)

# Explicit, deterministic mapping from canonical ToolCapability to legacy Capability
CANONICAL_TO_LEGACY_CAPABILITY_MAP: Dict[ToolCapability, Capability] = {
    ToolCapability.FS_READ: Capability.READ_FILES,
    ToolCapability.FS_WRITE: Capability.WRITE_FILES,
    ToolCapability.FS_DELETE: Capability.WRITE_FILES,
    ToolCapability.PROCESS_SPAWN: Capability.EXECUTE_COMMANDS,
    ToolCapability.PROCESS_KILL: Capability.EXECUTE_COMMANDS,
    ToolCapability.VCS_READ: Capability.USE_GIT,
    ToolCapability.VCS_MUTATE: Capability.USE_GIT,
    ToolCapability.NET_OUTBOUND: Capability.ACCESS_NETWORK,
}


def derive_legacy_capability(definition: ToolDefinition) -> Capability:
    """
    Deterministically projects canonical ToolDefinition capabilities to legacy Capability.
    - Single projectable capability -> project.
    - Multiple capabilities that converge unequivocally to the same legacy Capability -> project.
    - Multiple diverging capabilities -> raises ValueError.
    - Zero projectable capabilities -> raises ValueError.
    """
    mapped_capabilities = set()
    for cap in definition.capabilities:
        if cap in CANONICAL_TO_LEGACY_CAPABILITY_MAP:
            mapped_capabilities.add(CANONICAL_TO_LEGACY_CAPABILITY_MAP[cap])

    if not mapped_capabilities:
        raise ValueError(
            f"ToolDefinition '{definition.name}' has no projectable canonical capabilities for legacy projection: {definition.capabilities}"
        )
    if len(mapped_capabilities) > 1:
        raise ValueError(
            f"ToolDefinition '{definition.name}' has diverging canonical capabilities projecting to multiple legacy capabilities: {mapped_capabilities}"
        )

    return next(iter(mapped_capabilities))


def derive_legacy_approval(
    definition: ToolDefinition,
    network_policy: Optional[NetworkPolicy] = None,
) -> Callable[[Dict[str, Any]], bool]:
    """
    Derives legacy requires_approval callable from canonical ToolDefinition.approval metadata.
    """
    if definition.name == "git":
        return lambda arguments: arguments.get("operation") in {"create_branch", "stage", "commit", "checkout"}
    if definition.name == "fetch_web":
        return lambda arguments: network_policy.requires_approval(arguments.get("url", "")) if network_policy else True
    if definition.approval == ToolApprovalRequirement.ALWAYS:
        return lambda arguments: True
    if definition.approval == ToolApprovalRequirement.NEVER:
        return lambda arguments: False
    # CONTEXTUAL: in production PolicyEngine handles context-based approvals
    return lambda arguments: False


def build_canonical_tool_registry(
    workspace: Path,
    policy: Policy,
    network_policy: Optional[NetworkPolicy] = None,
    config: Optional[Any] = None,
    search_provider: Optional[Any] = None,
    command_timeout: Optional[float] = None,
    max_output_chars: Optional[int] = None,
    web_timeout: Optional[float] = None,
    web_max_redirects: Optional[int] = None,
    web_max_bytes: Optional[int] = None,
    web_max_chars: Optional[int] = None,
    search_max_results: Optional[int] = None,
    search_timeout: Optional[float] = None,
    search_max_result_chars: Optional[int] = None,
) -> ToolRegistry:
    """
    Constructs, wires, validates, and freezes the canonical ToolRegistry
    for the 9 production tools of ADA.

    Preconditions:
    - workspace must be a Path instance.
    - policy cannot be None.
    """
    # 1. Precondition validation
    if workspace is None or not isinstance(workspace, Path):
        raise TypeError(f"workspace must be a valid Path instance, got {type(workspace).__name__}")
    if policy is None:
        raise ValueError("policy cannot be None")

    # 2. Extract configuration parameters with clean defaults
    cmd_timeout = command_timeout or getattr(config, "command_timeout", 30.0)
    max_chars = max_output_chars or getattr(config, "max_output_chars", 20000)
    w_timeout = web_timeout or getattr(config, "web_timeout", 15.0)
    w_redirects = web_max_redirects or getattr(config, "web_max_redirects", 5)
    w_bytes = web_max_bytes or getattr(config, "web_max_bytes", 5000000)
    w_chars = web_max_chars or getattr(config, "web_max_chars", 50000)
    s_max_results = search_max_results or getattr(config, "search_max_results", 5)
    s_timeout = search_timeout or getattr(config, "search_timeout", 10.0)
    s_max_chars = search_max_result_chars or getattr(config, "search_max_result_chars", 4000)

    net_policy = network_policy or NetworkPolicy()
    s_provider = search_provider
    if s_provider is None:
        results_file = getattr(config, "search_results_file", None)
        searxng_url = getattr(config, "searxng_url", None) or os.environ.get("ADA_SEARXNG_URL", "").strip()
        if results_file:
            s_provider = JsonFileSearchProvider(Path(results_file))
        elif searxng_url:
            s_provider = SearXNGSearchProvider(base_url=searxng_url, timeout_seconds=s_timeout)
        else:
            s_provider = DisabledSearchProvider()

    # 3. Construct handlers
    def _read_files_handler(paths: Any) -> Any:
        return read_files(workspace, paths)

    def _list_files_handler(path: str = "") -> Any:
        return list_files(workspace, path)

    def _search_handler(query: str, path: str = "") -> Any:
        return search(workspace, query, path)

    def _apply_patch_handler(
        path: str,
        content: Optional[str] = None,
        expected_old: Optional[str] = None,
        hunks: Optional[Any] = None,
        dry_run: bool = False,
    ) -> Any:
        return apply_patch(workspace, path, content=content, expected_old=expected_old, hunks=hunks, dry_run=dry_run)

    def _shell_handler(executable: str, arguments: Any, network_mode: str = "deny") -> Any:
        return shell(workspace, policy, executable, arguments, cmd_timeout, max_chars, network_mode)

    def _run_tests_handler(arguments: Any = ()) -> Any:
        return run_tests(workspace, tuple(arguments), cmd_timeout, max_chars)

    git_tool = GitTool(workspace, policy, cmd_timeout, max_chars)
    _git_handler = git_tool.execute

    web_tool = ControlledWebTool(
        net_policy,
        timeout_seconds=w_timeout,
        max_redirects=w_redirects,
        max_response_bytes=w_bytes,
        max_output_chars=w_chars,
    )
    _fetch_web_handler = web_tool.fetch

    def _search_web_handler(query: str, max_results: int = s_max_results) -> Any:
        return normalize_search_results(
            query,
            s_provider,
            max_results,
            net_policy,
            max_duration_seconds=s_timeout,
            max_result_chars=s_max_chars,
        )

    handlers: Dict[str, Any] = {
        "read_files": _read_files_handler,
        "list_files": _list_files_handler,
        "search": _search_handler,
        "apply_patch": _apply_patch_handler,
        "shell": _shell_handler,
        "run_tests": _run_tests_handler,
        "git": _git_handler,
        "fetch_web": _fetch_web_handler,
        "search_web": _search_web_handler,
    }

    # 4. Wire into ToolRegistry
    registry = ToolRegistry()
    for name, canonical_def in CANONICAL_TOOL_DEFINITIONS.items():
        handler = handlers[name]
        legacy_cap = derive_legacy_capability(canonical_def)
        legacy_approval_fn = derive_legacy_approval(canonical_def, net_policy)

        tool_adapter = Tool(
            name_or_def=canonical_def,
            executor=handler,
            capability=legacy_cap,
            requires_approval=legacy_approval_fn,
        )
        tool_adapter._custom_executor = handler
        registry.register(tool_adapter)

    # 5. Validate complete catalog integrity
    registered_names = set(registry._definitions.keys())
    canonical_names = set(CANONICAL_TOOL_DEFINITIONS.keys())
    if registered_names != canonical_names:
        missing = canonical_names - registered_names
        extra = registered_names - canonical_names
        raise ToolRegistryError(
            f"Bootstrap catalog integrity mismatch. Missing: {missing}, Extra: {extra}"
        )

    # 6. Freeze registry
    registry.freeze()
    return registry


__all__ = [
    "CANONICAL_TO_LEGACY_CAPABILITY_MAP",
    "derive_legacy_capability",
    "derive_legacy_approval",
    "build_canonical_tool_registry",
]
