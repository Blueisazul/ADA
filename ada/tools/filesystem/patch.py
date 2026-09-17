from pathlib import Path

from ada.security.path_policy import resolve_workspace_path
from ada.security.secret_policy import assert_not_secret


def apply_patch(workspace: Path, path: str, content: str, expected_old: str | None = None) -> str:
    target = resolve_workspace_path(workspace, path)
    assert_not_secret(target, operation="patch")
    has_crlf = b"\r\n" in target.read_bytes() if target.exists() else False

    old = target.read_text(encoding="utf-8") if target.exists() else ""
    old_norm = old.replace("\r\n", "\n")

    if expected_old is not None:
        expected_old_norm = expected_old.replace("\r\n", "\n")
        if expected_old_norm not in old_norm:
            raise ValueError(
                "Patch precondition was not found in target file. "
                "The exact string in 'expected_old' does not match the file content. "
                "Re-read the file with read_files and pass a smaller, unique single line as 'expected_old'."
            )
        content_norm = content.replace("\r\n", "\n")
        updated_norm = old_norm.replace(expected_old_norm, content_norm, 1)
    else:
        updated_norm = content.replace("\r\n", "\n")

    updated = updated_norm.replace("\n", "\r\n") if has_crlf else updated_norm
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as stream:
        stream.write(updated)
    return f"Patched {path}"
