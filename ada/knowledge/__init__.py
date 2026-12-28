"""
ADA Phase 4 — Data & Knowledge AI (`ada/knowledge/`).
CPU-first, 100% local/offline document ingestion, SQLite WAL + FTS5 hybrid search,
verifiable citation RAG, and governed read-only DuckDB tabular analytics.
Strictly decoupled from Evocara (conversational memory) and ADA Core orchestration.
"""

from ada.knowledge.models import (
    ChartSpec,
    ChunkRecord,
    Citation,
    DatasetRecord,
    DocumentRecord,
    ExtractedPage,
    QueryResult,
    SearchHit,
)
from ada.knowledge.service import KnowledgeService
from ada.knowledge.store import KnowledgeStore

__all__ = [
    "ChartSpec",
    "ChunkRecord",
    "Citation",
    "DatasetRecord",
    "DocumentRecord",
    "ExtractedPage",
    "KnowledgeService",
    "KnowledgeStore",
    "QueryResult",
    "SearchHit",
]
