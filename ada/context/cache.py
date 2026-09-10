"""
ADA 0.4 ContextEngine MetadataCache.
Provides fast in-memory caching for FileInfo objects based on
(relative_path, mtime_ns, size, extractor_version).
Includes an explicit cache invalidation seam.
"""

from typing import Dict, List, Optional
from ada.context.models import FileInfo


class MetadataCache:
    """
    In-memory metadata cache for extracted file symbols.
    Validates cache entries using mtime_ns and size before returning.
    """

    def __init__(self, extractor_version: str = "1.0") -> None:
        self._cache: Dict[str, FileInfo] = {}
        self.extractor_version = extractor_version
        self.hits: int = 0
        self.misses: int = 0

    def get(self, relative_path: str, mtime_ns: int, size: int) -> Optional[FileInfo]:
        """
        Returns cached FileInfo if metadata matches exactly; otherwise returns None.
        """
        cached = self._cache.get(relative_path)
        if (
            cached is not None
            and cached.mtime_ns == mtime_ns
            and cached.size == size
            and cached.extractor_version == self.extractor_version
        ):
            self.hits += 1
            return cached
        self.misses += 1
        return None

    def put(self, file_info: FileInfo) -> None:
        """
        Caches or updates FileInfo entry.
        """
        file_info.extractor_version = self.extractor_version
        self._cache[file_info.relative_path] = file_info

    def invalidate(self, paths: Optional[List[str]] = None) -> None:
        """
        Purges specified relative paths from cache, or clears entire cache if paths is None.
        """
        if paths is None:
            self._cache.clear()
        else:
            for p in paths:
                self._cache.pop(p, None)

    def size(self) -> int:
        """Returns total cached entries count."""
        return len(self._cache)
