from pathlib import Path

from ada.security.path_policy import resolve_workspace_path


def apply_patch(workspace: Path, path: str, content: str, expected_old: str | None = None) -> str:
    target = resolve_workspace_path(workspace, path)
    old = target.read_text(encoding="utf-8") if target.exists() else ""
    if expected_old is not None and expected_old not in old:
        raise ValueError("Patch precondition was not found")
    updated = old.replace(expected_old, content, 1) if expected_old is not None else content
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(updated, encoding="utf-8")
    return f"Patched {path}"
