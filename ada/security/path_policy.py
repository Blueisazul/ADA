from pathlib import Path


def resolve_workspace(root: Path) -> Path:
    root = root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_workspace_path(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve(strict=False)
    if candidate == root or root not in candidate.parents:
        raise PermissionError("Path is outside the ADA workspace")
    current = root
    for part in candidate.relative_to(root).parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise PermissionError("Symlink traversal is not allowed")
    return candidate
