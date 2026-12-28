import json
import socket
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.error import URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from ada.security.network_policy import NetworkPolicy


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    domain: str

    def __str__(self) -> str:
        return f"[EXTERNAL UNTRUSTED SEARCH RESULT]\nTitle: {self.title}\nURL: {self.url}\nDomain: {self.domain}\nSnippet: {self.snippet}"


@dataclass(frozen=True)
class SearchResponse:
    query: str
    provider: str
    results: tuple[SearchResult, ...]
    duration_ms: int

    def __str__(self) -> str:
        if not self.results:
            return f"[EXTERNAL UNTRUSTED SEARCH RESULTS]\nQuery: {self.query}\nNo results."
        return "\n\n".join(str(result) for result in self.results)

    def audit_metadata(self) -> dict[str, object]:
        return {
            "query": self.query,
            "provider": self.provider,
            "result_count": len(self.results),
            "duration_ms": self.duration_ms,
            "domains": sorted({result.domain for result in self.results}),
        }


class SearchProvider(Protocol):
    name: str

    def search(self, query: str, max_results: int) -> list[dict[str, object]]:
        ...


class SearchProviderError(RuntimeError):
    pass


@dataclass
class MockSearchProvider:
    entries: list[dict[str, object]]
    name: str = "mock"

    def search(self, query: str, max_results: int) -> list[dict[str, object]]:
        return self.entries[:max_results]


@dataclass
class DisabledSearchProvider:
    """Explicit offline/disabled search provider when no local SearXNG instance is configured."""
    name: str = "disabled-offline"

    def search(self, query: str, max_results: int) -> list[dict[str, object]]:
        return []


@dataclass
class SearXNGSearchProvider:
    """
    Optional self-hosted OSS SearXNG JSON search provider (AGPL-3.0 accessed strictly over HTTP JSON).
    Requires no API keys and uses only Python stdlib urllib.
    Validates base_url scheme to http/https; returned result URLs are still validated
    by NetworkPolicy inside normalize_search_results().
    """
    base_url: str
    timeout_seconds: float = 8.0
    max_response_bytes: int = 1_000_000
    name: str = "searxng"

    def __post_init__(self) -> None:
        parsed = urlparse((self.base_url or "").strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid SearXNG base_url: '{self.base_url}'. Must be http(s)://host[:port].")
        self.base_url = self.base_url.strip().rstrip("/")

    def search(self, query: str, max_results: int) -> list[dict[str, object]]:
        params = urlencode({"q": query, "format": "json", "language": "auto"})
        endpoint = f"{self.base_url}/search?{params}"
        req = Request(
            endpoint,
            headers={"Accept": "application/json", "User-Agent": "ADA-Developer-Studio/0.4"},
            method="GET",
        )
        try:
            with urlopen(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read(self.max_response_bytes + 1)
                if len(raw) > self.max_response_bytes:
                    raise SearchProviderError("SearXNG response exceeded max_response_bytes")
                payload = json.loads(raw.decode("utf-8", errors="replace"))
        except SearchProviderError:
            raise
        except (URLError, TimeoutError, OSError) as error:
            raise SearchProviderError(f"SearXNG endpoint unreachable at {self.base_url}: {error}") from error
        except json.JSONDecodeError as error:
            raise SearchProviderError("SearXNG returned invalid JSON") from error

        raw_results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(raw_results, list):
            return []

        entries: list[dict[str, object]] = []
        for item in raw_results[:max_results]:
            if not isinstance(item, dict):
                continue
            title = item.get("title") or ""
            url = item.get("url") or ""
            snippet = item.get("content") or item.get("snippet") or ""
            if isinstance(title, str) and isinstance(url, str):
                entries.append({"title": title, "url": url, "snippet": str(snippet)})
        return entries


@dataclass
class JsonFileSearchProvider:
    path: Path
    name: str = "json-file"
    max_source_bytes: int = 1_000_000

    def search(self, query: str, max_results: int) -> list[dict[str, object]]:
        try:
            if self.path.stat().st_size > self.max_source_bytes:
                raise SearchProviderError("Search results file exceeds the configured size limit")
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except OSError as error:
            raise SearchProviderError(f"Search results file could not be read: {self.path}") from error
        except json.JSONDecodeError as error:
            raise SearchProviderError("Search results file is not valid JSON") from error
        if not isinstance(payload, list):
            raise SearchProviderError("Search results file must contain a JSON array")
        return payload[:max_results]


def normalize_search_results(
    query: str,
    provider: SearchProvider,
    max_results: int = 5,
    network_policy: NetworkPolicy | None = None,
    resolver=socket.getaddrinfo,
    max_duration_seconds: float = 10.0,
    max_result_chars: int = 4_000,
) -> SearchResponse:
    query = query.strip()
    if not query:
        raise ValueError("Search query cannot be empty")
    if max_results < 1:
        raise ValueError("max_results must be at least 1")
    max_results = min(max_results, 20)
    policy = network_policy or NetworkPolicy(allow_unknown_domains=True)
    started = time.monotonic()
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(provider.search, query, max_results)
    try:
        raw_results = future.result(timeout=max_duration_seconds)
    except FutureTimeoutError as error:
        future.cancel()
        raise SearchProviderError(f"Search provider timed out after {max_duration_seconds:g}s") from error
    except SearchProviderError:
        raise
    except Exception as error:
        raise SearchProviderError(f"Search provider failed: {error}") from error
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    normalized: list[SearchResult] = []
    for raw in raw_results:
        if not isinstance(raw, dict):
            continue
        title = raw.get("title")
        url = raw.get("url")
        snippet = raw.get("snippet", "")
        if not isinstance(title, str) or not isinstance(url, str) or not isinstance(snippet, str):
            continue
        try:
            validated = policy.validate(url, resolver=resolver)
        except (PermissionError, ConnectionError, ValueError):
            continue
        domain = (urlparse(validated).hostname or "").lower()
        normalized.append(SearchResult(title.strip()[:max_result_chars], validated, snippet.strip()[:max_result_chars], domain))
        if len(normalized) >= max_results:
            break
    return SearchResponse(query, provider.name, tuple(normalized), int((time.monotonic() - started) * 1000))
