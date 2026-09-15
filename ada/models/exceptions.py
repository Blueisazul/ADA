"""
Unified Model Layer Exceptions for ADA 0.5-B.
Defines a clean, minimal error hierarchy for inference providers and routers.
"""

from __future__ import annotations


class ModelError(Exception):
    """Base exception for all model layer and inference failures."""
    pass


class ModelUnavailableError(ModelError):
    """Raised when the model provider endpoint is unreachable, offline, or unresponsive."""
    pass


class ModelTimeoutError(ModelError):
    """Raised when an inference call exceeds the allocated deadline/timeout."""
    pass


class ModelContextExceededError(ModelError):
    """Raised when the prompt/messages exceed the model's supported context window."""
    pass


class ModelOutputError(ModelError):
    """Raised when the model response is empty, truncated, or unparseable under requested schema."""
    pass


class ModelAuthenticationError(ModelError):
    """Raised when authentication against the provider fails (e.g., invalid/missing API key)."""
    pass


class ModelCapabilityError(ModelError):
    """Raised under fail-closed policy when an operation requires a capability not guaranteed by the model."""
    pass
