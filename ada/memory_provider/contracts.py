"""
ADA Core MemoryProvider Contract (Block 5.2 / AD-20).

Provides a provider-agnostic, workspace-isolated memory boundary for ADA Core.
Strictly separates trusted application metadata/provenance from untrusted retrieved
memory content and never allows retrieved memory to alter policies, permissions,
or execution scope.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from types import MappingProxyType
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple
import uuid


MAX_MEMORY_CONTENT_BYTES = 65_536  # 64 KiB bounded memory record size
MAX_MEMORY_QUERY_TOP_K = 50

_SAFE_SCOPE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:/\\-]{1,128}$")

# Keys that retrieved memory or write metadata must NEVER carry or influence
FORBIDDEN_MEMORY_METADATA_KEYS: frozenset[str] = frozenset({
    "authorized_scope",
    "policy",
    "policy_override",
    "policy_engine",
    "mode",
    "active_mode",
    "capabilities",
    "capability",
    "approval",
    "auto_approve",
    "permissions",
    "system_prompt",
    "role",
    "is_planned_step",
})


class MemoryProviderError(RuntimeError):
    """Base error for MemoryProvider contract failures."""


class MemoryProviderUnavailableError(MemoryProviderError):
    """Raised when a write or required operation is attempted on an unavailable provider."""


class MemoryScopeViolationError(MemoryProviderError):
    """Raised fail-closed when a record violates workspace/project isolation boundaries."""


class MemoryValidationError(ValueError):
    """Raised when memory scope, query, or write payload fails validation."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _freeze_mapping(data: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    if not data:
        return MappingProxyType({})
    return MappingProxyType(dict(data))


def sanitize_memory_metadata(raw: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    """
    Removes forbidden policy/permission/scope keys from memory metadata (fail-closed)
    and returns an immutable mapping.
    """
    if not raw:
        return MappingProxyType({})
    cleaned: Dict[str, Any] = {}
    for k, v in raw.items():
        key_str = str(k).strip()
        if not key_str or key_str.lower() in FORBIDDEN_MEMORY_METADATA_KEYS:
            continue
        cleaned[key_str] = v
    return MappingProxyType(cleaned)


def wrap_untrusted_memory(
    content: str,
    *,
    provider: str,
    record_id: str,
    workspace_id: str,
) -> str:
    """
    Wraps retrieved memory content in explicit `<untrusted_memory_data>` delimiters.
    Escapes any embedded closing/opening marker tags inside `content` to prevent
    tag-breakout prompt injection.
    """
    safe_content = (
        str(content)
        .replace("</untrusted_memory_data>", "&lt;/untrusted_memory_data&gt;")
        .replace("<untrusted_memory_data", "&lt;untrusted_memory_data")
    )
    safe_provider = str(provider).replace('"', "'")
    safe_record = str(record_id).replace('"', "'")
    safe_ws = str(workspace_id).replace('"', "'")
    return (
        f'<untrusted_memory_data provider="{safe_provider}" '
        f'record_id="{safe_record}" workspace_id="{safe_ws}">\n'
        f"{safe_content}\n"
        f"</untrusted_memory_data>"
    )


def _validate_scope_token(field_name: str, value: str, *, required: bool) -> str:
    if not isinstance(value, str):
        raise MemoryValidationError(f"{field_name} must be a string.")
    trimmed = value.strip()
    if not trimmed:
        if required:
            raise MemoryValidationError(f"{field_name} must be a non-empty string.")
        return ""
    if ".." in trimmed or "\x00" in trimmed or "\n" in trimmed or "\r" in trimmed:
        raise MemoryValidationError(f"{field_name} contains forbidden path/control characters.")
    if not _SAFE_SCOPE_TOKEN_RE.match(trimmed):
        raise MemoryValidationError(f"{field_name} '{trimmed}' violates safe identifier format.")
    return trimmed


@dataclass(frozen=True)
class MemoryScope:
    """Workspace and project isolation boundary for all memory operations."""
    workspace_id: str
    project_id: str = ""
    namespace: str = "default"

    def __post_init__(self) -> None:
        ws = _validate_scope_token("workspace_id", self.workspace_id, required=True)
        proj = _validate_scope_token("project_id", self.project_id, required=False)
        ns = _validate_scope_token("namespace", self.namespace, required=True)
        object.__setattr__(self, "workspace_id", ws)
        object.__setattr__(self, "project_id", proj)
        object.__setattr__(self, "namespace", ns)

    @property
    def canonical_key(self) -> str:
        return f"{self.workspace_id}::{self.project_id}::{self.namespace}"

    def matches(self, other: "MemoryScope") -> bool:
        return (
            self.workspace_id == other.workspace_id
            and self.project_id == other.project_id
            and self.namespace == other.namespace
        )


@dataclass(frozen=True)
class MemoryProvenance:
    """Trusted application-level provenance metadata for a retrieved memory record."""
    provider_name: str
    source_id: str
    workspace_id: str
    project_id: str = ""
    retrieved_at: str = field(default_factory=_utc_now_iso)
    trust_level: str = "untrusted"

    def __post_init__(self) -> None:
        if not self.provider_name or not isinstance(self.provider_name, str):
            raise MemoryValidationError("provider_name must be a non-empty string.")
        if self.trust_level != "untrusted":
            # Retrieved memory is ALWAYS untrusted data by invariant
            object.__setattr__(self, "trust_level", "untrusted")


@dataclass(frozen=True)
class MemoryRecord:
    """
    Immutable memory entry separating trusted provenance/scope from untrusted content.
    """
    record_id: str
    content: str
    scope: MemoryScope
    provenance: MemoryProvenance
    tags: Tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    score: Optional[float] = None
    created_at: str = field(default_factory=_utc_now_iso)

    def __post_init__(self) -> None:
        if not self.record_id or not isinstance(self.record_id, str):
            raise MemoryValidationError("record_id must be a non-empty string.")
        if not isinstance(self.content, str):
            raise MemoryValidationError("content must be a string.")
        object.__setattr__(self, "tags", tuple(str(t).strip() for t in self.tags if str(t).strip()))
        object.__setattr__(self, "metadata", sanitize_memory_metadata(self.metadata))

    def to_untrusted_prompt_block(self) -> str:
        return wrap_untrusted_memory(
            self.content,
            provider=self.provenance.provider_name,
            record_id=self.record_id,
            workspace_id=self.scope.workspace_id,
        )


@dataclass(frozen=True)
class MemoryWriteRequest:
    """Validated request to persist a memory entry within a strict workspace scope."""
    content: str
    scope: MemoryScope
    tags: Tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.content, str) or not self.content.strip():
            raise MemoryValidationError("Memory content must be a non-empty string.")
        if len(self.content.encode("utf-8")) > MAX_MEMORY_CONTENT_BYTES:
            raise MemoryValidationError(
                f"Memory content exceeds maximum size of {MAX_MEMORY_CONTENT_BYTES} bytes."
            )
        object.__setattr__(self, "tags", tuple(str(t).strip() for t in self.tags if str(t).strip()))
        object.__setattr__(self, "metadata", sanitize_memory_metadata(self.metadata))


