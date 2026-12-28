"""
Tests for Phase 2.3 Optional Self-Hosted OSS Web Search (`SearXNGSearchProvider` & `DisabledSearchProvider`).
Runs an offline loopback HTTP server mocking SearXNG JSON responses.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import socket
import threading
import pytest

from ada.security.network_policy import NetworkPolicy
from ada.tools.web.search import (
    DisabledSearchProvider,
    SearchProviderError,
    SearXNGSearchProvider,
    normalize_search_results,
)


class _MockSearXNGHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/search"):
            payload = {
                "query": "python pytest",
                "results": [
                    {
                        "title": "Pytest Docs",
                        "url": "https://docs.pytest.org/en/stable/",
                        "content": "Official pytest documentation",
                    },
                    {
                        "title": "Internal Metadata SSRF",
                        "url": "http://169.254.169.254/latest/meta-data/",
                        "content": "Should be filtered by NetworkPolicy",
                    },
                ],
            }
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args) -> None:
        return None


def _fake_public_resolver(host: str, port, *args, **kwargs):
    if host == "docs.pytest.org":
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    if host == "169.254.169.254":
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]
    raise socket.gaierror(f"Unknown host: {host}")


def test_searxng_provider_queries_local_instance_and_filters_ssrf():
    server = HTTPServer(("127.0.0.1", 0), _MockSearXNGHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        provider = SearXNGSearchProvider(base_url=f"http://127.0.0.1:{port}", timeout_seconds=5.0)
        resp = normalize_search_results(
            query="python pytest",
            provider=provider,
            max_results=5,
            network_policy=NetworkPolicy(allow_unknown_domains=True),
            resolver=_fake_public_resolver,
        )
        assert resp.provider == "searxng"
        assert len(resp.results) == 1
        assert resp.results[0].title == "Pytest Docs"
        assert resp.results[0].domain == "docs.pytest.org"
        assert "[EXTERNAL UNTRUSTED SEARCH RESULT]" in str(resp)
    finally:
        server.shutdown()
        server.server_close()


def test_searxng_provider_rejects_invalid_scheme_and_handles_unreachable():
    with pytest.raises(ValueError, match="Invalid SearXNG"):
        SearXNGSearchProvider(base_url="file:///etc/passwd")

    unreachable = SearXNGSearchProvider(base_url="http://127.0.0.1:1", timeout_seconds=1.0)
    with pytest.raises(SearchProviderError, match="unreachable"):
        normalize_search_results("test", provider=unreachable, max_duration_seconds=3.0)


def test_disabled_search_provider_is_clean_offline():
    provider = DisabledSearchProvider()
    resp = normalize_search_results("any query", provider=provider)
    assert resp.provider == "disabled-offline"
    assert resp.results == ()
    assert "No results." in str(resp)
