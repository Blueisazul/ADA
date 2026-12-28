"""
Tests for Phase 4.3 Core Integration (ToolRegistry + PolicyEngine + FastAPI API):
- PolicyEngine governance of knowledge tools (`ASK` allows read-only search/query, denies ingest; `CODE` requires approval for ingest)
- E2E Flow 1 over HTTP: Document -> Ingest -> Index -> Cited Search -> Verified Citations
- E2E Flow 2 over HTTP: CSV/XLSX -> Catalog -> Governed SQL Query -> Result -> SVG Chart
- Security: 401 unauthenticated, 403 path traversal, 403 secret file, 403 SQL injection
"""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from ada.security.permissions import Capability as LegacyCapability, Policy
from ada.security.policy_engine import PolicyEngine
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.knowledge import register_knowledge_tools
from ada.tools.registry import ToolRegistry
from tests.test_api_http_sse import _LiveStudioServer, _ScriptedStudioModel


def test_knowledge_tools_governed_by_policy_engine(tmp_path: Path):
    (tmp_path / "doc.md").write_text("# Policy\nADA enforces fail-closed security.\n", encoding="utf-8")
    (tmp_path / "data.csv").write_text("k,v\nalpha,10\nbeta,20\n", encoding="utf-8")

    policy = Policy(
        workspace_root=tmp_path,
        capabilities=frozenset({LegacyCapability.READ_FILES, LegacyCapability.WRITE_FILES}),
    )
    registry = ToolRegistry()
    svc, ana = register_knowledge_tools(registry, tmp_path)
    registry.freeze()

    approvals_seen: list[str] = []
    dispatcher_ask = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=ApprovalManager(callback=lambda p: (approvals_seen.append(p) or True)),
        audit=AuditLog(tmp_path / ".ada" / "audit.jsonl"),
        policy_engine=PolicyEngine(policy),
        active_mode="ASK",
    )
    # ASK mode MUST deny mutating knowledge_ingest
    obs_deny = dispatcher_ask.dispatch("knowledge_ingest", {"path": "doc.md"}, return_observation=True)
    assert obs_deny.success is False

    # CODE mode MUST require approval for knowledge_ingest
    dispatcher_code = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=ApprovalManager(callback=lambda p: (approvals_seen.append(p) or True)),
        audit=AuditLog(tmp_path / ".ada" / "audit.jsonl"),
        policy_engine=PolicyEngine(policy),
        active_mode="CODE",
    )
    obs_ing = dispatcher_code.dispatch("knowledge_ingest", {"path": "doc.md"}, return_observation=True)
    assert obs_ing.success is True
    assert len(approvals_seen) == 1

    # ASK mode allows read-only knowledge_search and dataset_query without approval
    ana.register_dataset("data.csv")
    obs_search = dispatcher_ask.dispatch("knowledge_search", {"query": "fail-closed security"}, return_observation=True)
    assert obs_search.success is True
    parsed_search = json.loads(obs_search.output)
    assert parsed_search["citations_verified"] is True
    assert len(parsed_search["citations"]) == 1

    obs_sql = dispatcher_ask.dispatch("dataset_query", {"sql": "SELECT SUM(v) AS total FROM data"}, return_observation=True)
    assert obs_sql.success is True
    assert "30" in obs_sql.output
    assert "[EXTERNAL UNTRUSTED" in obs_sql.output


def test_e2e_http_flows_document_rag_and_analytics_chart_and_security(tmp_path: Path):
    import openpyxl

    (tmp_path / "architecture.md").write_text(
        "# ADA Modular Core\nData and Knowledge AI uses SQLite FTS5 and DuckDB read-only analytics.\n",
        encoding="utf-8",
    )
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["quarter", "revenue"])
    ws.append(["Q1", 1000])
    ws.append(["Q2", 1850])
    ws.append(["Q3", 2300])
    wb.save(str(tmp_path / "quarterly.xlsx"))
    (tmp_path / ".env").write_text("TOKEN=secret\n", encoding="utf-8")

    auth_h = {"Authorization": "Bearer secret-studio-token"}
    with _LiveStudioServer(tmp_path, _ScriptedStudioModel([])) as srv:
        # Unauthenticated fails closed with 401
        c_unauth, _, _ = srv.request("GET", "/api/v1/knowledge/documents")
        assert c_unauth == 401

        # E2E Flow 1: Document -> Ingest -> Index -> Retrieve -> Verified Citations
        c_ing, _, t_ing = srv.request("POST", "/api/v1/knowledge/ingest", body={"path": "architecture.md"}, headers=auth_h)
        assert c_ing == 201
        doc = json.loads(t_ing)["document"]
        assert doc["chunk_count"] >= 1

        c_q, _, t_q = srv.request("POST", "/api/v1/knowledge/search", body={"query": "DuckDB read-only analytics"}, headers=auth_h)
        assert c_q == 200
        rag = json.loads(t_q)
        assert rag["citations_verified"] is True
        assert len(rag["citations"]) >= 1
        assert rag["citations"][0]["source_path"] == "architecture.md"
        assert rag["citations"][0]["ref"] in rag["answer"]

        # E2E Flow 2: XLSX -> Catalog -> Governed SQL Query -> Result -> SVG Chart
        c_ds, _, t_ds = srv.request("POST", "/api/v1/analytics/datasets", body={"path": "quarterly.xlsx"}, headers=auth_h)
        assert c_ds == 201
        assert json.loads(t_ds)["dataset"]["name"] == "quarterly"

        c_sql, _, t_sql = srv.request(
            "POST",
            "/api/v1/analytics/query",
            body={
                "sql": "SELECT quarter, revenue FROM quarterly ORDER BY quarter",
                "chart_type": "bar",
                "x_field": "quarter",
                "y_field": "revenue",
                "chart_title": "Quarterly Revenue",
            },
            headers=auth_h,
        )
        assert c_sql == 200
        qdata = json.loads(t_sql)
        assert qdata["result"]["row_count"] == 3
        assert qdata["chart"]["chart_type"] == "bar"
        assert "<svg" in qdata["chart"]["svg"]
        assert "Quarterly Revenue" in qdata["chart"]["svg"]

        # Security: 403 on secret ingest, path traversal, and SQL injection
        assert srv.request("POST", "/api/v1/knowledge/ingest", body={"path": ".env"}, headers=auth_h)[0] == 403
        assert srv.request("POST", "/api/v1/analytics/datasets", body={"path": "../evil.csv"}, headers=auth_h)[0] == 403
        assert srv.request("POST", "/api/v1/analytics/query", body={"sql": "DROP TABLE quarterly"}, headers=auth_h)[0] == 403
        assert srv.request("POST", "/api/v1/analytics/query", body={"sql": "SELECT * FROM read_csv_auto('/etc/passwd')"}, headers=auth_h)[0] == 403
