"""
Tests for Phase 2.4 & AD-08 Web Studio Design System, Accessibility (WCAG 2.2 AA),
Security Hardening, and Functional End-to-End API Integration.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import time

from ada.models.base import ToolCall
from tests.test_api_http_sse import _LiveStudioServer, _ScriptedStudioModel


def test_web_studio_design_tokens_zero_cdn_and_strict_csp(tmp_path: Path):
    with _LiveStudioServer(tmp_path, _ScriptedStudioModel([])) as srv:
        code, headers, html = srv.request("GET", "/")
        assert code == 200
        assert "ADA Developer Studio" in html
        assert "/assets/tokens.css" in html
        assert "/assets/studio.css" in html
        assert "/assets/studio.js" in html

        # Strictly offline: zero external CDN / remote font / script URLs
        assert "http://" not in html
        assert "https://" not in html
        assert "fonts.googleapis.com" not in html

        # Strict security headers
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in headers["content-security-policy"]
        assert "script-src 'self'" in headers["content-security-policy"]

        # Tokens stylesheet verification (AD-DESING aligned)
        c_tok, _, tokens_css = srv.request("GET", "/assets/tokens.css")
        assert c_tok == 200
        assert '"Inter"' in tokens_css
        assert "--color-surface-panel:" in tokens_css
        assert "--color-text-primary:" in tokens_css
        assert "--color-focus-ring:" in tokens_css
        assert '[data-theme="dark"]' in tokens_css
        assert "prefers-reduced-motion: reduce" in tokens_css
        assert "http://" not in tokens_css and "https://" not in tokens_css

        # Component stylesheet strictly uses semantic tokens (zero raw hex values)
        c_css, _, studio_css = srv.request("GET", "/assets/studio.css")
        assert c_css == 200
        assert re.search(r"#[0-9a-fA-F]{3,8}\b", studio_css) is None, "studio.css must use semantic tokens, not raw hex"
        for required_state in (
            ":focus-visible",
            ":hover",
            ":active",
            ":disabled",
            '[aria-busy="true"]',
            '[aria-invalid="true"]',
            "@media (max-width: 1119px)",
            "@media (max-width: 767px)",
        ):
            assert required_state in studio_css, f"Missing required state/breakpoint: {required_state}"


def test_web_studio_accessibility_semantics_and_xss_hygiene(tmp_path: Path):
    with _LiveStudioServer(tmp_path, _ScriptedStudioModel([])) as srv:
        _, _, html = srv.request("GET", "/")
        for a11y_marker in (
            'class="skip-link"',
            'role="banner"',
            '<main id="main-chat"',
            '<aside id="workspace-sidebar"',
            'role="tablist"',
            'role="tab"',
            'role="tabpanel"',
            'role="log"',
            'role="alert"',
            'role="status"',
            'aria-live="polite"',
            'value="ASK"',
            'value="ARCHITECT"',
            'value="CODE"',
        ):
            assert a11y_marker in html, f"Missing accessibility/semantic marker: {a11y_marker}"

        c_js, _, js = srv.request("GET", "/assets/studio.js")
        assert c_js == 200
        # XSS hygiene: never use innerHTML, outerHTML, document.write, or eval
        assert "innerHTML" not in js
        assert "outerHTML" not in js
        assert "document.write" not in js
        assert "eval(" not in js
        # Keyboard navigation support
        assert "Escape" in js
        assert "ArrowRight" in js
        assert "ctrlKey" in js


def test_web_studio_functional_e2e_session_mode_approval_and_viewer(tmp_path: Path):
    (tmp_path / ".env").write_text("SECRET=top\n", encoding="utf-8")
    model = _ScriptedStudioModel(
        calls=[[ToolCall(id="tc_ui_1", name="apply_patch", arguments={"path": "demo.py", "content": "x = 42\n"})]],
        final_text="Updated demo.py.",
    )
    auth_h = {"Authorization": "Bearer secret-studio-token"}
    with _LiveStudioServer(tmp_path, model) as srv:
        # Serve UI index
        c_ui, _, _ = srv.request("GET", "/")
        assert c_ui == 200

        # Create session in ASK then switch to CODE
        c_s, _, t_s = srv.request("POST", "/api/v1/sessions", body={"session_id": "sess-ui-1", "mode": "ASK"}, headers=auth_h)
        assert c_s == 201
        assert json.loads(t_s)["active_mode"] == "ASK"

        c_m, _, t_m = srv.request("PATCH", "/api/v1/sessions/sess-ui-1/mode", body={"mode": "CODE"}, headers=auth_h)
        assert c_m == 200
        assert json.loads(t_m)["active_mode"] == "CODE"

        # Submit prompt -> triggers central PendingApprovalStore -> approve -> inspect written file
        c_msg, _, t_msg = srv.request("POST", "/api/v1/sessions/sess-ui-1/messages", body={"prompt": "say hi"}, headers=auth_h)
        assert c_msg == 202
        job_id = json.loads(t_msg)["job_id"]

        req_id = None
        for _ in range(60):
            _, _, ta = srv.request("GET", "/api/v1/sessions/sess-ui-1/approvals", headers=auth_h)
            approvals = json.loads(ta)["approvals"]
            if approvals:
                req_id = approvals[0]["request_id"]
                break
            time.sleep(0.05)
        assert req_id is not None

        c_ap, _, _ = srv.request(
            "POST", f"/api/v1/approvals/{req_id}", body={"session_id": "sess-ui-1", "approved": True}, headers=auth_h
        )
        assert c_ap == 200

        done = srv.runner.wait(job_id, timeout=10.0)
        assert done is not None and done.status.value == "completed"

        # Code viewer reads created file while secret file remains blocked
        c_f, _, t_f = srv.request("GET", "/api/v1/workspace/file?path=demo.py", headers=auth_h)
        assert c_f == 200
        assert "x = 42" in json.loads(t_f)["content"]

        c_sec, _, _ = srv.request("GET", "/api/v1/workspace/file?path=.env", headers=auth_h)
        assert c_sec == 403
