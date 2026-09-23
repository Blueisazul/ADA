# type: ignore
"""
Phase 22: Context Engineering module for ADA 0.3.
Provides deterministic, governed, bounded context selection for LLM reasoning.
"""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import List, Optional, Set, Tuple

from ada.core.models import AgentIteration
from ada.core.cancellation import CancellationSignal
from ada.security.policy import PathPolicy


@dataclass
class ContextDocument:
    path: str
    content: str
    score: float
    reasons: List[str] = field(default_factory=list)
    included_chars: int = 0
    original_chars: int = 0
    truncated: bool = False


@dataclass
class ContextBundle:
    documents: List[ContextDocument] = field(default_factory=list)
    execution_evidence: str = ""
    total_chars: int = 0
    files_considered: int = 0
    files_selected: int = 0
    truncated_files: int = 0
    secret_redactions_count: int = 0

    def to_prompt_string(self) -> str:
        """Formats the context bundle as untrusted-tagged XML for the LLM prompt."""
        if not self.documents and not self.execution_evidence:
            return ""

        parts = ["<project_context>"]
        if self.execution_evidence:
            parts.append("  <recent_execution_evidence>")
            parts.append(f"    {self.execution_evidence}")
            parts.append("  </recent_execution_evidence>")

        if self.documents:
            parts.append("  <relevant_files>")
            for doc in self.documents:
                parts.append(f'    <untrusted_file path="{doc.path}" score="{round(doc.score, 2)}">')
                parts.append(f"      {doc.content}")
                parts.append("    </untrusted_file>")
            parts.append("  </relevant_files>")

        parts.append("</project_context>")
        return "\n".join(parts)


@dataclass
class ContextRequest:
    project: Path
    task_prompt: str
    observation: Optional[AgentIteration] = None
    history: List[AgentIteration] = field(default_factory=list)
    target_paths: Optional[List[str]] = None


