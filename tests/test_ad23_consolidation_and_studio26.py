"""
AD-23 Consolidation & Developer Studio 2.6 Contract Tests (Block 5.5).

Verifies:
1. Public imports & backward compatibility of `ada.orchestrator` and `ada.orchestrator_models`.
2. Deterministic `Capability` bridge (`ada.security.capabilities` <-> `ada.security.modes`).
3. Single-orchestrator invariant (`HostController` uses `PlanDrivenOrchestrator`).
4. VS Code Studio 2.6 client (`vscode-extension/src/studioApiClient.ts` & `package.json`)
   contract alignment with ADA Core HTTP/SSE API (no parallel backend, loopback-only, Bearer auth).
"""

from __future__ import annotations

import json
from pathlib import Path

from ada.core.controller import HostController
from ada.orchestrator import (
    OrchestratorResult,
    PlanDrivenOrchestrator,
    RecoveryDispatchResult,
    StepExecutionResult,
    format_orchestrator_result,
)
from ada.orchestrator_models import (
    OrchestratorResult as ModelOrchestratorResult,
    RecoveryDispatchResult as ModelRecoveryDispatchResult,
    StepExecutionResult as ModelStepExecutionResult,
    format_orchestrator_result as model_format_orchestrator_result,
)
from ada.security.capabilities import (
    Capability as LegacyCapability,
    from_canonical_capability,
    to_canonical_capability,
)
from ada.security.modes import Capability as CanonicalCapability


def test_orchestrator_models_reexport_preserves_identity() -> None:
    assert StepExecutionResult is ModelStepExecutionResult
    assert OrchestratorResult is ModelOrchestratorResult
    assert RecoveryDispatchResult is ModelRecoveryDispatchResult
    assert format_orchestrator_result is model_format_orchestrator_result


def test_capability_bidirectional_bridge_is_deterministic_and_fail_closed() -> None:
    assert to_canonical_capability(LegacyCapability.READ_FILES) == CanonicalCapability.READ_WORKSPACE
    assert to_canonical_capability(LegacyCapability.WRITE_FILES) == CanonicalCapability.WRITE_WORKSPACE
    assert to_canonical_capability(LegacyCapability.EXECUTE_COMMANDS) == CanonicalCapability.EXECUTE_COMMAND
    assert to_canonical_capability(LegacyCapability.USE_GIT) == CanonicalCapability.GIT_READ
    assert to_canonical_capability(LegacyCapability.ACCESS_NETWORK) == CanonicalCapability.NETWORK_ACCESS
    # QUERY_MODELS has no workspace mutation capability -> fail-closed None
    assert to_canonical_capability(LegacyCapability.QUERY_MODELS) is None
    # Identity pass-through for canonical enum
    assert to_canonical_capability(CanonicalCapability.GIT_MUTATE) == CanonicalCapability.GIT_MUTATE

    assert from_canonical_capability(CanonicalCapability.READ_WORKSPACE) == LegacyCapability.READ_FILES
    assert from_canonical_capability(CanonicalCapability.WRITE_WORKSPACE) == LegacyCapability.WRITE_FILES
    assert from_canonical_capability(CanonicalCapability.DELETE_WORKSPACE) == LegacyCapability.WRITE_FILES
    assert from_canonical_capability(CanonicalCapability.EXECUTE_COMMAND) == LegacyCapability.EXECUTE_COMMANDS
    assert from_canonical_capability(CanonicalCapability.GIT_MUTATE) == LegacyCapability.USE_GIT


def test_single_orchestrator_invariant_in_host_controller(tmp_path: Path) -> None:
    controller = HostController(workspace_path=tmp_path)
    assert isinstance(controller.orchestrator, PlanDrivenOrchestrator)
    # Must NOT instantiate legacy ProjectOrchestrator
    assert type(controller.orchestrator).__name__ == "PlanDrivenOrchestrator"


def test_vscode_extension_studio26_manifest_and_client_contracts() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    vsc_pkg = repo_root / "vscode-extension" / "package.json"
    vsc_client = repo_root / "vscode-extension" / "src" / "studioApiClient.ts"
    assert vsc_pkg.is_file()
    assert vsc_client.is_file()

    pkg = json.loads(vsc_pkg.read_text(encoding="utf-8"))
    assert pkg["version"] == "0.5.0-dev"
    props = pkg["contributes"]["configuration"]["properties"]
    assert props["ada.studioUrl"]["default"] == "http://127.0.0.1:8765"
    assert "studio-http" in props["ada.transportMode"]["enum"]
    assert "ada.studioToken" in props

    src = vsc_client.read_text(encoding="utf-8")
    assert "Authorization: `Bearer ${this.token}`" in src
    assert "after_seq=" in src
    assert "/api/v1/sessions" in src
    assert "/api/v1/jobs/" in src
    assert "/cancel" in src
    assert "/api/v1/approvals/" in src
    # No direct shell / child_process execution in Studio 2.6 HTTP/SSE client
    assert "child_process" not in src
