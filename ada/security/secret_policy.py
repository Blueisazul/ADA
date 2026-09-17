"""
Deterministic Secret File Policy for ADA 0.5.
Provides strict classification of sensitive workspace files.
Decoupled from path confinement (PathPolicy) and mode authorization (PolicyEngine).
"""

from enum import Enum
from pathlib import Path
import re
from typing import Union


class SecretClassification(str, Enum):
    SECRET = "SECRET"          # Prohibited: read DENY, write/patch DENY, list/search FILTER
    SAFE_EXAMPLE = "SAFE_EXAMPLE"  # Allowed: read ALLOW, list/search ALLOW, mutation via standard policy
    PUBLIC_KEY = "PUBLIC_KEY"      # Allowed: read ALLOW, list/search ALLOW, mutation via standard policy
    NORMAL = "NORMAL"              # Standard file behavior


# Exact lowercase filenames classified as safe examples
_SAFE_EXAMPLE_EXACT = {
    ".env.example",
    ".env.sample",
    ".env.template",
    "credentials.json.example",
    "credentials.json.sample",
    "credentials.json.template",
}

# Suffixes that mark an otherwise sensitive file as a safe example
_SAFE_EXAMPLE_SUFFIXES = (
    ".example",
    ".sample",
    ".template",
)

# Exact lowercase filenames that are strictly secret
_SECRET_EXACT_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.staging",
    ".env.test",
    ".env.development",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "credentials.json",
}

# Extensions strictly prohibited for secrets/certs
_SECRET_EXTENSIONS = {
    ".pem",
    ".key",
    ".pfx",
    ".p12",
}

# Public key extensions/suffixes
_PUBLIC_KEY_SUFFIXES = {
    ".pub",
}

# Public key base stems
_PUBLIC_KEY_STEMS = {
    "id_rsa.pub",
    "id_ed25519.pub",
    "id_ecdsa.pub",
    "id_dsa.pub",
}

# Service account regex pattern
_SERVICE_ACCOUNT_PATTERN = re.compile(r"^service-account.*\.json$", re.IGNORECASE)


def classify_path(path: Union[str, Path]) -> SecretClassification:
    """
    Deterministically classifies a filesystem path into SecretClassification.
    Expects a path (ideally already resolved, or Path object).
    Enforces Windows case-insensitivity by evaluating normalized lowercase names.
    """
    if not path:
        return SecretClassification.NORMAL

    p = Path(path)
    name = p.name.lower()

    if not name:
        return SecretClassification.NORMAL

    # 1. Check SAFE EXAMPLES first (deterministic override)
    if name in _SAFE_EXAMPLE_EXACT:
        return SecretClassification.SAFE_EXAMPLE

    for suffix in _SAFE_EXAMPLE_SUFFIXES:
        if name.endswith(suffix):
            return SecretClassification.SAFE_EXAMPLE

    # 2. Check PUBLIC KEYS
    if name in _PUBLIC_KEY_STEMS or any(name.endswith(sfx) for sfx in _PUBLIC_KEY_SUFFIXES):
        # Ensure it's not a private key misnamed (e.g. id_rsa.pub.key would have been caught or treated below)
        if not any(name.endswith(ext) for ext in _SECRET_EXTENSIONS):
            return SecretClassification.PUBLIC_KEY

    # 3. Check EXACT SECRET FILENAMES
    if name in _SECRET_EXACT_FILENAMES:
        return SecretClassification.SECRET

    # 4. Check .env.* pattern (e.g. .env.prod, .env.qa, etc.)
    if name.startswith(".env.") and not any(name.endswith(sfx) for sfx in _SAFE_EXAMPLE_SUFFIXES):
        return SecretClassification.SECRET

    # 5. Check SECRET EXTENSIONS (.pem, .key, .pfx, .p12)
    ext = p.suffix.lower()
    if ext in _SECRET_EXTENSIONS:
        return SecretClassification.SECRET

    # 6. Check service account credential patterns
    if _SERVICE_ACCOUNT_PATTERN.match(name):
        return SecretClassification.SECRET

    return SecretClassification.NORMAL


def is_secret_file(path: Union[str, Path]) -> bool:
    """Convenience helper returning True if path is classified as SECRET."""
    return classify_path(path) == SecretClassification.SECRET


def assert_not_secret(path: Union[str, Path], operation: str = "access") -> None:
    """
    Fail-closed guard. Raises PermissionError if the target path is a secret file.
    """
    if is_secret_file(path):
        name = Path(path).name
        raise PermissionError(
            f"Access denied to sensitive file '{name}' during {operation} by SecretFilePolicy."
        )


__all__ = [
    "SecretClassification",
    "classify_path",
    "is_secret_file",
    "assert_not_secret",
]
