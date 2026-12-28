"""
ADA 0.4 Canonical CLI Package (Phase 1.2-A).
Exports the HostController-based CLI as the primary entrypoint (`main`, `build_parser`),
while keeping legacy service CLI accessible via `ada.cli.main` (deprecated).
"""

from ada.cli.host_cli import build_parser, main

__all__ = ["build_parser", "main"]
