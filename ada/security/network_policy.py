from dataclasses import dataclass
import ipaddress
import socket
from urllib.parse import urlparse


METADATA_HOSTS = {
    "metadata.google.internal",
    "metadata.google.com",
    "instance-data.ec2.internal",
    "169.254.169.254",
}


@dataclass(frozen=True)
class NetworkPolicy:
    allowed_domains: tuple[str, ...] = ()
    allow_private: bool = False
    allow_unknown_domains: bool = False

    def validate(self, url: str, resolver=socket.getaddrinfo) -> str:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            raise PermissionError("Only HTTP and HTTPS are supported")
        host = (parsed.hostname or "").lower()
        if not host:
            raise PermissionError("URL must include a hostname")
        if host in METADATA_HOSTS or host == "localhost" or host.endswith(".localhost"):
            raise PermissionError("Metadata and localhost hosts are blocked")
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            self._validate_ip(literal)
        else:
            try:
                addresses = {ipaddress.ip_address(item[4][0]) for item in resolver(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
            except socket.gaierror as error:
                raise ConnectionError(f"Could not resolve hostname: {host}") from error
            if not addresses:
                raise ConnectionError(f"Hostname resolved to no addresses: {host}")
            for address in addresses:
                self._validate_ip(address)
        if self.allowed_domains and not self.domain_allowed(host):
            raise PermissionError("Domain is not allowed")
        return parsed.geturl()

    def domain_allowed(self, host: str) -> bool:
        return any(host == domain.lower() or host.endswith("." + domain.lower()) for domain in self.allowed_domains)

    def requires_approval(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return not self.domain_allowed(host) and not self.allow_unknown_domains

    def _validate_ip(self, address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
        if self.allow_private:
            return
        if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved or address.is_unspecified or address.is_multicast:
            raise PermissionError(f"Private or reserved address is blocked: {address}")
