from pathlib import Path

from ada.security.path_policy import resolve_workspace_path
from ada.security.secret_policy import assert_not_secret


def write_file(workspace: Path, path: str, content: str) -> str:
    target = resolve_workspace_path(workspace, path)
    assert_not_secret(target, operation="write")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"Wrote {path}"
