from pathlib import Path

from ada.security.path_policy import resolve_workspace_path
from ada.security.secret_policy import is_secret_file


def search(workspace: Path, query: str, path: str = "") -> list[str]:
    root = workspace if not path else resolve_workspace_path(workspace, path)
    matches: list[str] = []
    for file in root.rglob("*"):
        if not file.is_file() or ".git" in file.parts or is_secret_file(file):
            continue
        try:
            for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
                if query.lower() in line.lower():
                    matches.append(f"{file.relative_to(workspace)}:{number}:{line[:300]}")
        except UnicodeDecodeError:
            continue
    return matches[:200]
