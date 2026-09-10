"""
ADA 0.4 ContextEngine Data Models.
Pure Data Transfer Objects (DTOs) representing symbols, workspace files,
queries, context boundaries, and compact context objects.
"""

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import List, Optional


class SymbolKind(str, Enum):
    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"
    ASYNC_FUNCTION = "async_function"
    EXPORT = "export"
    HEADING = "heading"


@dataclass(frozen=True)
class SymbolInfo:
    """Represents a single extracted code symbol."""
    name: str
    kind: SymbolKind
    line_number: int
    signature: str = ""
    parent_symbol: Optional[str] = None
    docstring_summary: str = ""


@dataclass(frozen=True)
class SymbolRelationship:
    """Represents a structural relationship between symbols or files."""
    source_path: str
    target_path: str
    relationship_type: str  # "imports" | "calls" | "inherits" | "sibling"


@dataclass
class FileInfo:
    """Represents metadata and extracted symbols for a single workspace file."""
    path: Path
    relative_path: str
    mtime_ns: int
    size: int
    language: str
    symbols: List[SymbolInfo] = field(default_factory=list)
    extractor_version: str = "1.0"
    file_hash: Optional[str] = None  # Optional / Deferred calculation


@dataclass(frozen=True)
class ContextQuery:
    """Input query payload for context generation."""
    query: str
    workspace_root: Path
    active_files: List[str] = field(default_factory=list)
    mentioned_files: List[str] = field(default_factory=list)
    mentioned_symbols: List[str] = field(default_factory=list)
    max_tokens: int = 1024
    mode: str = "direct"  # "direct" | "orchestrated"
    previous_context: Optional[str] = None


@dataclass(frozen=True)
class CompactContext:
    """Immutable Context DTO returned by ContextEngine."""
    project_summary: str
    repo_map_text: str
    selected_files: List[str]
    selected_symbols: List[SymbolInfo]
    relationships: List[SymbolRelationship]
    estimated_tokens: int
    truncated: bool
    scan_truncated: bool = False
    files_discovered: int = 0
