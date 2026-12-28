"""
Deterministic structural chunker for ADA Data & Knowledge AI (Phase 4.1).
Produces stable chunk IDs preserving doc_id, page_number, char_start, char_end, and section_title.
"""

from __future__ import annotations

from typing import List, Sequence

from ada.knowledge.models import ChunkRecord, ExtractedPage


def chunk_pages(
    doc_id: str,
    source_path: str,
    pages: Sequence[ExtractedPage],
    *,
    chunk_size: int = 1000,
    overlap: int = 150,
) -> List[ChunkRecord]:
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be >= 0 and < chunk_size")

    chunks: List[ChunkRecord] = []
    global_idx = 0
    step = chunk_size - overlap

    for page in pages:
        text = (page.text or "").strip()
        if not text:
            continue
        length = len(text)
        start = 0
        local_idx = 0
        while start < length:
            end = min(start + chunk_size, length)
            # Prefer breaking on paragraph or sentence boundary when possible
            if end < length:
                para_break = text.rfind("\n\n", start + step // 2, end)
                if para_break > start:
                    end = para_break
                else:
                    line_break = text.rfind("\n", start + step // 2, end)
                    if line_break > start:
                        end = line_break
            snippet = text[start:end].strip()
            if snippet:
                chunk_id = f"{doc_id}_p{page.page_number}_c{local_idx}"
                chunks.append(
                    ChunkRecord(
                        chunk_id=chunk_id,
                        doc_id=doc_id,
                        source_path=source_path,
                        chunk_index=global_idx,
                        page_number=page.page_number,
                        char_start=start,
                        char_end=end,
                        section_title=page.section_title or "",
                        text=snippet,
                    )
                )
                global_idx += 1
                local_idx += 1
            if end >= length:
                break
            next_start = max(end - overlap, start + 1)
            start = next_start
    return chunks
