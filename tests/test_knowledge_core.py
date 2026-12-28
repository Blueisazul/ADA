"""
Tests for Phase 4.1 Knowledge Core (`ada/knowledge/`):
- Ingestion of TXT, MD, HTML, PDF, DOCX, CSV, XLSX, Parquet
- SHA-256 idempotency and deterministic chunking
- SQLite WAL + FTS5 BM25 search & Hybrid RRF with optional embeddings
- Ollama unavailable fallback to BM25
- Verifiable citation grounding & untrusted data tagging
- Security confinement (path traversal, secrets, size ceiling)
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Sequence
import pytest

from ada.knowledge.embeddings import OllamaEmbeddingProvider
from ada.knowledge.security import KnowledgeSecurityError, validate_knowledge_path
from ada.knowledge.service import KnowledgeService


class _FakeEmbeddingProvider:
    model_id = "fake:embed-v1"

    def is_available(self) -> bool:
        return True

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        vecs: List[List[float]] = []
        for t in texts:
            low = t.lower()
            vecs.append([
                1.0 if ("quantum" in low or "physics" in low) else 0.0,
                1.0 if ("revenue" in low or "sales" in low or "quarter" in low) else 0.0,
                1.0 if ("policy" in low or "security" in low) else 0.0,
                0.1,
            ])
        return vecs


def _create_sample_pdf(path: Path, text: str) -> None:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    # Add minimal Helvetica Type1 font & text stream so pypdf.extract_text() reads real PDF text
    font_dict = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = writer._add_object(font_dict)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})
    })
    safe = text.replace("(", "[").replace(")", "]")
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as f:
        writer.write(f)


def test_ingest_all_supported_formats_and_idempotency(tmp_path: Path):
    import docx
    import openpyxl
    import pyarrow as pa
    import pyarrow.parquet as pq

    (tmp_path / "notes.md").write_text("# ADA Architecture\nADA Core is the single orchestrator.\n", encoding="utf-8")
    (tmp_path / "readme.txt").write_text("Plain text security handbook for local deployments.\n", encoding="utf-8")
    (tmp_path / "page.html").write_text(
        "<html><head><title>Web Guide</title><script>alert(1)</script></head><body><h1>Guide</h1><p>Offline HTML parsing works.</p></body></html>",
        encoding="utf-8",
    )
    _create_sample_pdf(tmp_path / "spec.pdf", "ADA PDF specification offline retrieval")

    d = docx.Document()
    d.add_heading("Quarterly Report", level=1)
    d.add_paragraph("Total Q4 revenue reached 125000 USD.")
    d.save(str(tmp_path / "report.docx"))

    (tmp_path / "sales.csv").write_text("region,amount\nNorth,100\nSouth,250\n", encoding="utf-8")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Metrics"
    ws.append(["metric", "value"])
    ws.append(["latency_ms", 42])
    wb.save(str(tmp_path / "metrics.xlsx"))

    pq.write_table(pa.table({"item": ["alpha", "beta"], "qty": [10, 20]}), str(tmp_path / "inventory.parquet"))

    svc = KnowledgeService(tmp_path, use_ollama_if_available=False)

    for fname in ("notes.md", "readme.txt", "page.html", "spec.pdf", "report.docx", "sales.csv", "metrics.xlsx", "inventory.parquet"):
        rec, skipped = svc.ingest_file(fname)
        assert skipped is False
        assert rec.chunk_count >= 1

    # SHA-256 idempotency: second ingest is skipped
    rec2, skipped2 = svc.ingest_file("notes.md")
    assert skipped2 is True
    assert rec2.title == "ADA Architecture"

    # Modifying file triggers re-index
    (tmp_path / "notes.md").write_text("# ADA Architecture\nUpdated content with DuckDB analytics.\n", encoding="utf-8")
    rec3, skipped3 = svc.ingest_file("notes.md")
    assert skipped3 is False
    assert rec3.sha256 != rec2.sha256

    docs = svc.store.list_documents()
    assert len(docs) == 8

    # Verify script tag was stripped from HTML
    html_hits = svc.search("Offline HTML parsing")
    assert len(html_hits) >= 1
    assert "alert(1)" not in html_hits[0].chunk.text


def test_hybrid_search_and_verifiable_citations(tmp_path: Path):
    (tmp_path / "physics.txt").write_text("Quantum entanglement experiments in optical cavities.\n", encoding="utf-8")
    (tmp_path / "finance.txt").write_text("Annual revenue growth and quarter sales summary.\n", encoding="utf-8")

    svc = KnowledgeService(tmp_path, embedding_provider=_FakeEmbeddingProvider())
    svc.ingest_file("physics.txt")
    svc.ingest_file("finance.txt")

    resp = svc.build_cited_response("quantum physics", top_k=3)
    assert resp["mode"] == "hybrid"
    assert resp["citations_verified"] is True
    assert len(resp["citations"]) >= 1
    assert resp["citations"][0]["source_path"] == "physics.txt"
    assert "[EXTERNAL UNTRUSTED" in resp["untrusted_context"]

    # Hallucinated citation must fail verification
    assert svc.verify_citations("Claim [doc_deadbeef00:p1#fake_chunk_99]", [resp["citations"][0]["chunk_id"]]) is False


def test_ollama_unavailable_degrades_cleanly_to_bm25(tmp_path: Path):
    (tmp_path / "guide.md").write_text("# Offline Guide\nSQLite FTS5 BM25 works without Ollama.\n", encoding="utf-8")
    unreachable_ollama = OllamaEmbeddingProvider(model="nonexistent-local-model", base_url="http://127.0.0.1:1", timeout_seconds=0.5)
    assert unreachable_ollama.is_available() is False

    svc = KnowledgeService(tmp_path, embedding_provider=unreachable_ollama)
    rec, _ = svc.ingest_file("guide.md")
    assert rec.chunk_count == 1
    resp = svc.build_cited_response("SQLite FTS5 BM25")
    assert resp["mode"] == "bm25"
    assert resp["citations_verified"] is True
    assert len(resp["citations"]) == 1


def test_knowledge_security_blocks_traversal_secrets_and_oversized_files(tmp_path: Path):
    (tmp_path / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    (tmp_path / "big.txt").write_text("x" * 2048, encoding="utf-8")
    svc = KnowledgeService(tmp_path, use_ollama_if_available=False)

    with pytest.raises(KnowledgeSecurityError):
        svc.ingest_file("../outside.txt")

    with pytest.raises(KnowledgeSecurityError):
        svc.ingest_file(".env")

    with pytest.raises(KnowledgeSecurityError):
        validate_knowledge_path(tmp_path, "big.txt", max_file_bytes=512)
