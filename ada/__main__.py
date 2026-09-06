"""
ADA Package Entry Point (Phase 12.7)
Allows invoking ADA via `python -m ada <command>`.
"""

import sys
from ada.interface.cli import main

if __name__ == "__main__":
    sys.exit(main())
