"""
Document & Tabular Text Extractors for ADA Data & Knowledge AI (Phase 4.1).
Supports TXT, MD, HTML (bs4), PDF (pypdf/pdfplumber), DOCX (python-docx),
CSV (stdlib), XLSX (openpyxl), and Parquet (pyarrow/pandas).
All optional `[data]` dependencies are imported lazily so ADA Core stays lightweight.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ada.knowledge.models import ExtractedPage
from ada.knowledge.ocr import (
    IMAGE_MIME_TYPES,
    OCRConfig,
    OCREngine,
    OCRLimitExceededError,
    OCRUnavailableError,
    SUPPORTED_IMAGE_EXTENSIONS,
)

SUPPORTED_DOCUMENT_EXTENSIONS = frozenset({
    ".txt",
    ".md",
    ".markdown",
    ".html",
    ".htm",
    ".pdf",
    ".docx",
    ".csv",
    ".xlsx",
    ".parquet",
}) | SUPPORTED_IMAGE_EXTENSIONS

DEFAULT_MAX_PDF_PAGES = 500
DEFAULT_MAX_TABULAR_TEXT_ROWS = 2000


def extract_document(
    path: Path,
    *,
    max_pdf_pages: int = DEFAULT_MAX_PDF_PAGES,
    ocr_engine: Optional[OCREngine] = None,
    ocr_config: Optional[OCRConfig] = None,
    cancellation_signal: Any = None,
) -> Tuple[str, str, List[ExtractedPage], Dict[str, Any]]:
    """
    Extracts normalized text pages and metadata from a supported file.
    Returns `(mime_type, title, pages, metadata)`.
    """
    ext = path.suffix.lower()
    if ext not in SUPPORTED_DOCUMENT_EXTENSIONS:
        raise ValueError(f"Unsupported document extension '{ext}'. Supported: {sorted(SUPPORTED_DOCUMENT_EXTENSIONS)}")

    if ext in (".txt", ".md", ".markdown"):
        return _extract_text(path, ext)
    if ext in (".html", ".htm"):
        return _extract_html(path)
    if ext == ".pdf":
        return _extract_pdf(
            path,
            max_pages=max_pdf_pages,
            ocr_engine=ocr_engine,
            ocr_config=ocr_config,
            cancellation_signal=cancellation_signal,
        )
    if ext in SUPPORTED_IMAGE_EXTENSIONS:
        return _extract_image(
            path,
            ext,
            ocr_engine=ocr_engine,
            ocr_config=ocr_config,
            cancellation_signal=cancellation_signal,
        )
    if ext == ".docx":
        return _extract_docx(path)
    if ext == ".csv":
        return _extract_csv(path)
    if ext == ".xlsx":
        return _extract_xlsx(path)
    if ext == ".parquet":
        return _extract_parquet(path)
    raise ValueError(f"Unhandled extension: {ext}")


def _extract_text(path: Path, ext: str) -> Tuple[str, str, List[ExtractedPage], Dict[str, Any]]:
    raw = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    mime = "text/markdown" if ext in (".md", ".markdown") else "text/plain"
    title = path.stem
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("# "):
            title = s[2:].strip()
            break
    return mime, title, [ExtractedPage(page_number=1, text=raw, section_title=title)], {"format": ext.lstrip(".")}


def _extract_html(path: Path) -> Tuple[str, str, List[ExtractedPage], Dict[str, Any]]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(raw, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        title = (soup.title.string.strip() if soup.title and soup.title.string else path.stem)
        text = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
    except ImportError:
        import re
        title = path.stem
        text = re.sub(r"<[^>]+>", " ", raw)
        text = " ".join(text.split())
    return "text/html", title, [ExtractedPage(page_number=1, text=text, section_title=title)], {"format": "html"}


def _extract_image(
    path: Path,
    ext: str,
    *,
    ocr_engine: Optional[OCREngine] = None,
    ocr_config: Optional[OCRConfig] = None,
    cancellation_signal: Any = None,
) -> Tuple[str, str, List[ExtractedPage], Dict[str, Any]]:
    mime = IMAGE_MIME_TYPES.get(ext, "application/octet-stream")
    cfg = ocr_config or OCRConfig()
    title = path.stem

    if ocr_engine is None or not ocr_engine.is_available():
        reason = (
            ocr_engine.unavailable_reason()
            if ocr_engine is not None
            else "Optional local OCR engine is not configured."
        )
        return (
            mime,
            title,
            [ExtractedPage(page_number=1, text="", section_title=title)],
            {
                "format": ext.lstrip("."),
                "ocr_applied": False,
                "ocr_deferred": True,
                "ocr_degraded_reason": reason,
            },
        )

    try:
        res = ocr_engine.extract_image(
            path,
            config=cfg,
            page_number=1,
            cancellation_signal=cancellation_signal,
        )
    except OCRUnavailableError as exc:
        return (
            mime,
            title,
            [ExtractedPage(page_number=1, text="", section_title=title)],
            {
                "format": ext.lstrip("."),
                "ocr_applied": False,
                "ocr_deferred": True,
                "ocr_degraded_reason": str(exc),
            },
        )

    region_dicts = tuple(r.to_dict() for r in res.regions)
    meta: Dict[str, Any] = {
        "format": ext.lstrip("."),
        "ocr_applied": True,
        "ocr_engine": res.engine_name,
        "ocr_language": res.language,
        "ocr_pages": [1],
        "ocr_duration_ms": res.duration_ms,
        "ocr_region_count": len(region_dicts),
    }
    if region_dicts:
        meta["ocr_regions_by_page"] = {"1": list(region_dicts)}
    return (
        mime,
        title,
        [ExtractedPage(page_number=1, text=res.text, section_title=title, regions=region_dicts)],
        meta,
    )


def _extract_pdf(
    path: Path,
    *,
    max_pages: int,
    ocr_engine: Optional[OCREngine] = None,
    ocr_config: Optional[OCRConfig] = None,
    cancellation_signal: Any = None,
) -> Tuple[str, str, List[ExtractedPage], Dict[str, Any]]:
    try:
        from pypdf import PdfReader
    except ImportError as err:
        raise RuntimeError(
            "PDF extraction requires optional `[data]` dependencies (`pypdf`). "
            "Install with: pip install -e '.[data]'"
        ) from err

    reader = PdfReader(str(path))
    total_pages = len(reader.pages)
    if total_pages > max_pages:
        raise ValueError(f"PDF page count ({total_pages}) exceeds maximum allowed ({max_pages})")

    meta_title = ""
    if reader.metadata and getattr(reader.metadata, "title", None):
        meta_title = str(reader.metadata.title).strip()
    title = meta_title or path.stem

    cfg = ocr_config or OCRConfig()
    pages: List[ExtractedPage] = []
    empty_pages = 0
    ocr_pages: List[int] = []
    ocr_regions_by_page: Dict[str, List[Dict[str, Any]]] = {}
    ocr_degraded_reason: Optional[str] = None
    ocr_engine_name: Optional[str] = None

    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").replace("\r\n", "\n").strip()
        regions: Tuple[Dict[str, Any], ...] = ()

        if len(txt) < cfg.min_native_chars:
            empty_pages += 1
            if ocr_engine is not None and ocr_engine.is_available():
                if len(ocr_pages) >= cfg.max_pages:
                    raise OCRLimitExceededError(
                        f"Scanned PDF exceeds OCR max_pages limit ({cfg.max_pages})."
                    )
                try:
                    ocr_res = ocr_engine.extract_pdf_page(
                        path,
                        idx,
                        config=cfg,
                        cancellation_signal=cancellation_signal,
                    )
                    if ocr_res.text:
                        txt = ocr_res.text
                    regions = tuple(r.to_dict() for r in ocr_res.regions)
                    ocr_pages.append(idx)
                    ocr_engine_name = ocr_res.engine_name
                    if regions:
                        ocr_regions_by_page[str(idx)] = list(regions)
                except OCRUnavailableError as exc:
                    ocr_degraded_reason = str(exc)
            elif ocr_engine is not None and ocr_degraded_reason is None:
                ocr_degraded_reason = ocr_engine.unavailable_reason()

        pages.append(ExtractedPage(page_number=idx, text=txt, section_title=f"Page {idx}", regions=regions))

    meta: Dict[str, Any] = {
        "format": "pdf",
        "total_pages": total_pages,
        "low_text_pages": empty_pages,
        "ocr_applied": len(ocr_pages) > 0,
        "ocr_deferred": empty_pages > len(ocr_pages),
    }
    if ocr_pages:
        meta["ocr_pages"] = ocr_pages
        meta["ocr_engine"] = ocr_engine_name or (ocr_engine.name if ocr_engine else "")
        meta["ocr_language"] = cfg.language
    if ocr_regions_by_page:
        meta["ocr_regions_by_page"] = ocr_regions_by_page
    if ocr_degraded_reason:
        meta["ocr_degraded_reason"] = ocr_degraded_reason

    return ("application/pdf", title, pages, meta)


def _extract_docx(path: Path) -> Tuple[str, str, List[ExtractedPage], Dict[str, Any]]:
    try:
        import docx
    except ImportError as err:
        raise RuntimeError(
            "DOCX extraction requires optional `[data]` dependencies (`python-docx`). "
            "Install with: pip install -e '.[data]'"
        ) from err

    doc = docx.Document(str(path))
    parts: List[str] = []
    title = path.stem
    for para in doc.paragraphs:
        t = para.text.strip()
        if t:
            if title == path.stem and para.style and "heading" in (para.style.name or "").lower():
                title = t
            parts.append(t)
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    text = "\n".join(parts)
    return (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        title,
        [ExtractedPage(page_number=1, text=text, section_title=title)],
        {"format": "docx", "paragraphs": len(doc.paragraphs), "tables": len(doc.tables)},
    )


def _extract_csv(path: Path) -> Tuple[str, str, List[ExtractedPage], Dict[str, Any]]:
    lines: List[str] = []
    row_count = 0
    headers: List[str] = []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.reader(f)
        for i, row in enumerate(reader):
            if i == 0:
                headers = [str(c) for c in row]
                lines.append(" | ".join(headers))
                continue
            row_count += 1
            if row_count <= DEFAULT_MAX_TABULAR_TEXT_ROWS:
                lines.append(" | ".join(str(c) for c in row))
    return (
        "text/csv",
        path.stem,
        [ExtractedPage(page_number=1, text="\n".join(lines), section_title=path.name)],
        {"format": "csv", "columns": headers, "row_count": row_count},
    )


def _extract_xlsx(path: Path) -> Tuple[str, str, List[ExtractedPage], Dict[str, Any]]:
    try:
        import openpyxl
    except ImportError as err:
        raise RuntimeError("XLSX extraction requires `openpyxl`.") from err

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    pages: List[ExtractedPage] = []
    sheets_meta: List[str] = []
    try:
        for idx, sheet_name in enumerate(wb.sheetnames, start=1):
            ws = wb[sheet_name]
            sheets_meta.append(sheet_name)
            lines: List[str] = []
            for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                if r_idx > DEFAULT_MAX_TABULAR_TEXT_ROWS:
                    break
                vals = ["" if v is None else str(v) for v in row]
                if any(vals):
                    lines.append(" | ".join(vals))
            pages.append(ExtractedPage(page_number=idx, text="\n".join(lines), section_title=sheet_name))
    finally:
        wb.close()
    return (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        path.stem,
        pages,
        {"format": "xlsx", "sheets": sheets_meta},
    )


def _extract_parquet(path: Path) -> Tuple[str, str, List[ExtractedPage], Dict[str, Any]]:
    try:
        import pyarrow.parquet as pq
    except ImportError as err:
        raise RuntimeError("Parquet extraction requires `pyarrow`.") from err

    table = pq.read_table(str(path))
    cols = list(table.column_names)
    row_count = int(table.num_rows)
    preview_rows = min(row_count, DEFAULT_MAX_TABULAR_TEXT_ROWS)
    lines = [" | ".join(cols)]
    py_dict = table.slice(0, preview_rows).to_pydict()
    for i in range(preview_rows):
        lines.append(" | ".join(str(py_dict[c][i]) for c in cols))
    return (
        "application/x-parquet",
        path.stem,
        [ExtractedPage(page_number=1, text="\n".join(lines), section_title=path.name)],
        {"format": "parquet", "columns": cols, "row_count": row_count},
    )
