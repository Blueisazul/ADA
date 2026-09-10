"""
ADA 0.4 ContextEngine Package.
Local-first, token-bounded repository context mapping engine.
"""

from ada.context.budgeter import TokenBudgeter
from ada.context.cache import MetadataCache
from ada.context.engine import ContextEngine
from ada.context.extractor import SymbolExtractor
from ada.context.models import (
    CompactContext,
    ContextQuery,
    FileInfo,
    SymbolInfo,
    SymbolKind,
    SymbolRelationship,
)
from ada.context.ranker import AbstractRanker, DeterministicRanker, RankerConfig
from ada.context.scanner import RepoScanner
from ada.context.security import SecurityPolicy

__all__ = [
    "ContextEngine",
    "ContextQuery",
    "CompactContext",
    "SymbolInfo",
    "SymbolKind",
    "SymbolRelationship",
    "FileInfo",
    "SecurityPolicy",
    "RepoScanner",
    "SymbolExtractor",
    "MetadataCache",
    "AbstractRanker",
    "DeterministicRanker",
    "RankerConfig",
    "TokenBudgeter",
]
