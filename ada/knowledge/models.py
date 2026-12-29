"""
Domain models for ADA Data & Knowledge AI (Phase 4).
Pure dataclasses with deterministic JSON serialization.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ExtractedPage:
    page_number: int
    text: str
    section_title: str = ""
    regions: Tuple[Dict[str, Any], ...] = ()


@dataclass(frozen=True)
class DocumentRecord:
    doc_id: str
    source_path: str
    sha256: str
    mime_type: str
    size_bytes: int
    title: str
    page_count: int
    chunk_count: int
    metadata: Dict[str, Any] = field(default_factory=dict)
    ingested_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "source_path": self.source_path,
            "sha256": self.sha256,
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
            "title": self.title,
            "page_count": self.page_count,
            "chunk_count": self.chunk_count,
            "metadata": dict(self.metadata or {}),
            "ingested_at": self.ingested_at,
        }


@dataclass(frozen=True)
class ChunkRecord:
    chunk_id: str
    doc_id: str
    source_path: str
    chunk_index: int
    page_number: int
    char_start: int
    char_end: int
    section_title: str
    text: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "source_path": self.source_path,
            "chunk_index": self.chunk_index,
            "page_number": self.page_number,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "section_title": self.section_title,
            "text": self.text,
        }


@dataclass(frozen=True)
class Citation:
    doc_id: str
    source_path: str
    page_number: int
    chunk_id: str
    score: float
    excerpt: str
    regions: Tuple[Dict[str, Any], ...] = ()

    def format_ref(self) -> str:
        return f"[{self.doc_id}:p{self.page_number}#{self.chunk_id}]"

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "ref": self.format_ref(),
            "doc_id": self.doc_id,
            "source_path": self.source_path,
            "page_number": self.page_number,
            "chunk_id": self.chunk_id,
            "score": round(float(self.score), 6),
            "excerpt": self.excerpt,
        }
        if self.regions:
            payload["regions"] = list(self.regions)
        return payload


@dataclass(frozen=True)
class SearchHit:
    chunk: ChunkRecord
    score: float
    citation: Citation
    bm25_rank: Optional[int] = None
    vector_rank: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chunk": self.chunk.to_dict(),
            "score": round(float(self.score), 6),
            "bm25_rank": self.bm25_rank,
            "vector_rank": self.vector_rank,
            "citation": self.citation.to_dict(),
        }


@dataclass(frozen=True)
class DatasetRecord:
    dataset_id: str
    name: str
    source_path: str
    sha256: str
    format: str
    row_count: int
    columns: List[Dict[str, Any]] = field(default_factory=list)
    profile: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "name": self.name,
            "source_path": self.source_path,
            "sha256": self.sha256,
            "format": self.format,
            "row_count": self.row_count,
            "columns": list(self.columns),
            "profile": dict(self.profile),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class QueryResult:
    sql: str
    columns: List[str]
    rows: List[List[Any]]
    row_count: int
    truncated: bool
    duration_ms: float
    dataset_names: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sql": self.sql,
            "columns": list(self.columns),
            "rows": [list(r) for r in self.rows],
            "row_count": self.row_count,
            "truncated": self.truncated,
            "duration_ms": round(float(self.duration_ms), 2),
            "dataset_names": list(self.dataset_names),
        }


@dataclass(frozen=True)
class ChartSpec:
    chart_type: str  # "bar" | "line" | "kpi"
    title: str
    x_field: str
    y_field: str
    points: List[Dict[str, Any]] = field(default_factory=list)
    svg: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chart_type": self.chart_type,
            "title": self.title,
            "x_field": self.x_field,
            "y_field": self.y_field,
            "points": list(self.points),
            "svg": self.svg,
        }
