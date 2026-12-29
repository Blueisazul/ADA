"""
Comprehensive Unit, Security, and Real-Engine Tests for Optional Local OCR (Block 5.4 / AD-22).

Unit & governance tests run in CI without requiring Tesseract installed.
Real-engine tests (`test_real_tesseract_*`) execute automatically on hosts where
`tesseract` is installed locally (e.g., WSL2 Ubuntu 24.04 with `tesseract-ocr 5.3.4`).
"""

from __future__ import annotations

import builtins
from pathlib import Path
import subprocess
import threading
from typing import Any, List, Optional
import pytest

from ada.knowledge.extractors import extract_document
from ada.knowledge.ocr import (
    OCRCancelledError,
    OCRConfig,
    OCREngine,
    OCRLimitExceededError,
    OCRPageResult,
    OCRRegion,
    OCRTimeoutError,
    OCRUnavailableError,
    TesseractOCREngine,
    UnavailableOCREngine,
    parse_tesseract_tsv,
)
from ada.knowledge.security import KnowledgeSecurityError
from ada.knowledge.service import KnowledgeService


SAMPLE_TSV = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    "5\t1\t1\t1\t1\t1\t10\t20\t60\t18\t96.5\tADA\n"
    "5\t1\t1\t1\t1\t2\t75\t20\t90\t18\t94.0\tOFFLINE\n"
    "5\t1\t1\t1\t2\t1\t10\t50\t80\t18\t92.0\tOCR\n"
)


class _StubOCREngine(OCREngine):
    def __init__(self, page_texts: dict[int, str] | None = None, *, available: bool = True) -> None:
        self._page_texts = page_texts or {1: "ADA OFFLINE OCR EVIDENCE"}
        self._available = available
        self.calls: List[tuple[str, int]] = []

    @property
    def name(self) -> str:
        return "stub_ocr"

    def is_available(self) -> bool:
        return self._available

    def unavailable_reason(self) -> Optional[str]:
        return None if self._available else "Stub OCR engine disabled"

    def extract_image(self, image_path: Path, *, config: Optional[OCRConfig] = None, page_number: int = 1, cancellation_signal: Any = None) -> OCRPageResult:
        if not self._available:
            raise OCRUnavailableError("Stub OCR unavailable")
        self.calls.append(("image", page_number))
        txt = self._page_texts.get(page_number, "")
        regions = (
            (OCRRegion(text=txt, left=12, top=24, width=180, height=22, confidence=95.0, page_number=page_number),)
            if txt
            else ()
        )
        return OCRPageResult(page_number=page_number, text=txt, regions=regions, engine_name=self.name, language=(config or OCRConfig()).language)

    def extract_pdf_page(self, pdf_path: Path, page_number: int, *, config: Optional[OCRConfig] = None, cancellation_signal: Any = None) -> OCRPageResult:
        if not self._available:
            raise OCRUnavailableError("Stub OCR unavailable")
        self.calls.append(("pdf", page_number))
        txt = self._page_texts.get(page_number, "")
        regions = (
            (OCRRegion(text=txt, left=15, top=30, width=210, height=25, confidence=93.5, page_number=page_number),)
            if txt
            else ()
        )
        return OCRPageResult(page_number=page_number, text=txt, regions=regions, engine_name=self.name, language=(config or OCRConfig()).language)


def _create_text_png(path: Path, text: str, *, size: tuple[int, int] = (720, 180)) -> None:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", size, color="white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=42)
    except TypeError:
        font = ImageFont.load_default()
    draw.text((30, 55), text, fill="black", font=font)
    img.save(path, format="PNG")


def _create_scanned_pdf_from_texts(path: Path, page_texts: List[str]) -> None:
    """Builds a real multi-page image-only PDF (zero native text layer) using Pillow."""
    from PIL import Image, ImageDraw, ImageFont

    imgs = []
    for txt in page_texts:
        img = Image.new("RGB", (800, 220), color="white")
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.load_default(size=42)
        except TypeError:
            font = ImageFont.load_default()
        draw.text((30, 70), txt, fill="black", font=font)
        imgs.append(img)
    imgs[0].save(path, format="PDF", save_all=True, append_images=imgs[1:])


def _create_native_text_pdf(path: Path, text: str) -> None:
    """Builds a minimal valid single-page PDF containing a native text layer (no extra deps)."""
    stream = f"BT /F1 18 Tf 50 700 Td ({text}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    path.write_bytes(bytes(out))


# 1. TSV parser + region extraction
def test_tsv_parser_extracts_lines_and_bounding_boxes() -> None:
    text, regions = parse_tesseract_tsv(SAMPLE_TSV, page_number=2)
    assert text == "ADA OFFLINE\nOCR"
    assert len(regions) == 3
    assert regions[0].page_number == 2
    assert regions[0].to_dict()["bbox"] == {"left": 10, "top": 20, "width": 60, "height": 18}


