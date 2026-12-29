"""
KnowledgeService: Document Ingestion, SHA-256 Idempotency, Hybrid BM25 + Vector RRF
Retrieval, and Verifiable Citation Grounding (Phase 4.1).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ada.agent.context import mark_untrusted_result
from ada.knowledge.chunker import chunk_pages
from ada.knowledge.embeddings import (
    EmbeddingProvider,
    OllamaEmbeddingProvider,
    cosine_similarity,
)
from ada.knowledge.extractors import extract_document
from ada.knowledge.models import Citation, DocumentRecord, SearchHit
from ada.knowledge.ocr import OCRConfig, OCREngine
from ada.knowledge.security import validate_knowledge_path
from ada.knowledge.store import KnowledgeStore


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


class KnowledgeService:
    """
    Facade for Phase 4.1 Knowledge Core.
    All file access is strictly confined to `workspace_root` via `validate_knowledge_path`.
    """

    def __init__(
        self,
        workspace_root: Path,
        *,
        db_path: Optional[Path] = None,
        embedding_provider: Optional[EmbeddingProvider] = None,
        use_ollama_if_available: bool = True,
        chunk_size: int = 1000,
        chunk_overlap: int = 150,
        ocr_engine: Optional[OCREngine] = None,
        ocr_config: Optional[OCRConfig] = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.store = KnowledgeStore(db_path or (self.workspace_root / ".ada" / "knowledge" / "knowledge.sqlite3"))
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.ocr_engine = ocr_engine
        self.ocr_config = ocr_config
        if embedding_provider is not None:
            self.embedding_provider: Optional[EmbeddingProvider] = embedding_provider
        elif use_ollama_if_available:
            self.embedding_provider = OllamaEmbeddingProvider()
        else:
            self.embedding_provider = None

    def _active_embedding_provider(self) -> Optional[EmbeddingProvider]:
        if self.embedding_provider is None:
            return None
        try:
            if self.embedding_provider.is_available():
                return self.embedding_provider
        except Exception:
            return None
        return None

    def ingest_file(
        self,
        path: str,
        *,
        tags: Optional[List[str]] = None,
        force: bool = False,
        cancellation_signal: Any = None,
    ) -> Tuple[DocumentRecord, bool]:
        """
        Ingests a workspace file idempotently.
        Returns `(DocumentRecord, skipped_unchanged)`.
        """
        resolved = validate_knowledge_path(self.workspace_root, path, must_exist=True)
        rel_path = resolved.relative_to(self.workspace_root).as_posix()
        file_sha = _sha256_file(resolved)

        existing = self.store.get_document_by_path(rel_path)
        if existing is not None and existing.sha256 == file_sha and not force:
            return existing, True

        mime_type, title, pages, meta = extract_document(
            resolved,
            ocr_engine=self.ocr_engine,
            ocr_config=self.ocr_config,
            cancellation_signal=cancellation_signal,
        )
        if tags:
            meta["tags"] = sorted({str(t).strip() for t in tags if str(t).strip()})

        doc_id = f"doc_{hashlib.sha256(rel_path.encode('utf-8')).hexdigest()[:10]}"
        chunks = chunk_pages(
            doc_id=doc_id,
            source_path=rel_path,
            pages=pages,
            chunk_size=self.chunk_size,
            overlap=self.chunk_overlap,
        )

        embeddings_payload: Optional[List[Tuple[str, str, Sequence[float]]]] = None
        provider = self._active_embedding_provider()
        if provider is not None and chunks:
            try:
                vecs = provider.embed([c.text for c in chunks])
                if len(vecs) == len(chunks):
                    embeddings_payload = [
                        (c.chunk_id, provider.model_id, v)
                        for c, v in zip(chunks, vecs)
                    ]
                    meta["embedding_model"] = provider.model_id
            except Exception:
                # Clean fallback to BM25-only indexing
                embeddings_payload = None

        record = DocumentRecord(
            doc_id=doc_id,
            source_path=rel_path,
            sha256=file_sha,
            mime_type=mime_type,
            size_bytes=resolved.stat().st_size,
            title=title,
            page_count=len(pages),
            chunk_count=len(chunks),
            metadata=meta,
            ingested_at=time.time(),
        )
        self.store.upsert_document(record, chunks, embeddings=embeddings_payload)
        return record, False

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        doc_id: Optional[str] = None,
        mime_type: Optional[str] = None,
    ) -> List[SearchHit]:
        """
        Executes Hybrid RRF search combining SQLite FTS5 BM25 + optional local vector similarity.
        Automatically degrades to pure BM25 when no local embedding provider is available.
        """
        clean_query = (query or "").strip()
        if not clean_query:
            return []
        top_k = max(1, min(int(top_k), 50))
        candidate_k = max(top_k * 4, 20)

        bm25_results = self.store.search_bm25(
            clean_query,
            limit=candidate_k,
            doc_id=doc_id,
            mime_type=mime_type,
        )
        bm25_ranks: Dict[str, int] = {}
        chunk_map = {}
        for rank, (chunk, _score) in enumerate(bm25_results, start=1):
            bm25_ranks[chunk.chunk_id] = rank
            chunk_map[chunk.chunk_id] = chunk

        vector_ranks: Dict[str, int] = {}
        provider = self._active_embedding_provider()
        if provider is not None:
            try:
                stored_vecs = self.store.load_embeddings(
                    provider.model_id,
                    doc_id=doc_id,
                    mime_type=mime_type,
                )
                if stored_vecs:
                    q_vec = provider.embed([clean_query])[0]
                    scored_vecs = [
                        (cid, cosine_similarity(q_vec, vec))
                        for cid, vec in stored_vecs
                    ]
                    scored_vecs.sort(key=lambda item: -item[1])
                    top_vec_ids = [cid for cid, sim in scored_vecs[:candidate_k] if sim > 0.0]
                    missing = [cid for cid in top_vec_ids if cid not in chunk_map]
                    if missing:
                        chunk_map.update(self.store.get_chunks_by_ids(missing))
                    for rank, cid in enumerate(top_vec_ids, start=1):
                        if cid in chunk_map:
                            vector_ranks[cid] = rank
            except Exception:
                vector_ranks = {}

        # Reciprocal Rank Fusion (k=60)
        rrf_k = 60.0
        combined: List[Tuple[str, float]] = []
        all_ids = set(bm25_ranks.keys()) | set(vector_ranks.keys())
        for cid in all_ids:
            score = 0.0
            if cid in bm25_ranks:
                score += 1.0 / (rrf_k + bm25_ranks[cid])
            if cid in vector_ranks:
                score += 1.0 / (rrf_k + vector_ranks[cid])
            combined.append((cid, score))

        combined.sort(key=lambda item: (-item[1], item[0]))

        hits: List[SearchHit] = []
        doc_cache: Dict[str, Optional[DocumentRecord]] = {}
        for cid, score in combined[:top_k]:
            chunk = chunk_map[cid]
            excerpt = chunk.text[:320].replace("\n", " ").strip()
            if chunk.doc_id not in doc_cache:
                doc_cache[chunk.doc_id] = self.store.get_document(chunk.doc_id)
            doc_rec = doc_cache[chunk.doc_id]
            page_regions: Tuple[Dict[str, Any], ...] = ()
            if doc_rec and isinstance(doc_rec.metadata, dict):
                by_page = doc_rec.metadata.get("ocr_regions_by_page")
                if isinstance(by_page, dict):
                    raw_regs = by_page.get(str(chunk.page_number))
                    if isinstance(raw_regs, list):
                        page_regions = tuple(raw_regs)
            citation = Citation(
                doc_id=chunk.doc_id,
                source_path=chunk.source_path,
                page_number=chunk.page_number,
                chunk_id=chunk.chunk_id,
                score=score,
                excerpt=excerpt,
                regions=page_regions,
            )
            hits.append(
                SearchHit(
                    chunk=chunk,
                    score=score,
                    citation=citation,
                    bm25_rank=bm25_ranks.get(cid),
                    vector_rank=vector_ranks.get(cid),
                )
            )
        return hits

    def build_cited_response(
        self,
        query: str,
        *,
        top_k: int = 5,
        doc_id: Optional[str] = None,
        mime_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Retrieves evidence chunks, wraps them as untrusted data for safe LLM consumption,
        and synthesizes a deterministic citation-grounded answer block.
        """
        hits = self.search(query, top_k=top_k, doc_id=doc_id, mime_type=mime_type)
        citations = [h.citation.to_dict() for h in hits]
        if not hits:
            return {
                "query": query,
                "mode": "hybrid" if self._active_embedding_provider() else "bm25",
                "answer": "No matching document evidence found in the local knowledge store.",
                "citations": [],
                "hits": [],
                "untrusted_context": "",
                "citations_verified": True,
            }

        blocks: List[str] = []
        summary_lines: List[str] = []
        for hit in hits:
            ref = hit.citation.format_ref()
            blocks.append(
                mark_untrusted_result(
                    f"KNOWLEDGE CHUNK {ref} ({hit.chunk.source_path}, p.{hit.chunk.page_number})",
                    hit.chunk.text,
                )
            )
            summary_lines.append(f"- {hit.citation.excerpt} {ref}")

        answer_text = (
            f"Grounded evidence for '{query}' ({len(hits)} verified source chunk(s)):\n"
            + "\n".join(summary_lines)
        )
        verified = self.verify_citations(answer_text, [h.citation.chunk_id for h in hits])
        return {
            "query": query,
            "mode": "hybrid" if self._active_embedding_provider() else "bm25",
            "answer": answer_text,
            "citations": citations,
            "hits": [h.to_dict() for h in hits],
            "untrusted_context": "\n\n".join(blocks),
            "citations_verified": verified,
        }

    @staticmethod
    def verify_citations(answer_text: str, allowed_chunk_ids: Sequence[str]) -> bool:
        """
        Deterministically verifies that every `[doc_...:pN#chunk_id]` reference in `answer_text`
        corresponds to an actual retrieved chunk_id.
        """
        allowed = set(allowed_chunk_ids)
        refs = re.findall(r"\[doc_[a-f0-9]+:p\d+#([^\]]+)\]", answer_text or "")
        if not refs:
            return False
        return all(cid in allowed for cid in refs)
