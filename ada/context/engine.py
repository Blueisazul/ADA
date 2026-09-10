"""
ADA 0.4 ContextEngine Facade.
Coordinates RepoScanner, SymbolExtractor, MetadataCache, DeterministicRanker, and TokenBudgeter
to generate a compact, deterministic RepoMap context DTO.
"""

from typing import List, Optional

from ada.context.budgeter import TokenBudgeter
from ada.context.cache import MetadataCache
from ada.context.extractor import SymbolExtractor
from ada.context.models import CompactContext, ContextQuery, FileInfo
from ada.context.ranker import AbstractRanker, DeterministicRanker
from ada.context.scanner import RepoScanner
from ada.context.security import SecurityPolicy


class ContextEngine:
    """
    Primary ContextEngine entry point.
    Decoupled from execution, CLI, Runtime, and LLM reasoning loops.
    """

    def __init__(
        self,
        scanner: Optional[RepoScanner] = None,
        extractor: Optional[SymbolExtractor] = None,
        cache: Optional[MetadataCache] = None,
        ranker: Optional[AbstractRanker] = None,
        budgeter: Optional[TokenBudgeter] = None,
        security_policy: Optional[SecurityPolicy] = None,
    ) -> None:
        self.security_policy = security_policy or SecurityPolicy()
        self.scanner = scanner or RepoScanner(security_policy=self.security_policy)
        self.extractor = extractor or SymbolExtractor()
        self.cache = cache or MetadataCache(extractor_version=self.extractor.EXTRACTOR_VERSION)
        self.ranker = ranker or DeterministicRanker()
        self.budgeter = budgeter or TokenBudgeter()

    def build_context(self, query: ContextQuery) -> CompactContext:
        """
        Executes scanner, extractor, ranker, and budgeter pipeline to build CompactContext.
        """
        discovered_files, scan_truncated, total_discovered = self.scanner.scan(query.workspace_root)

        if not discovered_files:
            return CompactContext(
                project_summary="Workspace contains no scanned code files.",
                repo_map_text="=== PROJECT REPO MAP (EMPTY) ===",
                selected_files=[],
                selected_symbols=[],
                relationships=[],
                estimated_tokens=0,
                truncated=False,
                scan_truncated=scan_truncated,
                files_discovered=total_discovered,
            )

        processed_files: List[FileInfo] = []
        for file_info in discovered_files:
            cached = self.cache.get(file_info.relative_path, file_info.mtime_ns, file_info.size)
            if cached is not None:
                processed_files.append(cached)
            else:
                symbols = self.extractor.extract_symbols(file_info)
                file_info.symbols = symbols
                self.cache.put(file_info)
                processed_files.append(file_info)

        ranked = self.ranker.rank(processed_files, query)

        (
            repo_map_text,
            selected_files,
            selected_symbols,
            relationships,
            estimated_tokens,
            truncated,
        ) = self.budgeter.format_and_truncate(ranked, max_tokens=query.max_tokens)

        project_summary = (
            f"Scanned {len(discovered_files)} workspace files. "
            f"RepoMap generated with {len(selected_files)} selected files and {len(selected_symbols)} symbols."
        )

        return CompactContext(
            project_summary=project_summary,
            repo_map_text=repo_map_text,
            selected_files=selected_files,
            selected_symbols=selected_symbols,
            relationships=relationships,
            estimated_tokens=estimated_tokens,
            truncated=truncated,
            scan_truncated=scan_truncated,
            files_discovered=total_discovered,
        )

    def invalidate(self, paths: Optional[List[str]] = None) -> None:
        """
        Conceptual invalidation seam for purging cached metadata.
        """
        self.cache.invalidate(paths)
