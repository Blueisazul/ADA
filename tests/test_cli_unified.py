"""
Phase 1.2-A — Unified ADA 0.4 CLI Tests.
Verifies ada.cli resolves to the canonical HostController CLI (no shadowing),
python -m ada --help and python -m ada.cli --help work, and E2E flags operate cleanly.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import ada.cli
from ada.cli import host_cli


def test_ada_cli_exports_canonical_host_cli() -> None:
    assert ada.cli.main is host_cli.main
    assert ada.cli.build_parser is host_cli.build_parser
    parser = ada.cli.build_parser()
    help_text = parser.format_help()
    assert "--workspace" in help_text
    assert "--mode" in help_text
    assert "--list-sessions" in help_text
    assert "--check-connection" in help_text


def test_python_m_ada_and_ada_cli_help_subprocesses() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    for mod in ("ada", "ada.cli"):
        proc = subprocess.run(
            [sys.executable, "-m", mod, "--help"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, f"{mod} --help failed: {proc.stderr}"
        assert "ADA 0.4" in proc.stdout
        assert "--workspace" in proc.stdout
        assert "--list-sessions" in proc.stdout


def test_cli_list_sessions_e2e_offline(tmp_path: Path, capsys) -> None:
    from ada.sessions.models import Session
    from ada.sessions.sqlite import SQLiteSessionStore

    ws = tmp_path / "ws"
    ws.mkdir()
    store = SQLiteSessionStore(ws / ".ada" / "sessions.sqlite3")
    store.save(Session(session_id="sess_cli_test_1", messages=[], workspace_path=str(ws)))

    rc = ada.cli.main(["--workspace", str(ws), "--list-sessions"])
    captured = capsys.readouterr()
    assert rc == 0
    assert "sess_cli_test_1" in captured.out