# 2 & 3 & 4 & 14. Image OCR + multi-page scanned PDF + page citations + regions + KnowledgeService pipeline
def test_knowledge_pipeline_image_and_multipage_scanned_pdf_citations_and_regions(tmp_path: Path) -> None:
    img_path = tmp_path / "scan_note.png"
    _create_text_png(img_path, "INVOICE 2026")
    pdf_path = tmp_path / "scanned_two_pages.pdf"
    _create_scanned_pdf_from_texts(pdf_path, ["ALPHA PAGE ONE", "OMEGA PAGE TWO"])

    stub = _StubOCREngine({1: "AlphaUniqueToken on page one", 2: "OmegaUniqueToken on page two"})
    svc = KnowledgeService(tmp_path, use_ollama_if_available=False, ocr_engine=stub)

    img_rec, skipped_img = svc.ingest_file("scan_note.png")
    assert skipped_img is False
    assert img_rec.metadata["ocr_applied"] is True
    assert img_rec.metadata["ocr_engine"] == "stub_ocr"
    assert img_rec.metadata["ocr_region_count"] == 1

    pdf_rec, skipped_pdf = svc.ingest_file("scanned_two_pages.pdf")
    assert skipped_pdf is False
    assert pdf_rec.page_count == 2
    assert pdf_rec.metadata["ocr_applied"] is True
    assert pdf_rec.metadata["ocr_pages"] == [1, 2]

    hits = svc.search("OmegaUniqueToken", top_k=3)
    assert len(hits) == 1
    assert hits[0].citation.page_number == 2
    cit_dict = hits[0].citation.to_dict()
    assert f":p2#" in cit_dict["ref"]
    assert "regions" in cit_dict and len(cit_dict["regions"]) == 1
    assert cit_dict["regions"][0]["bbox"]["left"] == 15


# 5. Native text PDF must NOT invoke OCR unnecessarily
def test_native_text_pdf_skips_ocr_to_avoid_duplication(tmp_path: Path) -> None:
    pdf_path = tmp_path / "native.pdf"
    _create_native_text_pdf(pdf_path, "Native selectable text layer with more than twenty characters.")
    stub = _StubOCREngine({1: "SHOULD NOT BE CALLED"})

    mime, title, pages, meta = extract_document(pdf_path, ocr_engine=stub)
    assert mime == "application/pdf"
    assert "Native selectable text layer" in pages[0].text
    assert meta["ocr_applied"] is False
    assert meta["ocr_deferred"] is False
    assert stub.calls == []


# 6. Blank / unreadable text image
def test_blank_image_returns_empty_text_cleanly(tmp_path: Path) -> None:
    img_path = tmp_path / "blank.png"
    _create_text_png(img_path, "")
    stub = _StubOCREngine({1: ""})
    mime, _title, pages, meta = extract_document(img_path, ocr_engine=stub)
    assert mime == "image/png"
    assert pages[0].text == ""
    assert meta["ocr_applied"] is True
    assert meta["ocr_region_count"] == 0


# 7. Missing OCR engine degrades cleanly without breaking ADA
def test_missing_ocr_engine_degrades_cleanly(tmp_path: Path) -> None:
    img_path = tmp_path / "scan.png"
    _create_text_png(img_path, "HELLO")
    unavail = UnavailableOCREngine("Tesseract not installed")
    svc = KnowledgeService(tmp_path, use_ollama_if_available=False, ocr_engine=unavail)

    rec, _ = svc.ingest_file("scan.png")
    assert rec.metadata["ocr_applied"] is False
    assert rec.metadata["ocr_deferred"] is True
    assert "Tesseract not installed" in rec.metadata["ocr_degraded_reason"]

    with pytest.raises(OCRUnavailableError):
        unavail.extract_image(img_path)


