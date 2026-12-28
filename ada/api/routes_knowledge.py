"""
FastAPI routes for ADA Data & Knowledge AI (Phase 4.3).
Mounted onto the existing Developer Studio FastAPI app, sharing the exact same
StudioTokenAuthProvider, CORS, CSP, and workspace confinement boundaries.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ada.knowledge.analytics import AnalyticsEngine, AnalyticsSecurityError
from ada.knowledge.charts import build_chart
from ada.knowledge.security import KnowledgeSecurityError
from ada.knowledge.service import KnowledgeService
from ada.security.auth import Principal


class IngestDocumentRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=1024)
    tags: List[str] = Field(default_factory=list)
    force: bool = False


class SearchKnowledgeRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)
    top_k: int = Field(default=5, ge=1, le=50)
    doc_id: Optional[str] = None
    mime_type: Optional[str] = None


class RegisterDatasetRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=1024)
    name: Optional[str] = Field(default=None, max_length=64)


class RunAnalyticsQueryRequest(BaseModel):
    sql: str = Field(..., min_length=1, max_length=20_000)
    max_rows: int = Field(default=500, ge=1, le=5000)
    chart_type: Optional[str] = Field(default=None, max_length=16)
    x_field: Optional[str] = None
    y_field: Optional[str] = None
    chart_title: str = ""


class SaveDashboardRequest(BaseModel):
    dashboard_id: Optional[str] = Field(default=None, max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    spec: Dict[str, Any] = Field(default_factory=dict)


def build_knowledge_router(
    knowledge_service: KnowledgeService,
    analytics_engine: AnalyticsEngine,
    require_principal: Callable[..., Principal],
) -> APIRouter:
    router = APIRouter(tags=["data-knowledge"])

    # ------------------------------------------------------------------
    # Knowledge Documents & Cited Search
    # ------------------------------------------------------------------

    @router.post("/api/v1/knowledge/ingest", status_code=status.HTTP_201_CREATED)
    def ingest_document(
        body: IngestDocumentRequest,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        try:
            rec, skipped = knowledge_service.ingest_file(body.path, tags=body.tags, force=body.force)
        except KnowledgeSecurityError as err:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(err)) from err
        except FileNotFoundError as err:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(err)) from err
        except (ValueError, RuntimeError) as err:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err)) from err
        return {"document": rec.to_dict(), "skipped_unchanged": skipped}

    @router.get("/api/v1/knowledge/documents")
    def list_documents(_principal: Principal = Depends(require_principal)) -> Dict[str, Any]:
        docs = [d.to_dict() for d in knowledge_service.store.list_documents()]
        return {"documents": docs}

    @router.delete("/api/v1/knowledge/documents/{doc_id}")
    def delete_document(
        doc_id: str,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        removed = knowledge_service.store.delete_document(doc_id)
        if not removed:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document not found: {doc_id}")
        return {"doc_id": doc_id, "deleted": True}

    @router.post("/api/v1/knowledge/search")
    def search_knowledge(
        body: SearchKnowledgeRequest,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        return knowledge_service.build_cited_response(
            body.query,
            top_k=body.top_k,
            doc_id=body.doc_id,
            mime_type=body.mime_type,
        )

    # ------------------------------------------------------------------
    # Analytics Datasets, Governed SQL & Local SVG Charts
    # ------------------------------------------------------------------

    @router.post("/api/v1/analytics/datasets", status_code=status.HTTP_201_CREATED)
    def register_dataset(
        body: RegisterDatasetRequest,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        try:
            ds = analytics_engine.register_dataset(body.path, name=body.name)
        except KnowledgeSecurityError as err:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(err)) from err
        except FileNotFoundError as err:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(err)) from err
        except (ValueError, RuntimeError) as err:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err)) from err
        return {"dataset": ds.to_dict()}

    @router.get("/api/v1/analytics/datasets")
    def list_datasets(_principal: Principal = Depends(require_principal)) -> Dict[str, Any]:
        return {"datasets": [d.to_dict() for d in knowledge_service.store.list_datasets()]}

    @router.get("/api/v1/analytics/datasets/{name_or_id}/profile")
    def dataset_profile(
        name_or_id: str,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        ds = knowledge_service.store.get_dataset(name_or_id)
        if ds is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Dataset not found: {name_or_id}")
        return {"dataset": ds.to_dict()}

    @router.delete("/api/v1/analytics/datasets/{name_or_id}")
    def delete_dataset(
        name_or_id: str,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        removed = knowledge_service.store.delete_dataset(name_or_id)
        if not removed:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Dataset not found: {name_or_id}")
        return {"dataset": name_or_id, "deleted": True}

    @router.post("/api/v1/analytics/query")
    def run_query(
        body: RunAnalyticsQueryRequest,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        try:
            res = analytics_engine.query(body.sql, max_rows=body.max_rows)
        except AnalyticsSecurityError as err:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(err)) from err
        except TimeoutError as err:
            raise HTTPException(status_code=status.HTTP_408_REQUEST_TIMEOUT, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err)) from err

        payload: Dict[str, Any] = {"result": res.to_dict(), "chart": None}
        if body.chart_type:
            chart = build_chart(
                res,
                chart_type=body.chart_type,
                x_field=body.x_field,
                y_field=body.y_field,
                title=body.chart_title,
            )
            payload["chart"] = chart.to_dict()
        return payload

    @router.get("/api/v1/analytics/dashboards")
    def list_dashboards(_principal: Principal = Depends(require_principal)) -> Dict[str, Any]:
        return {"dashboards": knowledge_service.store.list_dashboards()}

    @router.post("/api/v1/analytics/dashboards", status_code=status.HTTP_201_CREATED)
    def save_dashboard(
        body: SaveDashboardRequest,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        did = body.dashboard_id or f"dash_{uuid.uuid4().hex[:8]}"
        saved = knowledge_service.store.save_dashboard(did, body.title, body.spec)
        return {"dashboard": saved}

    return router
