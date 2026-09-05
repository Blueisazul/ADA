from pathlib import Path

from ada.security.path_policy import resolve_workspace_path


def list_files(workspace: Path, path: str = "") -> list[str]:
    root = workspace if not path else resolve_workspace_path(workspace, path)
    if not root.is_dir():
        raise NotADirectoryError(path)
    return [item.relative_to(workspace).as_posix() for item in root.rglob("*") if item.is_file() and ".git" not in item.parts]
