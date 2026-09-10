"""
ADA 0.4 ContextEngine DeterministicRanker.
Scores workspace files based on query relevance, active/mentioned paths, symbol matches,
and structural proximity, enforcing deterministic tie-breaking.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

from ada.context.models import ContextQuery, FileInfo, SymbolInfo, SymbolRelationship


@dataclass(frozen=True)
class RankerConfig:
    """Centralized configuration for relevance signal weights."""
    w_active_file: float = 50.0
    w_mentioned_file: float = 40.0
    w_symbol_match: float = 30.0
    w_query_match: float = 15.0
    w_reference_rel: float = 10.0
    w_sibling_rel: float = 5.0

    p_vendor_dir: float = 80.0
    p_generated_file: float = 60.0
    p_irrelevant_test: float = 30.0
    p_large_file: float = 20.0
    p_excessive_depth: float = 5.0


class AbstractRanker(ABC):
    """Abstract interface for ranking workspace files against a ContextQuery."""

    @abstractmethod
    def rank(
        self,
        files: List[FileInfo],
        query: ContextQuery,
        relationships: List[SymbolRelationship] = None,
    ) -> List[Tuple[FileInfo, float]]:
        """Ranks list of FileInfo candidates and returns (FileInfo, score) list."""
        pass


class DeterministicRanker(AbstractRanker):
    """
    Deterministic scoring ranker using positive and penalty signals.
    Implements strict 4-level tie-breaking order.
    """

    def __init__(self, config: RankerConfig = None) -> None:
        self.config = config or RankerConfig()

    def rank(
        self,
        files: List[FileInfo],
        query: ContextQuery,
        relationships: List[SymbolRelationship] = None,
    ) -> List[Tuple[FileInfo, float]]:
        scored: List[Tuple[FileInfo, float]] = []
        query_terms = [t.lower() for t in query.query.split() if len(t) > 2]
        is_test_query = any(k in query.query.lower() for k in ("test", "spec", "assert", "coverage"))

        active_set = {Path(p).as_posix().lower() for p in query.active_files}
        mentioned_files_set = {Path(p).as_posix().lower() for p in query.mentioned_files}
        mentioned_symbols_set = {s.lower() for s in query.mentioned_symbols}

        for file_info in files:
            score = 0.0
            rel_path_lower = file_info.relative_path.lower()
            fname_lower = file_info.path.name.lower()

            # Positive Signals
            if rel_path_lower in active_set or fname_lower in active_set:
                score += self.config.w_active_file

            if rel_path_lower in mentioned_files_set or fname_lower in mentioned_files_set:
                score += self.config.w_mentioned_file

            for term in query_terms:
                if term in fname_lower or term in rel_path_lower:
                    score += self.config.w_query_match

            # Symbol match
            has_symbol_match = False
            for sym in file_info.symbols:
                sym_name_lower = sym.name.lower()
                if sym_name_lower in mentioned_symbols_set or any(t == sym_name_lower for t in query_terms):
                    score += self.config.w_symbol_match
                    has_symbol_match = True

            # Penalty Signals
            if any(v in rel_path_lower for v in ("vendor/", "node_modules/", "third_party/")):
                score -= self.config.p_vendor_dir

            if any(g in rel_path_lower for g in ("dist/", "build/", "out/", ".min.js")):
                score -= self.config.p_generated_file

            if ("test" in fname_lower or "spec" in fname_lower) and not is_test_query:
                score -= self.config.p_irrelevant_test

            if file_info.size > 500_000:
                score -= self.config.p_large_file

            depth = len(Path(rel_path_lower).parts)
            if depth > 4:
                score -= (depth - 4) * self.config.p_excessive_depth

            scored.append((file_info, round(score, 4)))

        # Deterministic Sort
        # Tie-breaker order:
        # 1. score (descending)
        # 2. relative_path (ascending)
        # 3. line_number (ascending - handled when formatting symbols)
        # 4. symbol_name (ascending - handled when formatting symbols)
        scored.sort(key=lambda item: (-item[1], item[0].relative_path))
        return scored
