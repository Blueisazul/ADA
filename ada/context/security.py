"""
ADA 0.4 ContextEngine Security Policy.
Enforces workspace confinement, symlink protection, file size ceilings,
and exclusion of sensitive/secret files, vendor directories, and binary artifacts.
"""

from pathlib import Path
from typing import Set


class SecurityPolicy:
    """
    Workspace confinement and path exclusion policy for RepoScanner.
    Guarantees ContextEngine never accesses files outside workspace_root or reads secrets.
    """

    DEFAULT_IGNORED_DIRS: Set[str] = {
        ".git",
        ".ada",
        "__pycache__",
        "node_modules",
        "dist",
        "build",
        "coverage",
        ".venv",
        "venv",
        "env",
        ".pytest_cache",
        ".idea",
        ".vscode",
        "scratch",
    }

    DEFAULT_IGNORED_EXTENSIONS: Set[str] = {
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".svg",
        ".pdf", ".zip", ".tar", ".gz", ".7z", ".rar",
        ".pyc", ".pyo", ".pyd", ".so", ".dll", ".dylib", ".exe", ".bin",
        ".lock", ".db", ".sqlite", ".sqlite3",
        ".woff", ".woff2", ".ttf", ".eot",
        ".mp3", ".mp4", ".wav", ".avi",
    }

    DEFAULT_IGNORED_FILENAMES: Set[str] = {
        ".env",
        "id_rsa",
        "id_rsa.pub",
        "credentials.json",
        "secrets.json",
        "service_account.json",
    }

    DEFAULT_IGNORED_PREFIXES: Set[str] = {
        ".env.",
    }

    MAX_FILE_SIZE_BYTES: int = 1_048_576  # 1 MB Ceiling

    def __init__(
        self,
        ignored_dirs: Set[str] = None,
        ignored_extensions: Set[str] = None,
        ignored_filenames: Set[str] = None,
        max_file_size: int = MAX_FILE_SIZE_BYTES,
    ) -> None:
        self.ignored_dirs = ignored_dirs if ignored_dirs is not None else set(self.DEFAULT_IGNORED_DIRS)
        self.ignored_extensions = ignored_extensions if ignored_extensions is not None else set(self.DEFAULT_IGNORED_EXTENSIONS)
        self.ignored_filenames = ignored_filenames if ignored_filenames is not None else set(self.DEFAULT_IGNORED_FILENAMES)
        self.max_file_size = max_file_size

    def is_workspace_confined(self, path: Path, workspace_root: Path) -> bool:
        """
        Verifies that path resolves strictly inside workspace_root.
        Rejects external symlinks.
        """
        try:
            resolved_root = workspace_root.resolve()
            resolved_path = path.resolve()
            return resolved_path == resolved_root or resolved_root in resolved_path.parents
        except (ValueError, RuntimeError, OSError):
            return False

    def is_ignored(self, path: Path, relative_path_str: str) -> bool:
        """
        Returns True if path should be ignored due to directory, extension,
        filename pattern, secret protection, or file size.
        """
        # Check directory parts
        parts = Path(relative_path_str).parts
        for part in parts:
            if part in self.ignored_dirs:
                return True

        # Check filename
        filename = path.name.lower()
        if filename in self.ignored_filenames:
            return True

        for prefix in self.DEFAULT_IGNORED_PREFIXES:
            if filename.startswith(prefix):
                return True

        # Check secrets / key patterns
        if filename.endswith(".pem") or filename.endswith(".key") or "secret" in filename:
            return True

        # Check file extension
        ext = path.suffix.lower()
        if ext in self.ignored_extensions:
            return True

        # Check file size if file exists
        try:
            if path.is_file() and path.stat().st_size > self.max_file_size:
                return True
        except OSError:
            return True

        return False
