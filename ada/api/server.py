"""
Uvicorn server launcher for ADA Developer Studio (Phase 2.2).
Enforces loopback default (127.0.0.1:8765) and fail-closed token policy
when binding to non-loopback interfaces.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from ada.api.auth import StudioTokenAuthProvider, assert_safe_bind, is_loopback_host
from ada.api.app import create_studio_app
from ada.core.controller import HostController
from ada.core.jobs import JobRunner


def run_studio_server(
    *,
    workspace_path: Optional[Path] = None,
    root_path: Optional[Path] = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: Optional[str] = None,
) -> int:
    try:
        import uvicorn
    except ImportError as err:
        raise RuntimeError(
            "Developer Studio server requires optional dependencies. "
            "Install with: pip install -e '.[studio]'"
        ) from err

    eff_token = (token or os.environ.get("ADA_STUDIO_TOKEN") or "").strip()
    if eff_token:
        auth_provider = StudioTokenAuthProvider.from_single_token(eff_token)
    else:
        auth_provider = StudioTokenAuthProvider(allow_anonymous=is_loopback_host(host))

    assert_safe_bind(host, auth_provider)

    controller = HostController(
        workspace_path=workspace_path,
        root_path=root_path,
    )
    runner = JobRunner(controller)
    app = create_studio_app(
        controller,
        job_runner=runner,
        auth_provider=auth_provider,
    )
    try:
        uvicorn.run(app, host=host, port=port, log_level="info")
    finally:
        runner.shutdown(wait=True)
    return 0
