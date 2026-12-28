"""
Compatibility shim for direct execution (`python ada/cli.py`).
Canonical implementation lives in `ada.cli.host_cli` (exposed as `ada.cli:main`).
"""
import sys
from ada.cli.host_cli import build_parser, main

__all__ = ["build_parser", "main"]

if __name__ == "__main__":
    sys.exit(main())
