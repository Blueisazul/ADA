"""
Optional, Local-First, CPU-First OCR Engine for ADA Data & Knowledge AI (Block 5.4 / AD-22).

Selected engine: Tesseract OCR CLI (Apache-2.0) invoked via stdlib `subprocess.run(shell=False)`
with TSV output for page + region bounding boxes, paired with `pypdfium2` (Apache-2.0/BSD-3-Clause)
and `Pillow` (MIT-CMU) for PDF rasterization.

Security & Offline Guarantees:
- Zero mandatory dependencies in ADA Core; `[ocr]` extra is 100% optional.
- Zero network calls, zero commercial APIs, zero automatic model downloads.
- Strict argv tuple invocation (`shell=False`) and validated language token (`^[a-zA-Z0-9_+]+$`).
- Bounded file size, page count, image pixel count (anti-decompression-bomb), timeout, and cancellation.
- Clean degradation when `tesseract`, `Pillow`, or `pypdfium2` is not installed.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Tuple


SUPPORTED_IMAGE_EXTENSIONS: frozenset[str] = frozenset({
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
    ".bmp",
    ".webp",
})

IMAGE_MIME_TYPES: Dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
}

DEFAULT_OCR_MAX_FILE_BYTES = 25 * 1024 * 1024  # 25 MiB
DEFAULT_OCR_MAX_PAGES = 50
DEFAULT_OCR_MAX_IMAGE_PIXELS = 40_000_000  # ~40 MP
DEFAULT_OCR_DPI = 200
DEFAULT_OCR_TIMEOUT_SECONDS = 30.0
DEFAULT_OCR_MIN_NATIVE_CHARS = 20
DEFAULT_OCR_MAX_REGIONS_PER_PAGE = 500

_SAFE_LANG_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_+]{1,31}$")


class OCRError(RuntimeError):
    """Base error for optional OCR processing."""


class OCRUnavailableError(OCRError):
    """Raised when the OCR binary or optional Python dependencies (`Pillow`/`pypdfium2`) are absent."""


class OCRLimitExceededError(ValueError):
    """Raised fail-closed when file size, page count, or image resolution exceeds configured limits."""


class OCRTimeoutError(OCRError):
    """Raised when an OCR subprocess exceeds `timeout_seconds`."""


class OCRCancelledError(OCRError):
    """Raised when OCR processing is cancelled via `cancellation_signal`."""


def _is_cancelled(signal: Any) -> bool:
    if signal is None:
        return False
    if callable(signal):
        try:
            return bool(signal())
        except Exception:
            return False
    for attr in ("is_cancelled", "cancelled"):
        val = getattr(signal, attr, None)
        if isinstance(val, bool):
            return val
        if callable(val):
            try:
                return bool(val())
            except Exception:
                pass
    is_set = getattr(signal, "is_set", None)
    if callable(is_set):
        try:
            return bool(is_set())
        except Exception:
            pass
    return False


@dataclass(frozen=True)
class OCRRegion:
    """Bounding-box region extracted by OCR on a specific page (pixel coordinates)."""
    text: str
    left: int
    top: int
    width: int
    height: int
    confidence: float
    page_number: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "page_number": self.page_number,
            "text": self.text,
            "bbox": {
                "left": self.left,
                "top": self.top,
                "width": self.width,
                "height": self.height,
            },
            "confidence": round(float(self.confidence), 2),
        }


@dataclass(frozen=True)
class OCRPageResult:
    """Structured OCR output for a single image or PDF page."""
    page_number: int
    text: str
    regions: Tuple[OCRRegion, ...] = ()
    engine_name: str = ""
    language: str = ""
    duration_ms: float = 0.0


@dataclass(frozen=True)
class OCRConfig:
    """Validated configuration and resource limits for local OCR."""
    language: str = "eng"
    psm: int = 3
    dpi: int = DEFAULT_OCR_DPI
    max_pages: int = DEFAULT_OCR_MAX_PAGES
    max_file_bytes: int = DEFAULT_OCR_MAX_FILE_BYTES
    max_image_pixels: int = DEFAULT_OCR_MAX_IMAGE_PIXELS
    timeout_seconds: float = DEFAULT_OCR_TIMEOUT_SECONDS
    min_native_chars: int = DEFAULT_OCR_MIN_NATIVE_CHARS
    max_regions_per_page: int = DEFAULT_OCR_MAX_REGIONS_PER_PAGE

    def __post_init__(self) -> None:
        if not isinstance(self.language, str) or not _SAFE_LANG_RE.match(self.language):
            raise ValueError(
                f"Invalid OCR language '{self.language}'. Must match ^[a-zA-Z][a-zA-Z0-9_+]{{1,31}}$ (e.g., 'eng', 'spa', 'eng+spa')."
            )
        if not isinstance(self.psm, int) or self.psm < 0 or self.psm > 13:
            raise ValueError(f"OCR psm must be an integer between 0 and 13, got {self.psm!r}")
        if not isinstance(self.dpi, int) or self.dpi < 72 or self.dpi > 400:
            raise ValueError(f"OCR dpi must be between 72 and 400, got {self.dpi!r}")
        if self.max_pages < 1:
            raise ValueError(f"max_pages must be >= 1, got {self.max_pages!r}")
        if self.max_file_bytes < 1024:
            raise ValueError(f"max_file_bytes must be >= 1024, got {self.max_file_bytes!r}")
        if self.max_image_pixels < 1000:
            raise ValueError(f"max_image_pixels must be >= 1000, got {self.max_image_pixels!r}")
        if self.timeout_seconds <= 0:
            raise ValueError(f"timeout_seconds must be positive, got {self.timeout_seconds!r}")
        if self.min_native_chars < 0:
            raise ValueError(f"min_native_chars must be >= 0, got {self.min_native_chars!r}")


class OCREngine(ABC):
    """Abstract local OCR engine contract decoupled from `KnowledgeService`."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Stable engine identifier."""

    @abstractmethod
    def is_available(self) -> bool:
        """Returns True if the OCR engine binary/runtime is available locally."""

    @abstractmethod
    def unavailable_reason(self) -> Optional[str]:
        """Returns a human-readable diagnostic when unavailable, or None when available."""

    @abstractmethod
    def extract_image(
        self,
        image_path: Path,
        *,
        config: Optional[OCRConfig] = None,
        page_number: int = 1,
        cancellation_signal: Any = None,
    ) -> OCRPageResult:
        """Runs OCR on a validated local image file."""

    @abstractmethod
    def extract_pdf_page(
        self,
        pdf_path: Path,
        page_number: int,
        *,
        config: Optional[OCRConfig] = None,
        cancellation_signal: Any = None,
    ) -> OCRPageResult:
        """Rasterizes a single 1-indexed PDF page and runs OCR on it."""