@dataclass(frozen=True)
class MemoryQuery:
    """Validated query request bound to a single workspace/project scope."""
    query: str
    scope: MemoryScope
    top_k: int = 5
    tags: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.query, str) or not self.query.strip():
            raise MemoryValidationError("Memory query must be a non-empty string.")
        if not isinstance(self.top_k, int) or self.top_k < 1 or self.top_k > MAX_MEMORY_QUERY_TOP_K:
            raise MemoryValidationError(f"top_k must be an integer between 1 and {MAX_MEMORY_QUERY_TOP_K}.")
        object.__setattr__(self, "tags", tuple(str(t).strip() for t in self.tags if str(t).strip()))


@dataclass(frozen=True)
class MemoryQueryResult:
    """Structured query result preserving provider availability and untrusted rendering."""
    records: Tuple[MemoryRecord, ...]
    provider_name: str
    available: bool = True
    degraded_reason: Optional[str] = None

    def render_untrusted_context(self) -> str:
        if not self.records:
            return ""
        return "\n\n".join(rec.to_untrusted_prompt_block() for rec in self.records)


def verify_record_scope(record: MemoryRecord, expected_scope: MemoryScope) -> MemoryRecord:
    """
    Fail-closed cross-workspace isolation guard.
    Raises MemoryScopeViolationError if a provider returns a record belonging to
    a different workspace, project, or namespace.
    """
    if not record.scope.matches(expected_scope):
        raise MemoryScopeViolationError(
            f"Cross-workspace memory isolation violation: record '{record.record_id}' "
            f"has scope '{record.scope.canonical_key}', expected '{expected_scope.canonical_key}'."
        )
    if record.provenance.workspace_id != expected_scope.workspace_id:
        raise MemoryScopeViolationError(
            f"Provenance workspace mismatch for record '{record.record_id}': "
            f"'{record.provenance.workspace_id}' != '{expected_scope.workspace_id}'."
        )
    return record


