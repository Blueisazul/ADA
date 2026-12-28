"""
Tests for Phase 2.3 Multi-Hunk `apply_patch` and Unified Diff Preview.
"""

from __future__ import annotations

from pathlib import Path
import pytest

from ada.tools.filesystem.patch import apply_patch, preview_patch


def test_apply_patch_multihunk_and_unified_diff(tmp_path: Path):
    target = tmp_path / "calc.py"
    target.write_text("def add(a, b):\n    return a - b\n\ndef mul(a, b):\n    return a + b\n", encoding="utf-8")

    diff = preview_patch(
        tmp_path,
        "calc.py",
        hunks=[
            {"old": "return a - b", "new": "return a + b"},
            {"old": "def mul(a, b):\n    return a + b", "new": "def mul(a, b):\n    return a * b"},
        ],
    )
    assert "--- a/calc.py" in diff
    assert "+++ b/calc.py" in diff
    assert "-    return a - b" in diff
    assert "+    return a * b" in diff
    # preview_patch must NOT touch disk
    assert "return a - b" in target.read_text(encoding="utf-8")

    res = apply_patch(
        tmp_path,
        "calc.py",
        hunks=[
            {"old": "return a - b", "new": "return a + b"},
            {"old": "def mul(a, b):\n    return a + b", "new": "def mul(a, b):\n    return a * b"},
        ],
    )
    assert res.startswith("Patched calc.py")
    assert "+    return a * b" in res
    updated = target.read_text(encoding="utf-8")
    assert "return a + b" in updated
    assert "return a * b" in updated


def test_apply_patch_multihunk_atomic_rollback_on_missing_hunk(tmp_path: Path):
    target = tmp_path / "mod.py"
    original = "alpha = 1\nbeta = 2\n"
    target.write_text(original, encoding="utf-8")

    with pytest.raises(ValueError, match="hunk #2"):
        apply_patch(
            tmp_path,
            "mod.py",
            hunks=[
                {"old": "alpha = 1", "new": "alpha = 10"},
                {"old": "nonexistent_line", "new": "x"},
            ],
        )
    assert target.read_text(encoding="utf-8") == original


def test_apply_patch_dry_run_does_not_write(tmp_path: Path):
    target = tmp_path / "note.txt"
    target.write_text("v1\n", encoding="utf-8")
    out = apply_patch(tmp_path, "note.txt", content="v2\n", expected_old="v1", dry_run=True)
    assert "Diff preview for note.txt" in out
    assert "+v2" in out
    assert target.read_text(encoding="utf-8") == "v1\n"


def test_apply_patch_blocks_secret_file(tmp_path: Path):
    with pytest.raises(PermissionError):
        apply_patch(tmp_path, ".env", content="API_KEY=123\n")
