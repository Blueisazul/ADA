"""
Optional local EmbeddingProvider abstraction for ADA Data & Knowledge AI (Phase 4.1).
Prefers local Ollama when available AND the requested model is already installed locally
(never auto-downloads models); degrades cleanly to pure FTS5 BM25 otherwise.
"""

from __future__ import annotations

import json
import math
import struct
from typing import List, Optional, Protocol, Sequence, runtime_checkable
from urllib.error import URLError
from urllib.request import Request, urlopen


@runtime_checkable
class EmbeddingProvider(Protocol):
    model_id: str

    def is_available(self) -> bool:
        ...

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        ...


class OllamaEmbeddingProvider:
    """
    Local Ollama embedding adapter (`/api/embed`).
    Checks `/api/tags` before embedding so it NEVER triggers an automatic model download.
    """

    def __init__(
        self,
        model: str = "nomic-embed-text",
        base_url: str = "http://127.0.0.1:11434",
        timeout_seconds: float = 5.0,
    ) -> None:
        self.model = model
        self.model_id = f"ollama:{model}"
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def is_available(self) -> bool:
        try:
            req = Request(f"{self.base_url}/api/tags", method="GET")
            with urlopen(req, timeout=min(self.timeout_seconds, 2.0)) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            models = data.get("models") or []
            for m in models:
                name = str(m.get("name", "")).strip()
                if name == self.model or name.startswith(f"{self.model}:"):
                    return True
            return False
        except Exception:
            return False

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        if not texts:
            return []
        payload = json.dumps({"model": self.model, "input": list(texts)}).encode("utf-8")
        req = Request(
            f"{self.base_url}/api/embed",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=self.timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except (URLError, TimeoutError, OSError) as err:
            raise RuntimeError(f"Ollama embedding request failed: {err}") from err
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list):
            raise RuntimeError("Ollama /api/embed returned unexpected payload")
        return [[float(x) for x in vec] for vec in embeddings]


def pack_vector(vec: Sequence[float]) -> bytes:
    """Packs a float vector into compact little-endian float32 bytes."""
    return struct.pack(f"<{len(vec)}f", *[float(x) for x in vec])


def unpack_vector(blob: bytes, dim: int) -> List[float]:
    if not blob or dim <= 0:
        return []
    return list(struct.unpack(f"<{dim}f", blob))


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)
