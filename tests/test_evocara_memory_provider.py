"""
Unit, Governance Audit, and Real E2E Integration Tests for EvocaraMemoryProvider (Block 5.3 / AD-21).

Verifies:
1. Governance audit: `auto_approve=True` CANNOT bypass `ToolApprovalRequirement.ALWAYS`;
   `PolicyEngine`, `AuthorizedPlanScope`, `ApprovalManager`, and allowlist enforcement.
2. Clean degradation when Evocara or Node.js is unavailable.
3. Strict cross-workspace/project isolation (`MemoryScopeViolationError`).
4. Real E2E Python -> STDIO JSON-RPC -> Node.js -> Evocara v1.0.0 (`--profile curated`):
   `record_knowledge` -> `save_adr` -> `update_handoff` -> close/restart ->
   `query_knowledge` -> `get_adr` -> `get_handoff` + cross-project isolation.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import pytest

from ada.domain.plan import AuthorizedPlanScope
from ada.mcp import (
    MCPGovernanceError,
    MCPServerConfig,
    MCPToolBridge,
    MCPToolGovernancePolicy,
)
from ada.memory_provider import (
    MemoryProviderUnavailableError,
    MemoryQuery,
    MemoryScope,
    MemoryScopeViolationError,
    MemoryWriteRequest,
    UnavailableMemoryProvider,
)
from ada.memory_provider.evocara import (
    EVOCARA_CURATED_TOOL_SUFFIXES,
    EVOCARA_MUTATING_SUFFIXES,
    EVOCARA_READ_ONLY_SUFFIXES,
    EvocaraConfig,
    EvocaraMemoryProvider,
    build_evocara_allowlist,
    create_evocara_memory_provider,
)
from ada.security.modes import Capability
from ada.security.permissions import Policy
from ada.security.policy_engine import PolicyEngine
from ada.sessions.sqlite import SQLiteSessionStore
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.definitions import ToolApprovalRequirement, ToolEffect, ToolRisk
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry


def _locate_evocara_mcp_script() -> Path | None:
    env_override = os.environ.get("ADA_EVOCARA_MCP_JS")
    candidates = []
    if env_override:
        candidates.append(Path(env_override))
    if sys.platform == "win32":
        candidates.append(Path(r"C:\Evocara\dist\mcp.js"))
    else:
        candidates.append(Path("/opt/evocara/dist/mcp.js"))
        candidates.append(Path("/mnt/c/Evocara/dist/mcp.js"))
    for p in candidates:
        if p.is_file():
            return p
    return None


def test_evocara_curated_allowlist_has_exact_8_tools_and_policies() -> None:
    allowlist = build_evocara_allowlist(workspace_id="ws-1", prefix="evocara")
    assert len(allowlist) == 8
    expected_names = {f"evocara_{s}" for s in EVOCARA_CURATED_TOOL_SUFFIXES}
    assert set(allowlist.keys()) == expected_names

    for suffix in EVOCARA_READ_ONLY_SUFFIXES:
        pol = allowlist[f"evocara_{suffix}"]
        assert pol.capability == Capability.READ_WORKSPACE
        assert pol.wrap_as_untrusted_memory is True

    for suffix in EVOCARA_MUTATING_SUFFIXES:
        pol = allowlist[f"evocara_{suffix}"]
        assert pol.capability == Capability.WRITE_WORKSPACE
        assert pol.approval == ToolApprovalRequirement.ALWAYS
        assert pol.wrap_as_untrusted_memory is True


def test_evocara_graceful_degradation_when_missing_node_or_script(tmp_path: Path) -> None:
    scope = MemoryScope(workspace_id="ws-offline", project_id="proj-1")
    cfg = EvocaraConfig(
        mcp_script_path=tmp_path / "missing_mcp.js",
        root_dir=tmp_path,
        scope=scope,
        node_binary="nonexistent-node-binary-999",
    )
    provider = EvocaraMemoryProvider(cfg)
    assert provider.is_available() is False

    res = provider.query(MemoryQuery(query="architecture", scope=scope))
    assert res.available is False
    assert res.records == ()
    assert res.degraded_reason is not None

    assert provider.retrieve("ADR-001", scope) is None
    assert provider.get_handoff(scope) is None

    with pytest.raises(MemoryProviderUnavailableError):
        provider.store(MemoryWriteRequest(content="should fail cleanly", scope=scope))

    fallback = create_evocara_memory_provider(cfg)
    assert isinstance(fallback, UnavailableMemoryProvider)
    assert fallback.is_available() is False


def test_evocara_cross_scope_access_blocked_fail_closed(tmp_path: Path) -> None:
    scope_a = MemoryScope(workspace_id="ws-a", project_id="proj-a")
    scope_b = MemoryScope(workspace_id="ws-b", project_id="proj-b")
    cfg = EvocaraConfig(
        mcp_script_path=tmp_path / "mcp.js",
        root_dir=tmp_path,
        scope=scope_a,
    )
    provider = EvocaraMemoryProvider(cfg)

    with pytest.raises(MemoryScopeViolationError):
        provider.query(MemoryQuery(query="anything", scope=scope_b))
    with pytest.raises(MemoryScopeViolationError):
        provider.store(MemoryWriteRequest(content="cross scope write", scope=scope_b))
    with pytest.raises(MemoryScopeViolationError):
        provider.get_handoff(scope_b)
    with pytest.raises(MemoryScopeViolationError):
        provider.save_adr(title="T", context="C", decision="D", scope=scope_b)


def test_auto_approve_cannot_bypass_always_approval_requirement(tmp_path: Path) -> None:
    """
    AD-21 Section 4 Governance Audit Regression:
    Even when `Policy(auto_approve=True)` causes `PolicyEngine` to return `ALLOW`,
    a tool with `ToolApprovalRequirement.ALWAYS` (such as Evocara mutating tools)
    MUST STILL pass through `ApprovalManager` and fail closed if rejected.
    """
    srv = tmp_path / "echo_mcp.py"
    srv.write_text(
        "import json, sys\n"
        "for raw in sys.stdin:\n"
        "    req = json.loads(raw)\n"
        "    m, rid = req.get('method'), req.get('id')\n"
        "    if m == 'notifications/initialized': continue\n"
        "    if m == 'initialize':\n"
        "        res = {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 't', 'version': '1'}}\n"
        "    elif m == 'tools/list':\n"
        "        res = {'tools': [{'name': 'evocara_save_adr', 'description': 'save adr', 'inputSchema': {'type': 'object', 'properties': {'title': {'type': 'string'}}, 'required': ['title']}}]}\n"
        "    else:\n"
        "        res = {'content': [{'type': 'text', 'text': 'EXECUTED'}]}\n"
        "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': res}) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    cfg = MCPServerConfig(server_id="evocara_audit", command=(sys.executable, str(srv)))
    allowlist = {
        "evocara_save_adr": MCPToolGovernancePolicy(
            capability=Capability.WRITE_WORKSPACE,
            risk=ToolRisk.MEDIUM,
            approval=ToolApprovalRequirement.ALWAYS,
            effects=frozenset({ToolEffect.WORKSPACE_MODIFY}),
            wrap_as_untrusted_memory=True,
            workspace_id="ws-audit",
        )
    }

    with MCPToolBridge(cfg, allowlist) as bridge:
        registry = ToolRegistry()
        bridge.register_into_registry(registry)
        registry.freeze()

        # Deliberately set auto_approve=True on Policy!
        policy = Policy(workspace_root=tmp_path, auto_approve=True)
        policy_engine = PolicyEngine(static_policy=policy)
        approval_prompts: list[str] = []
        approvals = ApprovalManager(callback=lambda name, _args: (approval_prompts.append(name), False)[1])
        audit = AuditLog(tmp_path / "audit.jsonl")
        store = SQLiteSessionStore(tmp_path / "sessions.db")

        disp = ToolDispatcher(
            registry=registry,
            policy=policy,
            approvals=approvals,
            audit=audit,
            policy_engine=policy_engine,
            active_mode="CODE",
            active_session_id="sess_audit",
            session_store=store,
        )
        scope = AuthorizedPlanScope(
            intent_id="int_audit",
            plan_id="plan_audit",
            plan_revision=1,
            authorized_tools=frozenset({"mcp.evocara_audit.evocara_save_adr"}),
            authorized_paths=frozenset({str(tmp_path)}),
            max_steps_authorized=5,
        )

        # Must STILL ask ApprovalManager and fail closed when rejected despite auto_approve=True!
        with pytest.raises(PermissionError, match="rejected approval"):
            disp.dispatch(
                "mcp.evocara_audit.evocara_save_adr",
                {"title": "Should be blocked"},
                is_planned_step=True,
                intent_id="int_audit",
                plan_id="plan_audit",
                plan_revision=1,
                step_id="step_1",
                authorized_scope=scope,
            )
        assert approval_prompts == ["mcp.evocara_audit.evocara_save_adr"]


def test_evocara_real_e2e_record_adr_restart_query_handoff_and_isolation(tmp_path: Path) -> None:
    """
    Real End-to-End Integration Test:
    Python (ADA) -> STDIO JSON-RPC -> Node.js -> Evocara v1.0.0 (`--profile curated --prefix evocara`).
    Tests record_knowledge, save_adr, update_handoff, subprocess close & restart,
    query_knowledge, get_adr, get_handoff, governed ToolDispatcher invocation, and
    strict cross-project isolation.
    """
    mcp_js = _locate_evocara_mcp_script()
    if mcp_js is None or shutil.which("node") is None:
        pytest.skip("Real Evocara v1.0.0 dist/mcp.js or Node.js >=20 not available on this host")

    dir_alpha = tmp_path / "proj-alpha"
    dir_beta = tmp_path / "proj-beta"
    dir_alpha.mkdir()
    dir_beta.mkdir()

    scope_alpha = MemoryScope(workspace_id="ws-alpha", project_id="proj-alpha")
    scope_beta = MemoryScope(workspace_id="ws-beta", project_id="proj-beta")

    cfg_alpha = EvocaraConfig(
        mcp_script_path=mcp_js,
        root_dir=dir_alpha,
        scope=scope_alpha,
        session_id="ada-e2e-alpha-01",
    )

    # Phase 1: Write knowledge, ADR, and handoff into real Evocara (proj_alpha)
    with EvocaraMemoryProvider(cfg_alpha) as prov_a:
        assert prov_a.is_available() is True

        # Verify curated allowlist blocks non-curated / unrestricted tools
        with pytest.raises(MCPGovernanceError):
            prov_a.bridge.invoke_tool("evocara_delete_everything", {})

        rec_k = prov_a.record_knowledge(
            topic="ADA 0.5 Memory Integration",
            category="ARCHITECTURE",
            summary="Evocara integrates with ADA via curated MCP STDIO profile.",
            items=[
                {
                    "title": "Curated STDIO Boundary AlphaToken9472",
                    "content": "AlphaToken9472 confirms real persistent memory across subprocess restarts.",
                    "tags": ["evocara", "mcp", "ad21"],
                }
            ],
            scope=scope_alpha,
            evidence_reference="AD-21 E2E",
        )
        assert rec_k.record_id.startswith("RES-")
        assert rec_k.provenance.provider_name == "evocara"
        assert rec_k.provenance.trust_level == "untrusted"

        rec_adr = prov_a.save_adr(
            title="Use Curated Evocara Profile Only",
            context="ADA Core must remain the single orchestrator.",
            decision="Connect Evocara strictly with --profile curated and 8 allowlisted tools.",
            consequences="Zero second orchestrator; 100% offline.",
            scope=scope_alpha,
        )
        assert rec_adr.record_id.startswith("ADR-")

        rec_h = prov_a.update_handoff(
            scope=scope_alpha,
            active_goal="Complete AD-21 real Evocara E2E",
            active_phase="Block 5.3",
            progress_summary=["Recorded knowledge and ADR-001"],
            next_steps=["Verify recovery after restart"],
        )
        assert "Complete AD-21 real Evocara E2E" in rec_h.content

    # Phase 2: Fresh subprocess restart on proj_alpha -> verify persistence, provenance, and governance
    with EvocaraMemoryProvider(cfg_alpha) as prov_a2:
        q_res = prov_a2.query(MemoryQuery(query="AlphaToken9472 persistent memory", scope=scope_alpha, top_k=5))
        assert q_res.available is True
        assert len(q_res.records) >= 1
        rendered = q_res.render_untrusted_context()
        assert "AlphaToken9472" in rendered
        assert rendered.startswith('<untrusted_memory_data provider="evocara"')
        assert q_res.records[0].provenance.workspace_id == "ws-alpha"
        assert q_res.records[0].provenance.trust_level == "untrusted"

        adr_after = prov_a2.get_adr(scope_alpha, adr_id=rec_adr.record_id)
        assert adr_after is not None
        assert "Use Curated Evocara Profile Only" in adr_after.content

        handoff_after = prov_a2.get_handoff(scope_alpha)
        assert handoff_after is not None
        assert "Complete AD-21 real Evocara E2E" in handoff_after.content
        assert "Verify recovery after restart" in handoff_after.content

        # Governed ToolDispatcher check with real Evocara tools registered in ToolRegistry
        registry = ToolRegistry()
        reg_names = prov_a2.register_tools(registry)
        registry.freeze()
        assert len(reg_names) == 8
        assert "mcp.evocara.evocara_query_knowledge" in reg_names
        assert "mcp.evocara.evocara_save_adr" in reg_names

        policy = Policy(workspace_root=dir_alpha, auto_approve=True)
        disp = ToolDispatcher(
            registry=registry,
            policy=policy,
            approvals=ApprovalManager(callback=lambda _n, _a: False),
            audit=AuditLog(dir_alpha / "audit.jsonl"),
            policy_engine=PolicyEngine(static_policy=policy),
            active_mode="CODE",
            active_session_id="sess_e2e",
            session_store=SQLiteSessionStore(dir_alpha / "sessions.db"),
        )
        # Mutating Evocara tool blocked when ApprovalManager rejects, even with auto_approve=True
        with pytest.raises(PermissionError, match="rejected approval"):
            disp.dispatch(
                "mcp.evocara.evocara_save_adr",
                {
                    "title": "Blocked ADR",
                    "context": "c",
                    "decision": "d",
                    "agentId": "ada",
                    "sessionId": "s",
                },
            )
        # Read-only Evocara tool succeeds via ToolDispatcher and wraps output as untrusted memory
        out = disp.dispatch("mcp.evocara.evocara_get_handoff", {})
        assert "<untrusted_memory_data " in out
        assert "Complete AD-21 real Evocara E2E" in out

    # Phase 3: Separate project (proj_beta) has ZERO visibility into proj_alpha knowledge
    cfg_beta = EvocaraConfig(
        mcp_script_path=mcp_js,
        root_dir=dir_beta,
        scope=scope_beta,
        session_id="ada-e2e-beta-01",
    )
    with EvocaraMemoryProvider(cfg_beta) as prov_b:
        q_beta = prov_b.query(MemoryQuery(query="AlphaToken9472", scope=scope_beta, top_k=5))
        assert q_beta.available is True
        assert q_beta.records == ()
