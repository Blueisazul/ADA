"""
Governed ADA Core Tools for Data & Knowledge AI (Phase 4.3).
Registers `knowledge_search`, `knowledge_ingest`, `dataset_profile`, and `dataset_query`
into a ToolRegistry so ADA Core's AgentLoop / ToolDispatcher / PolicyEngine govern
all document and analytics access without creating a second orchestrator.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from ada.agent.context import mark_untrusted_result
from ada.knowledge.analytics import AnalyticsEngine
from ada.knowledge.service import KnowledgeService
from ada.security.capabilities import Capability as LegacyCapability
from ada.tools.base import Tool
from ada.tools.definitions import (
    RuntimeRequirements,
    ToolApprovalRequirement,
    ToolCapability,
    ToolDefinition,
    ToolEffect,
    ToolRisk,
)
from ada.tools.registry import ToolRegistry

KNOWLEDGE_SEARCH_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "top_k": {"type": "integer"},
        "doc_id": {"type": "string"},
    },
    "required": ["query"],
    "additionalProperties": False,
}

KNOWLEDGE_INGEST_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["path"],
    "additionalProperties": False,
}

DATASET_PROFILE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
    },
    "required": [],
    "additionalProperties": False,
}

DATASET_QUERY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "sql": {"type": "string"},
        "max_rows": {"type": "integer"},
    },
    "required": ["sql"],
    "additionalProperties": False,
}


def register_knowledge_tools(
    registry: ToolRegistry,
    workspace: Path,
    *,
    knowledge_service: Optional[KnowledgeService] = None,
    analytics_engine: Optional[AnalyticsEngine] = None,
) -> tuple[KnowledgeService, AnalyticsEngine]:
    """
    Registers the 4 governed Data & Knowledge tools into `registry`.
    Read-only tools (`knowledge_search`, `dataset_profile`, `dataset_query`) require no approval;
    `knowledge_ingest` is classified as FS_WRITE / WRITE_WORKSPACE and requires approval in CODE
    and is denied in ASK/ARCHITECT via PolicyEngine.
    """
    svc = knowledge_service or KnowledgeService(workspace)
    ana = analytics_engine or AnalyticsEngine(workspace, svc.store)

    def _search_handler(query: str, top_k: int = 5, doc_id: Optional[str] = None) -> str:
        res = svc.build_cited_response(query, top_k=top_k, doc_id=doc_id)
        return json.dumps(
            {
                "mode": res["mode"],
                "answer": res["answer"],
                "citations": res["citations"],
                "citations_verified": res["citations_verified"],
            },
            ensure_ascii=False,
        )

    def _ingest_handler(path: str, tags: Optional[list[str]] = None) -> str:
        rec, skipped = svc.ingest_file(path, tags=tags)
        return json.dumps({"document": rec.to_dict(), "skipped_unchanged": skipped}, ensure_ascii=False)

    def _profile_handler(name: Optional[str] = None) -> str:
        if name:
            ds = svc.store.get_dataset(name)
            if ds is None:
                raise ValueError(f"Dataset not found: {name}")
            return mark_untrusted_result(f"DATASET PROFILE {ds.name}", json.dumps(ds.to_dict(), ensure_ascii=False))
        all_ds = [d.to_dict() for d in svc.store.list_datasets()]
        return mark_untrusted_result("DATASET CATALOG", json.dumps({"datasets": all_ds}, ensure_ascii=False))

    def _query_handler(sql: str, max_rows: int = 200) -> str:
        res = ana.query(sql, max_rows=max_rows)
        return mark_untrusted_result("DATASET QUERY RESULT", json.dumps(res.to_dict(), ensure_ascii=False))

    defs_and_handlers = [
        (
            ToolDefinition(
                name="knowledge_search",
                description="Search ingested workspace documents and return verifiable citations.",
                input_schema=KNOWLEDGE_SEARCH_SCHEMA,
                capabilities=frozenset({ToolCapability.FS_READ}),
                effects=frozenset({ToolEffect.NONE}),
                risk=ToolRisk.LOW,
                approval=ToolApprovalRequirement.NEVER,
                runtime_requirements=RuntimeRequirements(execution_type="in_process"),
                tags=frozenset({"knowledge", "rag", "search"}),
            ),
            _search_handler,
            LegacyCapability.READ_FILES,
            lambda _args: False,
        ),
        (
            ToolDefinition(
                name="knowledge_ingest",
                description="Ingest and index one authorized workspace document into the local knowledge store.",
                input_schema=KNOWLEDGE_INGEST_SCHEMA,
                capabilities=frozenset({ToolCapability.FS_WRITE}),
                effects=frozenset({ToolEffect.WORKSPACE_MODIFY}),
                risk=ToolRisk.MEDIUM,
                approval=ToolApprovalRequirement.CONTEXTUAL,
                runtime_requirements=RuntimeRequirements(execution_type="in_process", requires_workspace_write=True),
                tags=frozenset({"knowledge", "ingest"}),
            ),
            _ingest_handler,
            LegacyCapability.WRITE_FILES,
            lambda _args: True,
        ),
        (
            ToolDefinition(
                name="dataset_profile",
                description="Inspect schemas and column profiles of cataloged tabular datasets.",
                input_schema=DATASET_PROFILE_SCHEMA,
                capabilities=frozenset({ToolCapability.FS_READ}),
                effects=frozenset({ToolEffect.NONE}),
                risk=ToolRisk.LOW,
                approval=ToolApprovalRequirement.NEVER,
                runtime_requirements=RuntimeRequirements(execution_type="in_process"),
                tags=frozenset({"analytics", "dataset"}),
            ),
            _profile_handler,
            LegacyCapability.READ_FILES,
            lambda _args: False,
        ),
        (
            ToolDefinition(
                name="dataset_query",
                description="Run a read-only SELECT SQL query in DuckDB over cataloged datasets.",
                input_schema=DATASET_QUERY_SCHEMA,
                capabilities=frozenset({ToolCapability.FS_READ}),
                effects=frozenset({ToolEffect.NONE}),
                risk=ToolRisk.LOW,
                approval=ToolApprovalRequirement.NEVER,
                runtime_requirements=RuntimeRequirements(execution_type="in_process"),
                tags=frozenset({"analytics", "sql", "duckdb"}),
            ),
            _query_handler,
            LegacyCapability.READ_FILES,
            lambda _args: False,
        ),
    ]

    for tdef, handler, legacy_cap, appr_fn in defs_and_handlers:
        adapter = Tool(
            name_or_def=tdef,
            executor=handler,
            capability=legacy_cap,
            requires_approval=appr_fn,
        )
        adapter._custom_executor = handler
        registry.register(adapter)

    return svc, ana