class MemoryProvider(ABC):
    """
    Abstract MemoryProvider contract for ADA Core.
    Decoupled from concrete memory backends (e.g., Evocara in Block 5.3).
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Stable provider identifier."""

    @abstractmethod
    def is_available(self) -> bool:
        """Returns True if the backing provider is reachable and operational."""

    @abstractmethod
    def store(self, request: MemoryWriteRequest) -> MemoryRecord:
        """Persists a validated memory record inside `request.scope`."""

    @abstractmethod
    def retrieve(self, record_id: str, scope: MemoryScope) -> Optional[MemoryRecord]:
        """Retrieves a specific record by ID strictly within `scope`."""

    @abstractmethod
    def query(self, query: MemoryQuery) -> MemoryQueryResult:
        """Queries records strictly within `query.scope`."""

    def close(self) -> None:
        """Releases any provider resources cleanly (idempotent)."""


class UnavailableMemoryProvider(MemoryProvider):
    """
    Clean fail-closed / graceful-degradation default when no memory provider is
    configured or the backing provider is offline.
    """

    def __init__(self, reason: str = "No memory provider configured.", provider_name: str = "unavailable") -> None:
        self._reason = reason
        self._name = provider_name

    @property
    def name(self) -> str:
        return self._name

    def is_available(self) -> bool:
        return False

    def store(self, request: MemoryWriteRequest) -> MemoryRecord:
        raise MemoryProviderUnavailableError(
            f"MemoryProvider '{self._name}' is unavailable: {self._reason}"
        )

    def retrieve(self, record_id: str, scope: MemoryScope) -> Optional[MemoryRecord]:
        return None

    def query(self, query: MemoryQuery) -> MemoryQueryResult:
        return MemoryQueryResult(
            records=(),
            provider_name=self._name,
            available=False,
            degraded_reason=self._reason,
        )


class InMemoryMemoryProvider(MemoryProvider):
    """
    Deterministic, stdlib-only in-memory MemoryProvider reference implementation.
    Strictly enforces MemoryScope cross-workspace isolation and untrusted marking.
    """

    def __init__(self, provider_name: str = "in_memory") -> None:
        self._name = provider_name
        self._buckets: Dict[str, Dict[str, MemoryRecord]] = {}
        self._closed = False

    @property
    def name(self) -> str:
        return self._name

    def is_available(self) -> bool:
        return not self._closed

    def store(self, request: MemoryWriteRequest) -> MemoryRecord:
        if self._closed:
            raise MemoryProviderUnavailableError(f"MemoryProvider '{self._name}' is closed.")
        record_id = f"mem_{uuid.uuid4().hex[:12]}"
        prov = MemoryProvenance(
            provider_name=self._name,
            source_id=record_id,
            workspace_id=request.scope.workspace_id,
            project_id=request.scope.project_id,
        )
        record = MemoryRecord(
            record_id=record_id,
            content=request.content,
            scope=request.scope,
            provenance=prov,
            tags=request.tags,
            metadata=request.metadata,
        )
        self._buckets.setdefault(request.scope.canonical_key, {})[record_id] = record
        return record

    def retrieve(self, record_id: str, scope: MemoryScope) -> Optional[MemoryRecord]:
        if self._closed or not record_id:
            return None
        bucket = self._buckets.get(scope.canonical_key, {})
        rec = bucket.get(record_id)
        if rec is None:
            return None
        return verify_record_scope(rec, scope)

    def query(self, query: MemoryQuery) -> MemoryQueryResult:
        if self._closed:
            return MemoryQueryResult(
                records=(),
                provider_name=self._name,
                available=False,
                degraded_reason="Provider is closed.",
            )
        bucket = self._buckets.get(query.scope.canonical_key, {})
        terms = [t.lower() for t in re.findall(r"[A-Za-z0-9_]+", query.query) if t]
        scored: list[tuple[float, MemoryRecord]] = []
        for rec in bucket.values():
            verify_record_scope(rec, query.scope)
            if query.tags and not set(query.tags).issubset(set(rec.tags)):
                continue
            haystack = rec.content.lower()
            if not terms:
                score = 1.0
            else:
                hits = sum(1 for t in terms if t in haystack)
                if hits == 0:
                    continue
                score = hits / float(len(terms))
            scored.append(
                (
                    score,
                    MemoryRecord(
                        record_id=rec.record_id,
                        content=rec.content,
                        scope=rec.scope,
                        provenance=rec.provenance,
                        tags=rec.tags,
                        metadata=rec.metadata,
                        score=round(score, 4),
                        created_at=rec.created_at,
                    ),
                )
            )
        scored.sort(key=lambda pair: (-pair[0], pair[1].record_id))
        top_records = tuple(rec for _, rec in scored[: query.top_k])
        return MemoryQueryResult(
            records=top_records,
            provider_name=self._name,
            available=True,
        )

    def close(self) -> None:
        self._closed = True
