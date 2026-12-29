"""
Controlled Evocara v1.0.0 MemoryProvider Adapter (Block 5.3 / AD-21).

Connects ADA Core to an independent local Evocara v1.0.0 repository exclusively
through `StdioJSONRPCTransport` and `MCPToolBridge` using `--profile curated --prefix evocara`
(8 curated tools).

Guarantees:
- 100% local, offline, optional (clean degradation when Evocara or Node.js is absent).
- Strict workspace/project isolation (`MemoryScope` bound to `root_dir` and `project_id`).
- Explicit curated allowlist (never exposes `--profile full` or non-allowlisted tools).
- All retrieved content is strictly marked `trust_level="untrusted"` and rendered in
  `<untrusted_memory_data>...</untrusted_memory_data>`.
- Zero new Python dependencies (100% stdlib).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import shutil
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import uuid

from ada.mcp.bridge import MCPToolBridge, MCPToolGovernancePolicy
from ada.mcp.errors import MCPError, MCPServerUnavailableError
from ada.mcp.transport import DEFAULT_MAX_MESSAGE_BYTES, MCPServerConfig
from ada.memory_provider.contracts import (
    MemoryProvenance,
    MemoryProvider,
    MemoryProviderUnavailableError,
    MemoryQuery,
    MemoryQueryResult,
    MemoryRecord,
    MemoryScope,
    MemoryScopeViolationError,
    MemoryWriteRequest,
    UnavailableMemoryProvider,
    verify_record_scope,
)
from ada.security.modes import Capability
from ada.tools.definitions import ToolApprovalRequirement, ToolEffect, ToolRisk
from ada.tools.registry import ToolRegistry


EVOCARA_CURATED_TOOL_SUFFIXES: Tuple[str, ...] = (
    "status",
    "query_knowledge",
    "record_knowledge",
    "get_adr",
    "save_adr",
    "get_handoff",
    "update_handoff",
    "analyze_knowledge_tms",
)

EVOCARA_READ_ONLY_SUFFIXES: frozenset[str] = frozenset({
    "status",
    "query_knowledge",
    "get_adr",
    "get_handoff",
    "analyze_knowledge_tms",
})

EVOCARA_MUTATING_SUFFIXES: frozenset[str] = frozenset({
    "record_knowledge",
    "save_adr",
    "update_handoff",
})


def build_evocara_allowlist(
    *,
    workspace_id: str,
    prefix: str = "evocara",
    timeout_seconds: float = 15.0,
) -> Dict[str, MCPToolGovernancePolicy]:
    """
    Builds the explicit 8-tool governance allowlist for Evocara `--profile curated`.
    Mutating memory tools (`record_knowledge`, `save_adr`, `update_handoff`) require
    `Capability.WRITE_WORKSPACE` and `ToolApprovalRequirement.ALWAYS`.
    """
    if prefix not in {"evocara", "openmemory"}:
        raise ValueError(f"Unsupported Evocara MCP prefix '{prefix}'. Use 'evocara' or 'openmemory'.")

    allowlist: Dict[str, MCPToolGovernancePolicy] = {}
    for suffix in EVOCARA_CURATED_TOOL_SUFFIXES:
        tool_name = f"{prefix}_{suffix}"
        if suffix in EVOCARA_READ_ONLY_SUFFIXES:
            allowlist[tool_name] = MCPToolGovernancePolicy(
                capability=Capability.READ_WORKSPACE,
                risk=ToolRisk.LOW,
                approval=ToolApprovalRequirement.NEVER,
                effects=frozenset(),
                timeout_seconds=timeout_seconds,
                wrap_as_untrusted_memory=True,
                workspace_id=workspace_id,
            )
        else:
            allowlist[tool_name] = MCPToolGovernancePolicy(
                capability=Capability.WRITE_WORKSPACE,
                risk=ToolRisk.MEDIUM,
                approval=ToolApprovalRequirement.ALWAYS,
                effects=frozenset({ToolEffect.WORKSPACE_MODIFY}),
                timeout_seconds=timeout_seconds,
                wrap_as_untrusted_memory=True,
                workspace_id=workspace_id,
            )
    return allowlist


@dataclass(frozen=True)
class EvocaraConfig:
    """Validated configuration for connecting ADA Core to a local Evocara v1.0.0 checkout."""
    mcp_script_path: Path
    root_dir: Path
    scope: MemoryScope
    node_binary: str = "node"
    prefix: str = "evocara"
    agent_id: str = "ada-core"
    session_id: str = ""
    timeout_seconds: float = 15.0
    max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES
    server_id: str = "evocara"

    def __post_init__(self) -> None:
        if self.prefix not in {"evocara", "openmemory"}:
            raise ValueError(f"Invalid Evocara prefix '{self.prefix}'.")
        if not self.agent_id or not isinstance(self.agent_id, str):
            raise ValueError("agent_id must be a non-empty string.")
        if not self.session_id:
            object.__setattr__(self, "session_id", f"ada-{uuid.uuid4().hex[:12]}")


def _strip_outer_untrusted_envelope(text: str) -> str:
    """
    Removes the outer `<untrusted_memory_data ...>...</untrusted_memory_data>` wrapper
    produced by `MCPToolBridge` so `MemoryRecord.content` stores the raw payload cleanly
    (which will be re-wrapped with exact record provenance on `to_untrusted_prompt_block()`).
    """
    m = re.match(
        r"^\s*<untrusted_memory_data\b[^>]*>\r?\n([\s\S]*?)\r?\n</untrusted_memory_data>\s*$",
        text,
    )
    return m.group(1) if m else text


def _parse_query_items(
    raw_text: str,
    scope: MemoryScope,
    provider_name: str,
) -> Tuple[MemoryRecord, ...]:
    """
    Parses Evocara's deterministic markdown output from `query_knowledge` into
    structured `MemoryRecord` items with `trust_level="untrusted"`.
    """
    body = _strip_outer_untrusted_envelope(raw_text).strip()
    if (
        not body
        or "No knowledge items matched" in body
        or "No matching research knowledge records found" in body
        or "(0 items)" in body
    ):
        return ()

    # Split on level-3 markdown item headings: "### <Title> ..."
    sections = re.split(r"(?m)^###\s+", body)
    records: List[MemoryRecord] = []
    for idx, sec in enumerate(sections[1:], start=1):
        sec_text = sec.strip()
        if not sec_text:
            continue
        id_match = re.search(r"\*\*ID:\*\*\s*([^\s|]+)", sec_text)
        score_match = re.search(r"\(Score:\s*([0-9]+(?:\.[0-9]+)?)\)", sec_text.splitlines()[0])
        tags_match = re.search(r"\[Tags:\s*([^\]]+)\]", sec_text.splitlines()[0])

        rec_id = id_match.group(1).strip() if id_match else f"evocara_hit_{idx}"
        score = float(score_match.group(1)) if score_match else None
        tags: Tuple[str, ...] = ()
        if tags_match:
            tags = tuple(t.strip() for t in tags_match.group(1).split(",") if t.strip())

        prov = MemoryProvenance(
            provider_name=provider_name,
            source_id=rec_id,
            workspace_id=scope.workspace_id,
            project_id=scope.project_id,
            trust_level="untrusted",
        )
        records.append(
            MemoryRecord(
                record_id=rec_id,
                content=f"### {sec_text}",
                scope=scope,
                provenance=prov,
                tags=tags,
                metadata={"source": "evocara_query_knowledge"},
                score=score,
            )
        )

    if not records and body:
        rec_id = f"evocara_raw_{uuid.uuid4().hex[:8]}"
        prov = MemoryProvenance(
            provider_name=provider_name,
            source_id=rec_id,
            workspace_id=scope.workspace_id,
            project_id=scope.project_id,
            trust_level="untrusted",
        )
        records.append(
            MemoryRecord(
                record_id=rec_id,
                content=body,
                scope=scope,
                provenance=prov,
                metadata={"source": "evocara_query_knowledge"},
            )
        )
    return tuple(records)


class EvocaraMemoryProvider(MemoryProvider):
    """
    Governed `MemoryProvider` implementation backed by a local Evocara v1.0.0 MCP server
    running strictly with `--profile curated --prefix evocara`.
    """

    def __init__(self, config: EvocaraConfig) -> None:
        self.config = config
        self._closed = False
        self._allowlist = build_evocara_allowlist(
            workspace_id=config.scope.workspace_id,
            prefix=config.prefix,
            timeout_seconds=config.timeout_seconds,
        )
        self._server_config = MCPServerConfig(
            server_id=config.server_id,
            command=(
                config.node_binary,
                str(config.mcp_script_path),
                "--profile",
                "curated",
                "--prefix",
                config.prefix,
            ),
            cwd=config.root_dir,
            timeout_seconds=config.timeout_seconds,
            max_message_bytes=config.max_message_bytes,
        )
        self._bridge = MCPToolBridge(self._server_config, self._allowlist)

    @property
    def name(self) -> str:
        return "evocara"

    @property
    def bridge(self) -> MCPToolBridge:
        return self._bridge

    @property
    def scope(self) -> MemoryScope:
        return self.config.scope

    def _tool(self, suffix: str) -> str:
        return f"{self.config.prefix}_{suffix}"

    def _assert_scope(self, scope: MemoryScope) -> None:
        if not self.config.scope.matches(scope):
            raise MemoryScopeViolationError(
                f"EvocaraMemoryProvider bound to scope '{self.config.scope.canonical_key}' "
                f"refused cross-scope access for '{scope.canonical_key}'."
            )

    def _availability_reason(self) -> Optional[str]:
        if self._closed:
            return "EvocaraMemoryProvider is closed."
        if shutil.which(self.config.node_binary) is None:
            return f"Node.js binary '{self.config.node_binary}' not found in PATH."
        if not self.config.mcp_script_path.is_file():
            return f"Evocara MCP entrypoint not found: {self.config.mcp_script_path}"
        if not self.config.root_dir.is_dir():
            return f"Evocara workspace root_dir does not exist: {self.config.root_dir}"
        return None

    def is_available(self) -> bool:
        return self._availability_reason() is None

    def register_tools(self, registry: ToolRegistry) -> List[str]:
        """Registers the 8 allowlisted Evocara curated tools into ADA's canonical ToolRegistry."""
        reason = self._availability_reason()
        if reason is not None:
            raise MemoryProviderUnavailableError(f"Cannot register Evocara tools: {reason}")
        return self._bridge.register_into_registry(registry)

    def store(self, request: MemoryWriteRequest) -> MemoryRecord:
        self._assert_scope(request.scope)
        reason = self._availability_reason()
        if reason is not None:
            raise MemoryProviderUnavailableError(f"Evocara unavailable: {reason}")

        topic = str(request.metadata.get("topic") or "ADA Memory Entry")[:120]
        category = str(request.metadata.get("category") or "ARCHITECTURE")[:64]
        title = str(request.metadata.get("title") or topic)[:120]
        return self.record_knowledge(
            topic=topic,
            summary=request.content[:300],
            items=[{"title": title, "content": request.content, "tags": list(request.tags)}],
            scope=request.scope,
            category=category,
        )

    def record_knowledge(
        self,
        *,
        topic: str,
        summary: str,
        items: Sequence[Mapping[str, Any]],
        scope: MemoryScope,
        category: str = "ARCHITECTURE",
        evidence_reference: Optional[str] = None,
    ) -> MemoryRecord:
        self._assert_scope(scope)
        reason = self._availability_reason()
        if reason is not None:
            raise MemoryProviderUnavailableError(f"Evocara unavailable: {reason}")

        payload: Dict[str, Any] = {
            "topic": topic,
            "category": category,
            "summary": summary,
            "items": [dict(it) for it in items],
            "agentId": self.config.agent_id,
            "sessionId": self.config.session_id,
        }
        if evidence_reference:
            payload["evidenceReference"] = evidence_reference

        try:
            wrapped = self._bridge.invoke_tool(self._tool("record_knowledge"), payload)
        except MCPServerUnavailableError as exc:
            raise MemoryProviderUnavailableError(str(exc)) from exc

        raw = _strip_outer_untrusted_envelope(wrapped)
        res_match = re.search(r"Research ID:\s*([^\s\r\n]+)", raw)
        rec_id = res_match.group(1).strip() if res_match else f"evocara_res_{uuid.uuid4().hex[:8]}"
        prov = MemoryProvenance(
            provider_name=self.name,
            source_id=rec_id,
            workspace_id=scope.workspace_id,
            project_id=scope.project_id,
            trust_level="untrusted",
        )
        return MemoryRecord(
            record_id=rec_id,
            content=raw,
            scope=scope,
            provenance=prov,
            metadata={"tool": "record_knowledge", "topic": topic, "category": category},
        )

    def save_adr(
        self,
        *,
        title: str,
        context: str,
        decision: str,
        scope: MemoryScope,
        consequences: str = "",
        status: str = "PROPOSED",
    ) -> MemoryRecord:
        self._assert_scope(scope)
        reason = self._availability_reason()
        if reason is not None:
            raise MemoryProviderUnavailableError(f"Evocara unavailable: {reason}")

        payload: Dict[str, Any] = {
            "title": title,
            "context": context,
            "decision": decision,
            "status": status,
            "agentId": self.config.agent_id,
            "sessionId": self.config.session_id,
        }
        if consequences:
            payload["consequences"] = consequences

        try:
            wrapped = self._bridge.invoke_tool(self._tool("save_adr"), payload)
        except MCPServerUnavailableError as exc:
            raise MemoryProviderUnavailableError(str(exc)) from exc

        raw = _strip_outer_untrusted_envelope(wrapped)
        adr_match = re.search(r"\b(ADR-\d+)\b", raw)
        rec_id = adr_match.group(1) if adr_match else f"evocara_adr_{uuid.uuid4().hex[:8]}"
        prov = MemoryProvenance(
            provider_name=self.name,
            source_id=rec_id,
            workspace_id=scope.workspace_id,
            project_id=scope.project_id,
            trust_level="untrusted",
        )
        return MemoryRecord(
            record_id=rec_id,
            content=raw,
            scope=scope,
            provenance=prov,
            metadata={"tool": "save_adr", "title": title, "status": status},
        )

    def get_adr(self, scope: MemoryScope, adr_id: Optional[str] = None) -> Optional[MemoryRecord]:
        self._assert_scope(scope)
        if not self.is_available():
            return None
        args: Dict[str, Any] = {"adrId": adr_id} if adr_id else {}
        try:
            wrapped = self._bridge.invoke_tool(self._tool("get_adr"), args)
        except MCPError:
            return None
        raw = _strip_outer_untrusted_envelope(wrapped)
        rec_id = adr_id or "ADR-LIST"
        prov = MemoryProvenance(
            provider_name=self.name,
            source_id=rec_id,
            workspace_id=scope.workspace_id,
            project_id=scope.project_id,
            trust_level="untrusted",
        )
        return verify_record_scope(
            MemoryRecord(
                record_id=rec_id,
                content=raw,
                scope=scope,
                provenance=prov,
                metadata={"tool": "get_adr"},
            ),
            scope,
        )

    def update_handoff(
        self,
        *,
        scope: MemoryScope,
        active_goal: str,
        active_phase: str,
        progress_summary: Sequence[str] = (),
        next_steps: Sequence[str] = (),
    ) -> MemoryRecord:
        self._assert_scope(scope)
        reason = self._availability_reason()
        if reason is not None:
            raise MemoryProviderUnavailableError(f"Evocara unavailable: {reason}")

        payload: Dict[str, Any] = {
            "activeGoal": active_goal,
            "activePhase": active_phase,
            "progressSummary": list(progress_summary),
            "nextSteps": list(next_steps),
            "agentId": self.config.agent_id,
            "sessionId": self.config.session_id,
        }
        try:
            wrapped = self._bridge.invoke_tool(self._tool("update_handoff"), payload)
        except MCPServerUnavailableError as exc:
            raise MemoryProviderUnavailableError(str(exc)) from exc

        raw = _strip_outer_untrusted_envelope(wrapped)
        prov = MemoryProvenance(
            provider_name=self.name,
            source_id="handoff",
            workspace_id=scope.workspace_id,
            project_id=scope.project_id,
            trust_level="untrusted",
        )
        return MemoryRecord(
            record_id="handoff",
            content=raw,
            scope=scope,
            provenance=prov,
            metadata={"tool": "update_handoff", "active_phase": active_phase},
        )

    def get_handoff(self, scope: MemoryScope) -> Optional[MemoryRecord]:
        self._assert_scope(scope)
        if not self.is_available():
            return None
        try:
            wrapped = self._bridge.invoke_tool(self._tool("get_handoff"), {})
        except MCPError:
            return None
        raw = _strip_outer_untrusted_envelope(wrapped)
        prov = MemoryProvenance(
            provider_name=self.name,
            source_id="handoff",
            workspace_id=scope.workspace_id,
            project_id=scope.project_id,
            trust_level="untrusted",
        )
        return verify_record_scope(
            MemoryRecord(
                record_id="handoff",
                content=raw,
                scope=scope,
                provenance=prov,
                metadata={"tool": "get_handoff"},
            ),
            scope,
        )

    def retrieve(self, record_id: str, scope: MemoryScope) -> Optional[MemoryRecord]:
        self._assert_scope(scope)
        if not self.is_available() or not record_id:
            return None
        if record_id == "handoff":
            return self.get_handoff(scope)
        if record_id.upper().startswith("ADR-"):
            return self.get_adr(scope, adr_id=record_id)
        res = self.query(MemoryQuery(query=record_id, scope=scope, top_k=5))
        for rec in res.records:
            if rec.record_id == record_id or record_id in rec.content:
                return verify_record_scope(rec, scope)
        return None

    def query(self, query: MemoryQuery) -> MemoryQueryResult:
        self._assert_scope(query.scope)
        reason = self._availability_reason()
        if reason is not None:
            return MemoryQueryResult(
                records=(),
                provider_name=self.name,
                available=False,
                degraded_reason=reason,
            )

        args: Dict[str, Any] = {
            "query": query.query,
            "limit": query.top_k,
        }
        if query.scope.project_id:
            args["projectId"] = query.scope.project_id

        try:
            wrapped = self._bridge.invoke_tool(self._tool("query_knowledge"), args)
        except MCPError as exc:
            return MemoryQueryResult(
                records=(),
                provider_name=self.name,
                available=False,
                degraded_reason=str(exc),
            )

        records = _parse_query_items(wrapped, query.scope, self.name)
        verified = tuple(verify_record_scope(r, query.scope) for r in records)
        return MemoryQueryResult(
            records=verified,
            provider_name=self.name,
            available=True,
        )

    def close(self) -> None:
        self._closed = True
        self._bridge.close()

    def __enter__(self) -> "EvocaraMemoryProvider":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def create_evocara_memory_provider(config: EvocaraConfig) -> MemoryProvider:
    """
    Factory that returns an operational `EvocaraMemoryProvider` if Node.js and Evocara
    are available locally, or degrades cleanly to `UnavailableMemoryProvider`.
    """
    provider = EvocaraMemoryProvider(config)
    reason = provider._availability_reason()
    if reason is not None:
        return UnavailableMemoryProvider(reason=reason, provider_name="evocara")
    return provider
