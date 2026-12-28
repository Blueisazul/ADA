import difflib
from pathlib import Path
from typing import Any, Mapping, Sequence

from ada.security.path_policy import resolve_workspace_path
from ada.security.secret_policy import assert_not_secret


def _compute_patched_content(
    old_norm: str,
    *,
    content: str | None = None,
    expected_old: str | None = None,
    hunks: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    if hunks is not None:
        if not isinstance(hunks, (list, tuple)) or len(hunks) == 0:
            raise ValueError("Patch 'hunks' must be a non-empty list of {'old', 'new'} objects.")
        updated_norm = old_norm
        for idx, hunk in enumerate(hunks, start=1):
            if not isinstance(hunk, Mapping) or "old" not in hunk or "new" not in hunk:
                raise ValueError(f"Patch hunk #{idx} must contain 'old' and 'new' string fields.")
            old_part = str(hunk["old"]).replace("\r\n", "\n")
            new_part = str(hunk["new"]).replace("\r\n", "\n")
            if not old_part:
                raise ValueError(f"Patch hunk #{idx} 'old' text cannot be empty.")
            if old_part not in updated_norm:
                raise ValueError(
                    f"Patch hunk #{idx} precondition was not found in target file. "
                    "Re-read the file with read_files and supply exact matching text."
                )
            updated_norm = updated_norm.replace(old_part, new_part, 1)
        return updated_norm

    if content is None:
        raise ValueError("apply_patch requires either 'content' or 'hunks'.")

    if expected_old is not None:
        expected_old_norm = expected_old.replace("\r\n", "\n")
        if expected_old_norm not in old_norm:
            raise ValueError(
                "Patch precondition was not found in target file. "
                "The exact string in 'expected_old' does not match the file content. "
                "Re-read the file with read_files and pass a smaller, unique single line as 'expected_old'."
            )
        content_norm = content.replace("\r\n", "\n")
        return old_norm.replace(expected_old_norm, content_norm, 1)

    return content.replace("\r\n", "\n")


def preview_patch(
    workspace: Path,
    path: str,
    content: str | None = None,
    expected_old: str | None = None,
    hunks: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """Computes a unified diff preview for a proposed patch without modifying disk."""
    target = resolve_workspace_path(workspace, path)
    assert_not_secret(target, operation="patch")
    old = target.read_text(encoding="utf-8") if target.exists() else ""
    old_norm = old.replace("\r\n", "\n")
    updated_norm = _compute_patched_content(
        old_norm,
        content=content,
        expected_old=expected_old,
        hunks=hunks,
    )
    diff_lines = list(
        difflib.unified_diff(
            old_norm.splitlines(keepends=True),
            updated_norm.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=3,
        )
    )
    return "".join(diff_lines)


def apply_patch(
    workspace: Path,
    path: str,
    content: str | None = None,
    expected_old: str | None = None,
    hunks: Sequence[Mapping[str, Any]] | None = None,
    dry_run: bool = False,
) -> str:
    target = resolve_workspace_path(workspace, path)
    assert_not_secret(target, operation="patch")
    has_crlf = b"\r\n" in target.read_bytes() if target.exists() else False

    old = target.read_text(encoding="utf-8") if target.exists() else ""
    old_norm = old.replace("\r\n", "\n")
    updated_norm = _compute_patched_content(
        old_norm,
        content=content,
        expected_old=expected_old,
        hunks=hunks,
    )

    diff_text = "".join(
        difflib.unified_diff(
            old_norm.splitlines(keepends=True),
            updated_norm.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=3,
        )
    )

    if dry_run:
        return f"Diff preview for {path}\n{diff_text}" if diff_text else f"No changes for {path}"

    updated = updated_norm.replace("\n", "\r\n") if has_crlf else updated_norm
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as stream:
        stream.write(updated)
    return f"Patched {path}\n{diff_text}" if diff_text else f"Patched {path}"