class ContextBuilder:
    """
    Governed ContextBuilder for ADA 0.3.
    Discovers, ranks, filters, sanitizes, and bounds workspace project files for reasoning context.
    """

    SECRET_FILENAME_PATTERNS = {
        ".env",
        ".env.local",
        ".env.production",
        ".env.development",
        "id_rsa",
        "id_ed25519",
    }
    SECRET_EXTENSIONS = {".pem", ".key", ".pfx", ".p12"}

    # Pattern regexes for redacting inline secrets
    SECRET_INLINE_PATTERNS = [
        re.compile(r"""(?i)\b(api[_-]?key|secret[_-]?key|password|passwd|bearer|private[_-]?key)\b\s*[:=]\s*["']?([A-Za-z0-9_\-\.\/]{8,})["']?"""),
    ]

    IGNORED_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", "node_modules", "dist", "build"}

    def __init__(
        self,
        workspace: Path,
        max_files: int = 5,
        max_file_chars: int = 3000,
        max_context_chars: int = 10000,
        max_evidence_chars: int = 2000,
    ) -> None:
        self.workspace = workspace.resolve()
        self.max_files = max_files
        self.max_file_chars = max_file_chars
        self.max_context_chars = max_context_chars
        self.max_evidence_chars = max_evidence_chars

    def build_context_summary(self, query: str = "") -> str:
        """
        Delegates to ContextEngine to generate a compact, bounded RepoMap summary.
        Acts as a compatibility adapter for StructuredPlanner and legacy callers.
        """
        try:
            from ada.context.engine import ContextEngine
            from ada.context.models import ContextQuery

            engine = ContextEngine()
            c_query = ContextQuery(
                query=query,
                workspace_root=self.workspace,
                max_tokens=1024,
            )
            compact_ctx = engine.build_context(c_query)
            return compact_ctx.repo_map_text
        except Exception:
            return ""

    def build_context(
        self,
        request: ContextRequest,
        cancellation_signal: Optional[CancellationSignal] = None,
    ) -> ContextBundle:
        """Constructs a deterministic, governed ContextBundle for the given request."""
        if cancellation_signal and cancellation_signal.is_cancelled():
            return ContextBundle()

        # Step 1: Discover candidate paths governed by PathPolicy
        candidate_paths = self._discover_candidates(cancellation_signal)

        files_considered = len(candidate_paths)

        # Step 2: Score candidates deterministically
        scored_docs: List[Tuple[float, str, Path, List[str]]] = []
        for rel_path, abs_path in candidate_paths:
            if cancellation_signal and cancellation_signal.is_cancelled():
                return ContextBundle()

            score, reasons = self._score_candidate(rel_path, abs_path, request)
            if score > 0.0:
                scored_docs.append((score, rel_path, abs_path, reasons))

        # Boost test files associated with high-scoring source files
        scored_docs = self._apply_test_pairing_boost(scored_docs)

        # Step 3: Sort deterministically by score DESC, then path ASC
        scored_docs.sort(key=lambda item: (-item[0], item[1]))

        # Step 4: Select top files up to max_files
        selected_docs: List[ContextDocument] = []
        total_chars = 0
        truncated_files = 0
        secret_redactions_total = 0

        for score, rel_path, abs_path, reasons in scored_docs:
            if len(selected_docs) >= self.max_files:
                break
            if cancellation_signal and cancellation_signal.is_cancelled():
                return ContextBundle()

            try:
                raw_content = abs_path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue

            original_chars = len(raw_content)

            # Redact secrets
            clean_content, redaction_count = self._filter_and_redact_secrets(raw_content)
            secret_redactions_total += redaction_count

            # Bounded content check
            truncated = False
            if len(clean_content) > self.max_file_chars:
                clean_content = clean_content[: self.max_file_chars] + "\n... [TRUNCATED_FILE_CONTENT]"
                truncated = True
                truncated_files += 1

            # Bounded total context check
            if total_chars + len(clean_content) > self.max_context_chars:
                allowed_chars = max(0, self.max_context_chars - total_chars)
                if allowed_chars < 100:
                    break
                clean_content = clean_content[:allowed_chars] + "\n... [TRUNCATED_CONTEXT_BUDGET]"
                truncated = True
                truncated_files += 1

            included_chars = len(clean_content)
            total_chars += included_chars

            selected_docs.append(
                ContextDocument(
                    path=rel_path,
                    content=clean_content,
                    score=score,
                    reasons=reasons,
                    included_chars=included_chars,
                    original_chars=original_chars,
                    truncated=truncated,
                )
            )

        # Step 5: Format execution evidence (bounded)
        execution_evidence = self._format_execution_evidence(request)

        return ContextBundle(
            documents=selected_docs,
            execution_evidence=execution_evidence,
            total_chars=total_chars,
            files_considered=files_considered,
            files_selected=len(selected_docs),
            truncated_files=truncated_files,
            secret_redactions_count=secret_redactions_total,
        )

    def _discover_candidates(
        self, cancellation_signal: Optional[CancellationSignal] = None
    ) -> List[Tuple[str, Path]]:
        """Walks workspace and collects relative path & absolute path pairs validated by PathPolicy."""
        candidates: List[Tuple[str, Path]] = []
        workspace_resolved = self.workspace.resolve()

        for root, dirs, files in os.walk(workspace_resolved):
            if cancellation_signal and cancellation_signal.is_cancelled():
                break

            # Filter out ignored directories in-place
            dirs[:] = [d for d in dirs if d not in self.IGNORED_DIRS and not d.startswith(".")]

            for f in sorted(files):
                abs_p = (Path(root) / f).resolve()
                rel_p = str(abs_p.relative_to(workspace_resolved)).replace("\\", "/")

                # PathPolicy validation check
                try:
                    PathPolicy(self.workspace).validate_path(abs_p)
                except Exception:
                    continue

                # Filter secret filenames and extensions
                if f in self.SECRET_FILENAME_PATTERNS or abs_p.suffix.lower() in self.SECRET_EXTENSIONS:
                    continue

                candidates.append((rel_p, abs_p))

        candidates.sort(key=lambda c: c[0])
        return candidates

    def _score_candidate(
        self, rel_path: str, abs_path: Path, request: ContextRequest
    ) -> Tuple[float, List[str]]:
        """Scores candidate document deterministically based on keywords, symbol match, and error evidence."""
        score = 0.1
        reasons = ["base_discovery"]

        rel_lower = rel_path.lower()
        filename_lower = abs_path.name.lower()
        prompt_lower = request.task_prompt.lower()

        # Task prompt keyword matches
        prompt_words = [w for w in re.findall(r"\w+", prompt_lower) if len(w) > 2]
        keyword_hits = [w for w in prompt_words if w in rel_lower or w in filename_lower]
        if keyword_hits:
            score += min(0.4, 0.2 * len(keyword_hits))
            reasons.append(f"prompt_path_match:{','.join(keyword_hits)}")

        # Check explicit target_paths if provided
        if request.target_paths:
            for tp in request.target_paths:
                if tp.replace("\\", "/").lower() == rel_lower:
                    score += 0.5
                    reasons.append("explicit_target_path")
                    break

        # Check execution error/output references
        evidence_text = ""
        if request.observation:
            evidence_text += f"{request.observation.stdout} {request.observation.stderr}"
        for hist in request.history:
            evidence_text += f"{hist.stdout} {hist.stderr}"

        evidence_lower = evidence_text.lower()
        if filename_lower in evidence_lower or rel_lower in evidence_lower:
            score += 0.4
            reasons.append("execution_evidence_reference")

        # Code file bonus
        if abs_path.suffix in {".py", ".json", ".yaml", ".yml", ".md", ".txt"}:
            score += 0.1
            reasons.append("supported_file_type")

        score = min(1.0, score)
        return score, reasons

    def _apply_test_pairing_boost(
        self, scored_docs: List[Tuple[float, str, Path, List[str]]]
    ) -> List[Tuple[float, str, Path, List[str]]]:
        """Boosts test files paired with high-scoring source files (and vice-versa)."""
        high_scorers = {rel_path for score, rel_path, _, _ in scored_docs if score >= 0.3}

        updated: List[Tuple[float, str, Path, List[str]]] = []
        for score, rel_path, abs_path, reasons in scored_docs:
            new_score = score
            new_reasons = list(reasons)

            base_name = abs_path.stem
            if rel_path.startswith("test_") or abs_path.name.startswith("test_"):
                paired_source = base_name.replace("test_", "") + abs_path.suffix
                if any(hs.endswith(paired_source) for hs in high_scorers):
                    new_score += 0.35
                    new_reasons.append("paired_with_high_scoring_source")
            else:
                paired_test = f"test_{base_name}{abs_path.suffix}"
                if any(hs.endswith(paired_test) for hs in high_scorers):
                    new_score += 0.25
                    new_reasons.append("paired_with_high_scoring_test")

            new_score = min(1.0, new_score)
            updated.append((new_score, rel_path, abs_path, new_reasons))

        return updated

    def _filter_and_redact_secrets(self, content: str) -> Tuple[str, int]:
        """Redacts sensitive inline patterns in content."""
        redactions = 0
        cleaned = content
        for pattern in self.SECRET_INLINE_PATTERNS:
            matches = list(pattern.finditer(cleaned))
            if matches:
                redactions += len(matches)
                cleaned = pattern.sub(r'\1="[REDACTED_SECRET]"', cleaned)
        return cleaned, redactions

    def _format_execution_evidence(self, request: ContextRequest) -> str:
        """Formats bounded stdout/stderr from recent iterations."""
        parts = []
        if request.observation:
            obs = request.observation
            if obs.exit_code is not None:
                parts.append(f"Exit code: {obs.exit_code}")
            if obs.stdout and obs.stdout.strip():
                parts.append(f"stdout: {obs.stdout.strip()[:1000]}")
            if obs.stderr and obs.stderr.strip():
                parts.append(f"stderr: {obs.stderr.strip()[:1000]}")

        evidence_str = "\n".join(parts)
        if len(evidence_str) > self.max_evidence_chars:
            evidence_str = evidence_str[: self.max_evidence_chars] + "\n... [TRUNCATED_EVIDENCE]"

        return evidence_str
