"""
SQLite WAL + FTS5 persistent store for ADA Data & Knowledge AI (Phase 4.1 & 4.2).
Strictly isolated from SQLiteSessionStore and Evocara conversational memory.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ada.knowledge.embeddings import pack_vector, unpack_vector
from ada.knowledge.models import ChunkRecord, DatasetRecord, DocumentRecord


def _sanitize_fts5_query(query: str) -> str:
    """Converts arbitrary user text into a safe FTS5 MATCH query."""
    tokens = re.findall(r"[A-Za-z0-9_]+", (query or "").strip())
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"' for t in tokens[:24])


class KnowledgeStore:
    """
    Embedded SQLite WAL + FTS5 store for documents, chunks, optional vector BLOBs,
    tabular datasets catalog, and saved declarative dashboards.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5.0)
        db.execute("PRAGMA journal_mode=WAL;")
        db.execute("PRAGMA busy_timeout=5000;")
        db.execute("PRAGMA foreign_keys=ON;")
        return db

    def _init_schema(self) -> None:
        with self._lock:
            db = self._connect()
            try:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS documents (
                        doc_id TEXT PRIMARY KEY,
                        source_path TEXT NOT NULL UNIQUE,
                        sha256 TEXT NOT NULL,
                        mime_type TEXT NOT NULL,
                        size_bytes INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        page_count INTEGER NOT NULL,
                        chunk_count INTEGER NOT NULL,
                        metadata_json TEXT NOT NULL,
                        ingested_at REAL NOT NULL
                    );
                """)
                db.execute("CREATE INDEX IF NOT EXISTS idx_docs_sha ON documents(sha256);")

                db.execute("""
                    CREATE TABLE IF NOT EXISTS chunks (
                        chunk_id TEXT PRIMARY KEY,
                        doc_id TEXT NOT NULL,
                        source_path TEXT NOT NULL,
                        chunk_index INTEGER NOT NULL,
                        page_number INTEGER NOT NULL,
                        char_start INTEGER NOT NULL,
                        char_end INTEGER NOT NULL,
                        section_title TEXT NOT NULL,
                        text TEXT NOT NULL,
                        FOREIGN KEY(doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
                    );
                """)
                db.execute("CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id, chunk_index ASC);")

                db.execute("""
                    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                        chunk_id UNINDEXED,
                        doc_id UNINDEXED,
                        section_title,
                        text,
                        tokenize='unicode61'
                    );
                """)

                db.execute("""
                    CREATE TABLE IF NOT EXISTS chunk_embeddings (
                        chunk_id TEXT PRIMARY KEY,
                        doc_id TEXT NOT NULL,
                        model_id TEXT NOT NULL,
                        dim INTEGER NOT NULL,
                        vector_blob BLOB NOT NULL,
                        FOREIGN KEY(chunk_id) REFERENCES chunks(chunk_id) ON DELETE CASCADE
                    );
                """)
                db.execute("CREATE INDEX IF NOT EXISTS idx_emb_model ON chunk_embeddings(model_id);")

                db.execute("""
                    CREATE TABLE IF NOT EXISTS datasets (
                        dataset_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL UNIQUE,
                        source_path TEXT NOT NULL UNIQUE,
                        sha256 TEXT NOT NULL,
                        format TEXT NOT NULL,
                        row_count INTEGER NOT NULL,
                        columns_json TEXT NOT NULL,
                        profile_json TEXT NOT NULL,
                        created_at REAL NOT NULL
                    );
                """)

                db.execute("""
                    CREATE TABLE IF NOT EXISTS dashboards (
                        dashboard_id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        spec_json TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    );
                """)
                db.commit()
            finally:
                db.close()

    # ------------------------------------------------------------------
    # Documents & Chunks
    # ------------------------------------------------------------------

    def get_document(self, doc_id: str) -> Optional[DocumentRecord]:
        with self._lock:
            db = self._connect()
            try:
                row = db.execute(
                    """
                    SELECT doc_id, source_path, sha256, mime_type, size_bytes, title,
                           page_count, chunk_count, metadata_json, ingested_at
                    FROM documents WHERE doc_id = ?
                    """,
                    (doc_id,),
                ).fetchone()
            finally:
                db.close()
        return self._row_to_doc(row) if row else None

    def get_document_by_path(self, source_path: str) -> Optional[DocumentRecord]:
        with self._lock:
            db = self._connect()
            try:
                row = db.execute(
                    """
                    SELECT doc_id, source_path, sha256, mime_type, size_bytes, title,
                           page_count, chunk_count, metadata_json, ingested_at
                    FROM documents WHERE source_path = ?
                    """,
                    (source_path,),
                ).fetchone()
            finally:
                db.close()
        return self._row_to_doc(row) if row else None

    def list_documents(self, limit: int = 200) -> List[DocumentRecord]:
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute(
                    """
                    SELECT doc_id, source_path, sha256, mime_type, size_bytes, title,
                           page_count, chunk_count, metadata_json, ingested_at
                    FROM documents ORDER BY ingested_at DESC LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            finally:
                db.close()
        return [self._row_to_doc(r) for r in rows]

    def upsert_document(
        self,
        doc: DocumentRecord,
        chunks: Sequence[ChunkRecord],
        *,
        embeddings: Optional[Sequence[Tuple[str, str, Sequence[float]]]] = None,
    ) -> None:
        """Atomically replaces a document, its chunks, FTS5 entries, and optional embeddings."""
        meta_json = json.dumps(doc.metadata or {}, default=str, ensure_ascii=False)
        with self._lock:
            db = self._connect()
            try:
                # Remove prior rows for this doc_id or source_path cleanly
                old_ids = [
                    r[0]
                    for r in db.execute(
                        "SELECT doc_id FROM documents WHERE doc_id = ? OR source_path = ?",
                        (doc.doc_id, doc.source_path),
                    ).fetchall()
                ]
                for old_id in old_ids:
                    db.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (old_id,))
                    db.execute("DELETE FROM chunk_embeddings WHERE doc_id = ?", (old_id,))
                    db.execute("DELETE FROM chunks WHERE doc_id = ?", (old_id,))
                    db.execute("DELETE FROM documents WHERE doc_id = ?", (old_id,))

                db.execute(
                    """
                    INSERT INTO documents (
                        doc_id, source_path, sha256, mime_type, size_bytes,
                        title, page_count, chunk_count, metadata_json, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc.doc_id,
                        doc.source_path,
                        doc.sha256,
                        doc.mime_type,
                        int(doc.size_bytes),
                        doc.title,
                        int(doc.page_count),
                        len(chunks),
                        meta_json,
                        float(doc.ingested_at or time.time()),
                    ),
                )

                for ch in chunks:
                    db.execute(
                        """
                        INSERT INTO chunks (
                            chunk_id, doc_id, source_path, chunk_index, page_number,
                            char_start, char_end, section_title, text
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ch.chunk_id,
                            ch.doc_id,
                            ch.source_path,
                            int(ch.chunk_index),
                            int(ch.page_number),
                            int(ch.char_start),
                            int(ch.char_end),
                            ch.section_title,
                            ch.text,
                        ),
                    )
                    db.execute(
                        "INSERT INTO chunks_fts (chunk_id, doc_id, section_title, text) VALUES (?, ?, ?, ?)",
                        (ch.chunk_id, ch.doc_id, ch.section_title, ch.text),
                    )

                if embeddings:
                    for chunk_id, model_id, vec in embeddings:
                        if vec:
                            db.execute(
                                """
                                INSERT OR REPLACE INTO chunk_embeddings (chunk_id, doc_id, model_id, dim, vector_blob)
                                VALUES (?, ?, ?, ?, ?)
                                """,
                                (chunk_id, doc.doc_id, model_id, len(vec), pack_vector(vec)),
                            )
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

    def delete_document(self, doc_id: str) -> bool:
        with self._lock:
            db = self._connect()
            try:
                cur = db.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
                db.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc_id,))
                db.commit()
                return cur.rowcount > 0
            finally:
                db.close()

    def get_chunks_by_ids(self, chunk_ids: Sequence[str]) -> Dict[str, ChunkRecord]:
        if not chunk_ids:
            return {}
        placeholders = ",".join("?" for _ in chunk_ids)
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute(
                    f"""
                    SELECT chunk_id, doc_id, source_path, chunk_index, page_number,
                           char_start, char_end, section_title, text
                    FROM chunks WHERE chunk_id IN ({placeholders})
                    """,
                    tuple(chunk_ids),
                ).fetchall()
            finally:
                db.close()
        return {r[0]: self._row_to_chunk(r) for r in rows}

    def search_bm25(
        self,
        query: str,
        *,
        limit: int = 20,
        doc_id: Optional[str] = None,
        mime_type: Optional[str] = None,
    ) -> List[Tuple[ChunkRecord, float]]:
        fts_q = _sanitize_fts5_query(query)
        if not fts_q:
            return []
        clauses = ["chunks_fts MATCH ?"]
        params: List[Any] = [fts_q]
        if doc_id:
            clauses.append("c.doc_id = ?")
            params.append(doc_id)
        if mime_type:
            clauses.append("d.mime_type = ?")
            params.append(mime_type)
        params.append(int(limit))
        where_sql = " AND ".join(clauses)
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute(
                    f"""
                    SELECT c.chunk_id, c.doc_id, c.source_path, c.chunk_index, c.page_number,
                           c.char_start, c.char_end, c.section_title, c.text,
                           bm25(chunks_fts) AS rank_score
                    FROM chunks_fts
                    JOIN chunks c ON c.chunk_id = chunks_fts.chunk_id
                    JOIN documents d ON d.doc_id = c.doc_id
                    WHERE {where_sql}
                    ORDER BY rank_score ASC
                    LIMIT ?
                    """,
                    tuple(params),
                ).fetchall()
            finally:
                db.close()
        # FTS5 bm25() returns negative scores where more negative is better; convert to positive relevance
        return [(self._row_to_chunk(r[:9]), float(-r[9]) if r[9] is not None else 0.0) for r in rows]

    def load_embeddings(
        self,
        model_id: str,
        *,
        doc_id: Optional[str] = None,
        mime_type: Optional[str] = None,
    ) -> List[Tuple[str, List[float]]]:
        clauses = ["e.model_id = ?"]
        params: List[Any] = [model_id]
        if doc_id:
            clauses.append("e.doc_id = ?")
            params.append(doc_id)
        if mime_type:
            clauses.append("d.mime_type = ?")
            params.append(mime_type)
        where_sql = " AND ".join(clauses)
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute(
                    f"""
                    SELECT e.chunk_id, e.dim, e.vector_blob
                    FROM chunk_embeddings e
                    JOIN documents d ON d.doc_id = e.doc_id
                    WHERE {where_sql}
                    """,
                    tuple(params),
                ).fetchall()
            finally:
                db.close()
        return [(r[0], unpack_vector(r[2], int(r[1]))) for r in rows]

    # ------------------------------------------------------------------
    # Datasets & Dashboards
    # ------------------------------------------------------------------

    def upsert_dataset(self, ds: DatasetRecord) -> None:
        with self._lock:
            db = self._connect()
            try:
                db.execute(
                    """
                    INSERT OR REPLACE INTO datasets (
                        dataset_id, name, source_path, sha256, format,
                        row_count, columns_json, profile_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ds.dataset_id,
                        ds.name,
                        ds.source_path,
                        ds.sha256,
                        ds.format,
                        int(ds.row_count),
                        json.dumps(ds.columns, default=str, ensure_ascii=False),
                        json.dumps(ds.profile, default=str, ensure_ascii=False),
                        float(ds.created_at or time.time()),
                    ),
                )
                db.commit()
            finally:
                db.close()

    def get_dataset(self, name_or_id: str) -> Optional[DatasetRecord]:
        with self._lock:
            db = self._connect()
            try:
                row = db.execute(
                    """
                    SELECT dataset_id, name, source_path, sha256, format,
                           row_count, columns_json, profile_json, created_at
                    FROM datasets WHERE dataset_id = ? OR name = ?
                    """,
                    (name_or_id, name_or_id),
                ).fetchone()
            finally:
                db.close()
        return self._row_to_dataset(row) if row else None

    def list_datasets(self) -> List[DatasetRecord]:
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute(
                    """
                    SELECT dataset_id, name, source_path, sha256, format,
                           row_count, columns_json, profile_json, created_at
                    FROM datasets ORDER BY created_at DESC
                    """
                ).fetchall()
            finally:
                db.close()
        return [self._row_to_dataset(r) for r in rows]

    def delete_dataset(self, name_or_id: str) -> bool:
        with self._lock:
            db = self._connect()
            try:
                cur = db.execute("DELETE FROM datasets WHERE dataset_id = ? OR name = ?", (name_or_id, name_or_id))
                db.commit()
                return cur.rowcount > 0
            finally:
                db.close()

    def save_dashboard(self, dashboard_id: str, title: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            db = self._connect()
            try:
                db.execute(
                    """
                    INSERT OR REPLACE INTO dashboards (dashboard_id, title, spec_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (dashboard_id, title, json.dumps(spec, default=str, ensure_ascii=False), now),
                )
                db.commit()
            finally:
                db.close()
        return {"dashboard_id": dashboard_id, "title": title, "spec": spec, "updated_at": now}

    def list_dashboards(self) -> List[Dict[str, Any]]:
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute(
                    "SELECT dashboard_id, title, spec_json, updated_at FROM dashboards ORDER BY updated_at DESC"
                ).fetchall()
            finally:
                db.close()
        out: List[Dict[str, Any]] = []
        for did, title, spec_json, ts in rows:
            try:
                spec = json.loads(spec_json)
            except Exception:
                spec = {}
            out.append({"dashboard_id": did, "title": title, "spec": spec, "updated_at": float(ts)})
        return out

    # ------------------------------------------------------------------
    # Row mappers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_doc(row: Any) -> DocumentRecord:
        return DocumentRecord(
            doc_id=row[0],
            source_path=row[1],
            sha256=row[2],
            mime_type=row[3],
            size_bytes=int(row[4]),
            title=row[5],
            page_count=int(row[6]),
            chunk_count=int(row[7]),
            metadata=json.loads(row[8]) if row[8] else {},
            ingested_at=float(row[9]),
        )

    @staticmethod
    def _row_to_chunk(row: Any) -> ChunkRecord:
        return ChunkRecord(
            chunk_id=row[0],
            doc_id=row[1],
            source_path=row[2],
            chunk_index=int(row[3]),
            page_number=int(row[4]),
            char_start=int(row[5]),
            char_end=int(row[6]),
            section_title=row[7],
            text=row[8],
        )

    @staticmethod
    def _row_to_dataset(row: Any) -> DatasetRecord:
        return DatasetRecord(
            dataset_id=row[0],
            name=row[1],
            source_path=row[2],
            sha256=row[3],
            format=row[4],
            row_count=int(row[5]),
            columns=json.loads(row[6]) if row[6] else [],
            profile=json.loads(row[7]) if row[7] else {},
            created_at=float(row[8]),
        )
