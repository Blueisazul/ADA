import html
import socket
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ada.security.network_policy import NetworkPolicy


@dataclass(frozen=True)
class WebFetchResult:
    content: str
    url: str
    domain: str
    status: int
    bytes_downloaded: int
    duration_ms: int
    truncated: bool = False

    def __str__(self) -> str:
        marker = " [truncated]" if self.truncated else ""
        return f"[EXTERNAL UNTRUSTED CONTENT]{marker}\nURL: {self.url}\nStatus: {self.status}\n\n{self.content}"

    def audit_metadata(self) -> dict[str, object]:
        return {
            "url": self.url,
            "domain": self.domain,
            "method": "GET",
            "status": self.status,
            "bytes": self.bytes_downloaded,
            "duration_ms": self.duration_ms,
            "truncated": self.truncated,
        }


class WebFetchError(RuntimeError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._ignored = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() in {"script", "style", "noscript", "template", "svg"}:
            self._ignored += 1
        elif not self._ignored and tag.lower() in {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag.lower() in {"script", "style", "noscript", "template", "svg"} and self._ignored:
            self._ignored -= 1

    def handle_data(self, data):
        if not self._ignored:
            self.parts.append(data)

    def text(self) -> str:
        value = html.unescape("".join(self.parts))
        return "\n".join(" ".join(line.split()) for line in value.splitlines() if line.strip()).strip()


def html_to_text(value: str) -> str:
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    return parser.text()


@dataclass
class ControlledWebTool:
    policy: NetworkPolicy
    timeout_seconds: float = 15.0
    max_redirects: int = 5
    max_response_bytes: int = 5_000_000
    max_output_chars: int = 50_000
    opener: object | None = None
    resolver: object = socket.getaddrinfo

    def fetch(self, url: str, purpose: str = "") -> WebFetchResult:
        current = self.policy.validate(url, resolver=self.resolver)
        opener = self.opener or build_opener(_NoRedirect())
        started = time.monotonic()
        redirects = 0
        total = 0
        try:
            while True:
                self.policy.validate(current, resolver=self.resolver)
                request = Request(current, headers={"User-Agent": "ADA/0.1", "Accept": "text/html, text/plain, application/json"}, method="GET")
                try:
                    response = opener.open(request, timeout=self.timeout_seconds)
                except HTTPError as error:
                    if error.code not in {301, 302, 303, 307, 308}:
                        raise WebFetchError(f"HTTP {error.code}") from error
                    location = error.headers.get("Location")
                    if not location:
                        raise WebFetchError(f"HTTP redirect {error.code} without Location") from error
                    redirects += 1
                    if redirects > self.max_redirects:
                        raise WebFetchError("Maximum redirects exceeded")
                    current = urljoin(current, location)
                    continue
                except socket.timeout as error:
                    raise WebFetchError(f"Request timed out after {self.timeout_seconds:g}s") from error
                except (URLError, OSError) as error:
                    raise WebFetchError(f"Connection failed: {error.reason if hasattr(error, 'reason') else error}") from error

                content_type = response.headers.get_content_type().lower()
                chunks: list[bytes] = []
                truncated = False
                while True:
                    chunk = response.read(min(64 * 1024, self.max_response_bytes - total + 1))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_response_bytes:
                        truncated = True
                        allowed = len(chunk) - (total - self.max_response_bytes)
                        chunks.append(chunk[:allowed])
                        break
                    chunks.append(chunk)
                raw = b"".join(chunks)
                text = raw.decode(response.headers.get_content_charset() or "utf-8", errors="replace")
                if content_type == "text/html" or content_type.endswith("+html"):
                    text = html_to_text(text)
                elif content_type not in {"text/plain", "application/json", "application/xml"} and not content_type.endswith("+json"):
                    text = f"Unsupported content type: {content_type}"
                if len(text) > self.max_output_chars:
                    text = text[:self.max_output_chars]
                    truncated = True
                final_url = response.geturl() or current
                return WebFetchResult(text, final_url, (urlparse(final_url).hostname or "").lower(), response.status, total, int((time.monotonic() - started) * 1000), truncated)
        except (WebFetchError, PermissionError):
            raise
        except Exception as error:
            raise WebFetchError(str(error)) from error