class UnavailableOCREngine(OCREngine):
    """Clean fail-closed / graceful-degradation OCR engine when no backend is installed."""

    def __init__(self, reason: str = "No local OCR engine configured or installed.") -> None:
        self._reason = reason

    @property
    def name(self) -> str:
        return "unavailable"

    def is_available(self) -> bool:
        return False

    def unavailable_reason(self) -> Optional[str]:
        return self._reason

    def extract_image(
        self,
        image_path: Path,
        *,
        config: Optional[OCRConfig] = None,
        page_number: int = 1,
        cancellation_signal: Any = None,
    ) -> OCRPageResult:
        raise OCRUnavailableError(self._reason)

    def extract_pdf_page(
        self,
        pdf_path: Path,
        page_number: int,
        *,
        config: Optional[OCRConfig] = None,
        cancellation_signal: Any = None,
    ) -> OCRPageResult:
        raise OCRUnavailableError(self._reason)


def parse_tesseract_tsv(
    tsv_text: str,
    *,
    page_number: int = 1,
    max_regions: int = DEFAULT_OCR_MAX_REGIONS_PER_PAGE,
) -> Tuple[str, Tuple[OCRRegion, ...]]:
    """
    Parses Tesseract TSV output into line-grouped text and `OCRRegion` bounding boxes.
    """
    lines_by_key: Dict[Tuple[int, int, int], List[str]] = {}
    regions: List[OCRRegion] = []

    raw_lines = tsv_text.splitlines()
    if len(raw_lines) <= 1:
        return "", ()

    for row in raw_lines[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        text = cols[11].strip()
        if not text:
            continue
        try:
            block_num = int(cols[2])
            par_num = int(cols[3])
            line_num = int(cols[4])
            left = int(cols[6])
            top = int(cols[7])
            width = int(cols[8])
            height = int(cols[9])
            conf = float(cols[10])
        except ValueError:
            continue

        key = (block_num, par_num, line_num)
        lines_by_key.setdefault(key, []).append(text)
        if len(regions) < max_regions:
            regions.append(
                OCRRegion(
                    text=text,
                    left=left,
                    top=top,
                    width=width,
                    height=height,
                    confidence=conf,
                    page_number=page_number,
                )
            )

    ordered_lines = [" ".join(lines_by_key[k]) for k in sorted(lines_by_key.keys())]
    return "\n".join(ordered_lines).strip(), tuple(regions)


class TesseractOCREngine(OCREngine):
    """
    Local CPU-first Tesseract CLI OCR engine (Apache-2.0).
    Uses stdlib `subprocess.run(..., shell=False)` with TSV output and optional
    `Pillow` + `pypdfium2` for image validation and PDF rasterization.
    """

    def __init__(
        self,
        binary: str = "tesseract",
        *,
        which_fn: Callable[[str], Optional[str]] = shutil.which,
        run_fn: Callable[..., Any] = subprocess.run,
    ) -> None:
        self._binary = binary
        self._which = which_fn
        self._run = run_fn

    @property
    def name(self) -> str:
        return "tesseract"

    def _resolve_binary(self) -> Optional[str]:
        found = self._which(self._binary)
        if found:
            return found
        if sys.platform == "win32" and self._binary == "tesseract":
            default_win = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
            if default_win.is_file():
                return str(default_win)
        return None

    def is_available(self) -> bool:
        return self._resolve_binary() is not None

    def unavailable_reason(self) -> Optional[str]:
        if self._resolve_binary() is None:
            return (
                f"Tesseract OCR binary '{self._binary}' not found in PATH. "
                "Install locally (Ubuntu/WSL2: `sudo apt install tesseract-ocr`; "
                "Windows: Tesseract-OCR installer) to enable optional OCR."
            )
        return None

    def _validate_image_file(self, image_path: Path, cfg: OCRConfig) -> None:
        if not image_path.is_file():
            raise FileNotFoundError(f"OCR image file not found: {image_path}")
        size = image_path.stat().st_size
        if size <= 0:
            raise ValueError(f"OCR image file is empty: {image_path.name}")
        if size > cfg.max_file_bytes:
            raise OCRLimitExceededError(
                f"Image '{image_path.name}' ({size} bytes) exceeds OCR max_file_bytes ({cfg.max_file_bytes})."
            )
        try:
            from PIL import Image
        except ImportError as exc:
            raise OCRUnavailableError(
                "Optional `[ocr]` dependency `Pillow` is required to validate/process images."
            ) from exc

        try:
            with Image.open(image_path) as img:
                w, h = img.size
                if w <= 0 or h <= 0:
                    raise ValueError(f"Invalid image dimensions ({w}x{h}) for {image_path.name}")
                if w * h > cfg.max_image_pixels:
                    raise OCRLimitExceededError(
                        f"Image '{image_path.name}' resolution ({w}x{h} = {w * h} px) exceeds "
                        f"OCR max_image_pixels ({cfg.max_image_pixels})."
                    )
                img.verify()
        except OCRLimitExceededError:
            raise
        except Exception as exc:
            raise ValueError(f"Corrupted or unreadable image '{image_path.name}': {exc}") from exc

    def extract_image(
        self,
        image_path: Path,
        *,
        config: Optional[OCRConfig] = None,
        page_number: int = 1,
        cancellation_signal: Any = None,
    ) -> OCRPageResult:
        cfg = config or OCRConfig()
        if _is_cancelled(cancellation_signal):
            raise OCRCancelledError("OCR execution cancelled before start.")

        bin_path = self._resolve_binary()
        if not bin_path:
            raise OCRUnavailableError(self.unavailable_reason() or "Tesseract binary unavailable.")

        self._validate_image_file(image_path, cfg)

        if _is_cancelled(cancellation_signal):
            raise OCRCancelledError("OCR execution cancelled before invoking engine.")

        cmd = [
            bin_path,
            str(image_path),
            "stdout",
            "-l",
            cfg.language,
            "--psm",
            str(cfg.psm),
            "tsv",
        ]
        start = time.monotonic()
        try:
            proc = self._run(
                cmd,
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=cfg.timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise OCRTimeoutError(
                f"Tesseract OCR timed out after {cfg.timeout_seconds:.1f}s on page {page_number}."
            ) from exc
        except OSError as exc:
            raise OCRUnavailableError(f"Failed executing Tesseract OCR binary: {exc}") from exc

        elapsed_ms = (time.monotonic() - start) * 1000.0
        if proc.returncode != 0:
            err_msg = (proc.stderr or "").strip()[:300]
            raise OCRError(f"Tesseract OCR failed (exit {proc.returncode}): {err_msg}")

        text, regions = parse_tesseract_tsv(
            proc.stdout or "",
            page_number=page_number,
            max_regions=cfg.max_regions_per_page,
        )
        return OCRPageResult(
            page_number=page_number,
            text=text,
            regions=regions,
            engine_name=self.name,
            language=cfg.language,
            duration_ms=round(elapsed_ms, 2),
        )

    def extract_pdf_page(
        self,
        pdf_path: Path,
        page_number: int,
        *,
        config: Optional[OCRConfig] = None,
        cancellation_signal: Any = None,
    ) -> OCRPageResult:
        cfg = config or OCRConfig()
        if _is_cancelled(cancellation_signal):
            raise OCRCancelledError("OCR PDF page extraction cancelled.")
        if page_number < 1:
            raise ValueError(f"page_number must be >= 1, got {page_number}")
        if page_number > cfg.max_pages:
            raise OCRLimitExceededError(
                f"PDF page {page_number} exceeds OCR max_pages ({cfg.max_pages})."
            )

        bin_path = self._resolve_binary()
        if not bin_path:
            raise OCRUnavailableError(self.unavailable_reason() or "Tesseract binary unavailable.")

        if not pdf_path.is_file():
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")
        pdf_size = pdf_path.stat().st_size
        if pdf_size > cfg.max_file_bytes:
            raise OCRLimitExceededError(
                f"PDF '{pdf_path.name}' ({pdf_size} bytes) exceeds OCR max_file_bytes ({cfg.max_file_bytes})."
            )

        try:
            import pypdfium2 as pdfium
        except ImportError as exc:
            raise OCRUnavailableError(
                "Optional `[ocr]` dependency `pypdfium2` is required to rasterize scanned PDFs."
            ) from exc

        scale = cfg.dpi / 72.0
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            if page_number > len(doc):
                raise ValueError(f"PDF page {page_number} out of range (total={len(doc)}).")
            page = doc[page_number - 1]
            try:
                bitmap = page.render(scale=scale)
                pil_img = bitmap.to_pil()
            finally:
                page.close()
        finally:
            doc.close()

        w, h = pil_img.size
        if w * h > cfg.max_image_pixels:
            raise OCRLimitExceededError(
                f"Rendered PDF page {page_number} ({w}x{h} = {w * h} px) exceeds "
                f"OCR max_image_pixels ({cfg.max_image_pixels})."
            )

        with tempfile.TemporaryDirectory(prefix="ada_ocr_") as td:
            img_file = Path(td) / f"page_{page_number}.png"
            pil_img.save(img_file, format="PNG")
            return self.extract_image(
                img_file,
                config=cfg,
                page_number=page_number,
                cancellation_signal=cancellation_signal,
            )


def create_default_ocr_engine() -> OCREngine:
    """Returns `TesseractOCREngine` if available locally, else `UnavailableOCREngine`."""
    eng = TesseractOCREngine()
    if eng.is_available():
        return eng
    return UnavailableOCREngine(reason=eng.unavailable_reason() or "Local OCR engine unavailable.")
