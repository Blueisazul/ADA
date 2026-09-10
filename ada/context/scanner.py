"""
ADA 0.4 ContextEngine RepoScanner.
Discovers code files across the workspace while respecting security policies
and enforcing the MAX_DISCOVERED_FILES ceiling (10,000 files).
"""

import os
from pathlib import Path
from typing import List, Tuple

from ada.context.models import FileInfo
from ada.context.security import SecurityPolicy


class RepoScanner:
    """
    Scans the workspace directory tree, enforcing confinement, security exclusions,
    and a discovery limit ceiling.
    """

    MAX_DISCOVERED_FILES: int = 10_000

    def __init__(self, security_policy: SecurityPolicy = None) -> None:
        self.policy = security_policy or SecurityPolicy()

    def scan(self, workspace_root: Path) -> Tuple[List[FileInfo], bool, int]:
        """
        Scans workspace_root and returns (discovered_files, scan_truncated, total_discovered_count).
        """
        root = Path(workspace_root).resolve()
        if not root.exists() or not root.is_dir():
            return [], False, 0

        discovered: List[FileInfo] = []
        scan_truncated = False
        total_count = 0

        for current_dir, dirs, files in os.walk(root, topdown=True, followlinks=False):
            # Filter directories top-down to prevent descending into ignored folders
            dirs[:] = [
                d for d in dirs
                if not self.policy.is_ignored(Path(current_dir) / d, os.path.relpath(Path(current_dir) / d, root))
            ]

            # Sort dirs and files deterministically
            dirs.sort()
            files.sort()

            for fname in files:
                full_path = Path(current_dir) / fname
                try:
                    rel_path = os.path.relpath(full_path, root)
                    rel_path_str = Path(rel_path).as_posix()
                except ValueError:
                    continue

                if not self.policy.is_workspace_confined(full_path, root):
                    continue

                if self.policy.is_ignored(full_path, rel_path_str):
                    continue

                total_count += 1
                if total_count > self.MAX_DISCOVERED_FILES:
                    scan_truncated = True
                    break

                try:
                    st = full_path.stat()
                    lang = self._detect_language(full_path)
                    file_info = FileInfo(
                        path=full_path,
                        relative_path=rel_path_str,
                        mtime_ns=st.st_mtime_ns,
                        size=st.st_size,
                        language=lang,
                    )
                    discovered.append(file_info)
                except (OSError, ValueError):
                    continue

            if scan_truncated:
                break

        return discovered, scan_truncated, len(discovered)

    @staticmethod
    def _detect_language(path: Path) -> str:
        suffix = path.suffix.lower()
        mapping = {
            ".py": "python",
            ".js": "javascript",
            ".jsx": "javascript",
            ".ts": "typescript",
            ".tsx": "typescript",
            ".md": "markdown",
            ".json": "json",
            ".yaml": "yaml",
            ".yml": "yaml",
            ".toml": "toml",
            ".sh": "bash",
            ".ps1": "powershell",
            ".html": "html",
            ".css": "css",
        }
        return mapping.get(suffix, "text")
