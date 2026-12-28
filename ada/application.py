import os
from pathlib import Path
from typing import Any

from ada.agent.loop import AgentLoop
from ada.config.loader import load_config
from ada.config.providers import ProviderConfigStore
from ada.models.base import ModelProvider
from ada.models.registry import create_provider
from ada.models.router import ModelRouter
from ada.orchestrator import PlanDrivenOrchestrator
from ada.planning.adapter import ProviderLLMClientAdapter
from ada.planning.planner import QwenPlanner, StructuredPlanner
from ada.planning.validator import PlanValidator
from ada.security.capabilities import Capability
from ada.security.path_policy import resolve_workspace
from ada.security.permissions import Policy
from ada.security.network_policy import NetworkPolicy
from ada.security.policy_engine import PolicyEngine
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.bootstrap import build_canonical_tool_registry
from ada.tools.dispatcher import ToolDispatcher
from ada.verification.engine import VerificationEngine


_DEFAULT_CHECKPOINT = object()


def _build_base_components(
    root: Path | None = None,
    approval_callback=None,
    workspace_override: Path | None = None,
    pending_approval_store: Any = None,
    checkpoint_manager: Any = _DEFAULT_CHECKPOINT,
    event_stream: Any = None,
) -> tuple[ModelProvider, ToolDispatcher, Path, Any]:
    config = load_config(root)
    profile = ProviderConfigStore(config.provider_config_path).get(os.getenv("ADA_PROVIDER_PROFILE", ""))
    provider = profile.provider if profile else config.provider
    model_name = profile.model if profile else config.model
    base_url = profile.base_url if profile and profile.base_url else config.base_url
    api_key = os.getenv(profile.api_key_env) if profile and profile.api_key_env else config.api_key
    workspace = resolve_workspace(workspace_override or config.workspace)
    policy = Policy(
        workspace_root=workspace,
        capabilities=frozenset({
            Capability.READ_FILES,
            Capability.WRITE_FILES,
            Capability.EXECUTE_COMMANDS,
            Capability.USE_GIT,
            Capability.ACCESS_NETWORK,
            Capability.QUERY_MODELS,
        }),
    )
    allowed_domains = tuple(item.strip().lower() for item in os.getenv("ADA_WEB_ALLOWED_DOMAINS", "").split(",") if item.strip())
    network_policy = NetworkPolicy(allowed_domains=allowed_domains)
    registry = build_canonical_tool_registry(
        workspace=workspace,
        policy=policy,
        network_policy=network_policy,
        config=config,
    )
    policy_engine = PolicyEngine(policy)
    if pending_approval_store is not None:
        approval_mgr = ApprovalManager(store=pending_approval_store)
    elif approval_callback is not None:
        if hasattr(approval_callback, "request_approval"):
            approval_mgr = ApprovalManager(store=approval_callback)
        else:
            approval_mgr = ApprovalManager(callback=approval_callback)
    else:
        approval_mgr = ApprovalManager()

    if checkpoint_manager is _DEFAULT_CHECKPOINT:
        from ada.checkpoint.manager import CheckpointManager
        cp_mgr = CheckpointManager(workspace, event_stream=event_stream)
    else:
        cp_mgr = checkpoint_manager

    dispatcher = ToolDispatcher(
        registry,
        policy,
        approval_mgr,
        AuditLog(root_path(root, ".ada/audit.jsonl"), tuple(value for value in (api_key,) if value)),
        checkpoint_manager=cp_mgr,
        policy_engine=policy_engine,
    )
    mode = config.execution_mode or config.router_mode
    if mode:
        local_p = create_provider(config.local_provider, config.local_model, api_key, config.base_url, config.model_timeout)
        cloud_p = create_provider(config.cloud_provider, config.cloud_model, api_key, config.base_url, config.model_timeout)
        model = ModelRouter(
            mode=mode,
            local_provider=local_p,
            cloud_provider=cloud_p,
            allow_cloud_fallback=config.allow_cloud_fallback,
        )
    else:
        model = create_provider(provider, model_name, api_key, base_url, config.model_timeout)
    return model, dispatcher, workspace, config


def build_application(
    root: Path | None = None,
    approval_callback=None,
    workspace_override: Path | None = None,
    checkpoint_manager: Any = _DEFAULT_CHECKPOINT,
    event_stream: Any = None,
) -> tuple[AgentLoop, Path]:
    """Preserves 100% backward compatibility for existing callers expecting (AgentLoop, Path)."""
    model, dispatcher, workspace, config = _build_base_components(
        root,
        approval_callback,
        workspace_override,
        checkpoint_manager=checkpoint_manager,
        event_stream=event_stream,
    )
    loop = AgentLoop(model, dispatcher, str(workspace), config.max_iterations, config.max_errors)
    if event_stream is not None:
        loop.event_stream = event_stream
    return loop, workspace


def build_orchestrated_application(
    root: Path | None = None,
    approval_callback=None,
    workspace_override: Path | None = None,
    pending_approval_store: Any = None,
    checkpoint_manager: Any = _DEFAULT_CHECKPOINT,
    event_stream: Any = None,
) -> tuple[PlanDrivenOrchestrator, AgentLoop, Path]:
    """Builds the complete production application stack with PlanDrivenOrchestrator."""
    model, dispatcher, workspace, config = _build_base_components(
        root,
        approval_callback,
        workspace_override,
        pending_approval_store=pending_approval_store,
        checkpoint_manager=checkpoint_manager,
        event_stream=event_stream,
    )
    loop = AgentLoop(model, dispatcher, str(workspace), config.max_iterations, config.max_errors)
    if event_stream is not None:
        loop.event_stream = event_stream
    planner = StructuredPlanner(model, workspace=workspace)
    validator = PlanValidator()
    verifier = VerificationEngine(workspace)
    orchestrator = PlanDrivenOrchestrator(
        planner=planner,
        agent_loop=loop,
        verification_engine=verifier,
        validator=validator,
        workspace=workspace,
        event_stream=event_stream,
        checkpoint_manager=dispatcher.checkpoint_manager,
        policy_engine=dispatcher.policy_engine,
        session_store=dispatcher.session_store,
    )
    return orchestrator, loop, workspace


def root_path(root: Path | None, relative: str) -> Path:
    base = (root or Path.cwd()).resolve()
    return base / relative
