"""
Security & confinement boundary for ADA Data & Knowledge AI (Phase 4).
Enforces PathPolicy workspace confinement, external symlink rejection,
secret file blocking, and file-size ceilings.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from ada.security.policy import PathPolicy, PathTraversalError, WorkspaceViolationError

SENSITIVE_FILENAMES = frozenset({
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "id_rsa",
    "id_rsa.pub",
    "id_ed25519",
    "credentials.json",
    "secrets.json",
    "service_account.json",
})
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".secret")
DEFAULT_MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MB ceiling


class KnowledgeSecurityError(PermissionError):
    """Raised when a knowledge or analytics operation violates security policy."""


def is_sensitive_knowledge_path(path: Path) -> bool:
    name = path.name.lower()
    if name in SENSITIVE_FILENAMES or name.startswith(".env."):
        return True
    if any(name.endswith(suf) for suf in SENSITIVE_SUFFIXES):
        return True
    if ".git" in {p.lower() for p in path.parts}:
        return True
    return False


def validate_knowledge_path(
    workspace_root: Path,
    target_path: Union[str, Path],
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    must_exist: bool = True,
) -> Path:
    """
    Confines `target_path` strictly inside `workspace_root`, blocks traversal,
    external symlinks, secret files, and oversized files.
    """
    root = Path(workspace_root).resolve()
    policy = PathPolicy(root)
    try:
        resolved = policy.validate_path(target_path)
    except (PathTraversalError, WorkspaceViolationError) as err:
        raise KnowledgeSecurityError(str(err)) from err

    raw_candidate = Path(target_path)
    if not raw_candidate.is_absolute():
        raw_candidate = root / raw_candidate
    if raw_candidate.is_symlink():
        try:
            sym_target = raw_candidate.resolve()
            sym_target.relative_to(root)
        except Exception as err:
            raise KnowledgeSecurityError(f"Symlink '{target_path}' escapes workspace boundary") from err

    if is_sensitive_knowledge_path(resolved):
        raise KnowledgeSecurityError(f"Access to sensitive file '{resolved.name}' is blocked by policy")

    if must_exist:
        if not resolved.exists() or not resolved.is_file():
            raise FileNotFoundError(f"File not found inside workspace: {target_path}")
        size = resolved.stat().st_size
        if size > max_file_bytes:
            raise KnowledgeSecurityError(
                f"File '{resolved.name}' ({size} bytes) exceeds maximum allowed size ({max_file_bytes} bytes)"
            )
    return resolved
