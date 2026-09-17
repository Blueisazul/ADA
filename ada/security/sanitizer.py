"""
Output Sanitizer for ADA 0.5.
Provides deterministic, fail-closed redaction of inline secrets from tool outputs,
process stdout/stderr, and error messages before delivering to AgentLoop / LLM.
"""

from __future__ import annotations

import re
from typing import Any, Tuple

# Patterns gathered strictly from existing codebase (policy.py, audit.py, git.py)
# 1. Key-value style secrets: api_key=..., token: "...", bearer ..., password = '...'
_KEY_VALUE_PATTERN = re.compile(
    r"""(?i)\b(api[_-]?key|secret[_-]?key|access[_-]?token|authorization|bearer|password|passwd|private[_-]?key|secret|token)\b(\s*[:=]\s*|\s+)["']?([^\s"'`]{4,})["']?"""
)



# 2. Cryptographic PEM blocks
_PEM_PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
)

# 3. Explicit raw token formats (e.g. OpenAI/Anthropic keys sk-..., token ...)
_EXPLICIT_SK_KEY = re.compile(r"\b(sk-[a-zA-Z0-9]{20,})\b")


def sanitize_output(text: Any) -> Tuple[str, bool]:
    """
    Sanitizes inline secrets from text output.

    Fail-closed contract:
    - Returns (sanitized_text, was_sanitized).
    - If input is not a string, attempts str(text).
    - If any internal exception occurs, raises RuntimeError or returns redacted error marker.
      NEVER silently returns raw unredacted text if an error occurs.
    """
    if text is None:
        return "", False

    try:
        raw_str = str(text) if not isinstance(text, str) else text
    except Exception as conv_err:
        return f"[REDACTED: Output conversion error {type(conv_err).__name__}]", True

    if not raw_str:
        return "", False

    sanitized = raw_str
    redacted = False

    try:
        # 1. Redact PEM private key blocks first
        if _PEM_PRIVATE_KEY_BLOCK.search(sanitized):
            sanitized = _PEM_PRIVATE_KEY_BLOCK.sub("[REDACTED_PRIVATE_KEY]", sanitized)
            redacted = True

        # 2. Redact key-value pairs (preserving the key identifier, standardizing delimiter and value)
        if _KEY_VALUE_PATTERN.search(sanitized):
            sanitized = _KEY_VALUE_PATTERN.sub(r'\1="[REDACTED_SECRET]"', sanitized)
            redacted = True



        # 3. Redact explicit sk- tokens
        if _EXPLICIT_SK_KEY.search(sanitized):
            sanitized = _EXPLICIT_SK_KEY.sub("[REDACTED_TOKEN]", sanitized)
            redacted = True

    except Exception:
        # Fail-closed guarantee: do NOT return raw unredacted text
        return "[REDACTED: Sanitization failure occurred]", True

    return sanitized, redacted


__all__ = [
    "sanitize_output",
]
