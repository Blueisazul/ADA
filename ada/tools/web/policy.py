from dataclasses import dataclass
from typing import Protocol

from ada.security.network_policy import NetworkPolicy


class WebTool(Protocol):
    def fetch(self, url: str, purpose: str = "") -> str:
        ...


from ada.tools.web.fetch import ControlledWebTool, WebFetchError, WebFetchResult, html_to_text

__all__ = ["ControlledWebTool", "NetworkPolicy", "WebFetchError", "WebFetchResult", "WebTool", "html_to_text"]
