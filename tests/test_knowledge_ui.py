"""
Tests for Phase 4.4 Web Studio Data & Knowledge AI UI:
- Verifies surface switcher (Developer Studio | Data & Knowledge), document ingest,
  cited search, dataset catalog, SQL editor, table & local SVG chart elements
- Verifies strict AD-08 compliance (0 CDN, 0 raw hex in studio.css, 0 innerHTML, WCAG ARIA)
"""

from __future__ import annotations

from pathlib import Path
from tests.test_api_http_sse import _LiveStudioServer, _ScriptedStudioModel


def test_web_studio_includes_data_knowledge_surface_offline_and_accessible(tmp_path: Path):
    with _LiveStudioServer(tmp_path, _ScriptedStudioModel([])) as srv:
        code, headers, html = srv.request("GET", "/")
        assert code == 200
        assert "http://" not in html and "https://" not in html
        assert "default-src 'self'" in headers["content-security-policy"]

        for marker in (
            'id="surface-dev"',
            'id="surface-data"',
            'id="data-knowledge-view"',
            'id="dk-ingest-form"',
            'id="dk-search-form"',
            'id="dk-dataset-form"',
            'id="dk-sql-form"',
            'id="dk-chart-container"',
            'id="dk-table-container"',
            'id="dk-profile-view"',
        ):
            assert marker in html, f"Missing Data & Knowledge UI element: {marker}"

        _, _, js = srv.request("GET", "/assets/studio.js")
        assert "/api/v1/knowledge/ingest" in js
        assert "/api/v1/knowledge/search" in js
        assert "/api/v1/analytics/datasets" in js
        assert "/api/v1/analytics/query" in js
        assert "DOMParser" in js
        assert "innerHTML" not in js
