from pathlib import Path

from ada.security.path_policy import resolve_workspace_path
from ada.security.secret_policy import assert_not_secret


def read_files(workspace: Path, paths: list[str], max_chars: int = 100_000) -> str:
    chunks: list[str] = []
    for relative in paths:
        path = resolve_workspace_path(workspace, relative)
        assert_not_secret(path, operation="read")
        if not path.is_file():
            raise FileNotFoundError(relative)
        chunks.append(f"--- {relative} ---\n{path.read_text(encoding='utf-8')[:max_chars]}")
    return "\n".join(chunks)