# 8. Missing optional Python dependencies (`Pillow` / `pypdfium2`) fail cleanly with OCRUnavailableError
def test_missing_optional_python_deps_degrade_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    img_path = tmp_path / "doc.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    pdf_path = tmp_path / "doc.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")

    real_import = builtins.__import__

    def _block_deps(name: str, *args: Any, **kwargs: Any):
        if name in {"PIL", "pypdfium2"} or name.startswith("PIL."):
            raise ImportError(f"Simulated missing {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_deps)
    eng = TesseractOCREngine(which_fn=lambda _b: "/usr/bin/tesseract")
    with pytest.raises(OCRUnavailableError, match="Pillow"):
        eng.extract_image(img_path)
    with pytest.raises(OCRUnavailableError, match="pypdfium2"):
        eng.extract_pdf_page(pdf_path, 1)


# 9. Corrupted / invalid image rejected
def test_corrupted_image_rejected(tmp_path: Path) -> None:
    bad_img = tmp_path / "corrupt.png"
    bad_img.write_bytes(b"NOT_A_VALID_PNG_PAYLOAD_12345")
    eng = TesseractOCREngine(which_fn=lambda _b: "/usr/bin/tesseract")
    with pytest.raises(ValueError, match="Corrupted or unreadable image"):
        eng.extract_image(bad_img)


# 10. Size, page count, and resolution limits enforced fail-closed
def test_ocr_limits_size_pages_and_resolution(tmp_path: Path) -> None:
    img_path = tmp_path / "res.png"
    _create_text_png(img_path, "LIMITS", size=(400, 300))  # 120,000 px
    eng = TesseractOCREngine(which_fn=lambda _b: "/usr/bin/tesseract")

    with pytest.raises(OCRLimitExceededError, match="max_image_pixels"):
        eng.extract_image(img_path, config=OCRConfig(max_image_pixels=50_000))

    big_file = tmp_path / "big.png"
    big_file.write_bytes(b"\x89PNG" + b"\x00" * 5000)
    with pytest.raises(OCRLimitExceededError, match="max_file_bytes"):
        eng.extract_image(big_file, config=OCRConfig(max_file_bytes=2048))

    pdf_path = tmp_path / "many.pdf"
    _create_scanned_pdf_from_texts(pdf_path, ["P1", "P2", "P3"])
    stub = _StubOCREngine({1: "P1", 2: "P2", 3: "P3"})
    with pytest.raises(OCRLimitExceededError, match="max_pages"):
        extract_document(pdf_path, ocr_engine=stub, ocr_config=OCRConfig(max_pages=2))


# 11. Timeout and cancellation
def test_ocr_timeout_and_cancellation(tmp_path: Path) -> None:
    img_path = tmp_path / "ok.png"
    _create_text_png(img_path, "TIME")

    def _timeout_run(*args: Any, **kwargs: Any):
        raise subprocess.TimeoutExpired(cmd="tesseract", timeout=0.5)

    eng_to = TesseractOCREngine(which_fn=lambda _b: "/usr/bin/tesseract", run_fn=_timeout_run)
    with pytest.raises(OCRTimeoutError):
        eng_to.extract_image(img_path, config=OCRConfig(timeout_seconds=0.5))

    cancel_ev = threading.Event()
    cancel_ev.set()
    with pytest.raises(OCRCancelledError):
        eng_to.extract_image(img_path, cancellation_signal=cancel_ev)


# 12 & 13. Path traversal / unauthorized paths & unsafe language command injection blocked
def test_ocr_path_policy_and_command_injection_blocked(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "secret.png"
    _create_text_png(outside, "SECRET")

    stub = _StubOCREngine({1: "SECRET"})
    svc = KnowledgeService(ws, use_ollama_if_available=False, ocr_engine=stub)

    with pytest.raises((KnowledgeSecurityError, PermissionError, ValueError)):
        svc.ingest_file("../secret.png")
    assert stub.calls == []

    for bad_lang in ("-c evil=1", "eng; rm -rf /", "eng$(whoami)", "../eng", ""):
        with pytest.raises(ValueError, match="Invalid OCR language"):
            OCRConfig(language=bad_lang)


# 15. Real Tesseract engine E2E (runs locally on WSL2/Linux or Windows when tesseract is installed)
def test_real_tesseract_image_and_multipage_scanned_pdf_offline(tmp_path: Path) -> None:
    engine = TesseractOCREngine()
    if not engine.is_available():
        pytest.skip(engine.unavailable_reason() or "Tesseract binary not installed on this host")

    img_path = tmp_path / "real_scan.png"
    _create_text_png(img_path, "ADA LOCAL OCR 2026")
    pdf_path = tmp_path / "real_scanned_multi.pdf"
    _create_scanned_pdf_from_texts(pdf_path, ["FIRST PAGE ALPHA", "SECOND PAGE OMEGA"])

    svc = KnowledgeService(
        tmp_path,
        use_ollama_if_available=False,
        ocr_engine=engine,
        ocr_config=OCRConfig(language="eng", dpi=200),
    )

    rec_img, _ = svc.ingest_file("real_scan.png")
    assert rec_img.metadata["ocr_applied"] is True
    assert rec_img.metadata["ocr_engine"] == "tesseract"
    assert rec_img.metadata["ocr_region_count"] >= 1
    img_hits = svc.search("LOCAL OCR", top_k=3)
    assert len(img_hits) >= 1
    assert img_hits[0].citation.page_number == 1
    assert len(img_hits[0].citation.regions) >= 1

    rec_pdf, _ = svc.ingest_file("real_scanned_multi.pdf")
    assert rec_pdf.page_count == 2
    assert rec_pdf.metadata["ocr_applied"] is True
    assert rec_pdf.metadata["ocr_pages"] == [1, 2]
    pdf_hits = svc.search("OMEGA", top_k=3)
    assert len(pdf_hits) >= 1
    assert pdf_hits[0].citation.page_number == 2
    assert len(pdf_hits[0].citation.regions) >= 1
