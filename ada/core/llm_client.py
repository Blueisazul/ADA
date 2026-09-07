# type: ignore
"""
ADA 0.3 LLM Client Abstraction (Phase 20).
Provides a lightweight, zero-dependency interface to local LLM providers (Ollama).
Enforces local execution, strict timeouts, error mapping, and privacy safeguards.
"""

from abc import ABC, abstractmethod
import json
import socket
from typing import Any, Dict, Optional
import urllib.error
import urllib.request


class LLMClientError(Exception):
    """Base exception for LLM client errors."""
    pass


class LLMUnavailableError(LLMClientError):
    """Raised when local LLM provider is unreachable or unavailable."""
    pass


class LLMTimeoutError(LLMClientError):
    """Raised when LLM request times out."""
    pass


class LLMClient(ABC):
    """Abstract LLM Client interface for local model reasoning."""

    @abstractmethod
    def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        """Generates text response from local LLM."""
        pass


class OllamaClient(LLMClient):
    """
    Local Ollama client using standard Python http library.
    No cloud services, no API keys, no external network calls.
    """

    def __init__(
        self,
        endpoint: str = "http://localhost:11434",
        model: str = "qwen3:8b",
        timeout: float = 60.0,
        temperature: float = 0.2,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.temperature = temperature

    def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        url = f"{self.endpoint}/api/generate"
        payload: Dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": self.temperature,
            },
        }
        if system_prompt:
            payload["system"] = system_prompt

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status != 200:
                    raise LLMUnavailableError(f"Ollama HTTP status error: {resp.status}")
                body = resp.read().decode("utf-8")
                parsed = json.loads(body)
                response_text = parsed.get("response", "")
                if not response_text:
                    raise LLMClientError("Ollama returned empty response text.")
                return response_text
        except urllib.error.HTTPError as ex:
            raise LLMUnavailableError(f"Ollama HTTP error {ex.code}: {ex.reason}") from ex
        except (urllib.error.URLError, socket.error, ConnectionRefusedError) as ex:
            err_str = str(ex).lower()
            if isinstance(getattr(ex, 'reason', None), socket.timeout) or 'timed out' in err_str:
                raise LLMTimeoutError(f"Ollama request timed out after {self.timeout}s") from ex
            raise LLMUnavailableError(f"Ollama service unavailable at {self.endpoint}: {ex}") from ex
        except TimeoutError as ex:
            raise LLMTimeoutError(f"Ollama request timed out after {self.timeout}s") from ex
        except json.JSONDecodeError as ex:
            raise LLMClientError(f"Invalid JSON response from Ollama: {ex}") from ex
