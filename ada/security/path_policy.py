"""
Workspace Path Policy (Security)
Conlines all filesystem path operations within the designated workspace root.
"""

from pathlib import Path


def resolve_workspace(workspace: Path) -> Path:
    return workspace.resolve()


def resolve_workspace_path(root: Path, relative: str) -> Path:
    """
    Safely resolves a path relative to workspace root (or absolute path inside workspace).
    Rejects path traversal, absolute paths outside workspace, and symlinks/junctions resolving outside.
    Raises PermissionError or ValueError if invalid.
    """
    if not relative or not isinstance(relative, str) or not relative.strip():
        raise ValueError("Relative path must be a non-empty string")

    clean_rel = relative.strip()
    target = Path(clean_rel)
    resolved_root = root.resolve()

    if target.is_absolute():
        candidate = target.resolve(strict=False)
    else:
        candidate = (resolved_root / target).resolve(strict=False)

    if candidate != resolved_root and resolved_root not in candidate.parents:
        raise PermissionError(f"Path '{relative}' resolves outside workspace '{root}'")

    current = resolved_root
    try:
        rel_parts = candidate.relative_to(resolved_root).parts[:-1]
        for part in rel_parts:
            current = current / part
            if current.is_symlink():
                raise PermissionError("Symlink traversal is not allowed")
    except ValueError:
        pass

    if candidate.is_symlink():
        symlink_target = candidate.resolve(strict=False)
        if symlink_target != resolved_root and resolved_root not in symlink_target.parents:
            raise PermissionError("Symlink target resolves outside workspace")

    return candidate
