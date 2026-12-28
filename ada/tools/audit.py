import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class AuditLog:
    def __init__(self, path: Path, secrets: tuple[str, ...] = ()) -> None:
        self.path = path
        self.secrets = tuple(secret for secret in secrets if secret)
        self.path.parent.mkdir(parents=True, exist_ok=True)
    
    @property
    def events_path(self) -> Path:
        return self.path.with_name(f"{self.path.stem}.events{self.path.suffix}")

    def record(self, tool: str, arguments: dict[str, Any], outcome: str, approved: bool, metadata: dict[str, Any] | None = None) -> None:
        entry = {"time": datetime.now(timezone.utc).isoformat(), "tool": tool, "arguments": _redact(arguments, self.secrets), "outcome": _redact(outcome, self.secrets), "approved": approved}
        if metadata:
            entry.update(_redact(metadata, self.secrets))
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=True, default=str) + "\n")
    
    def record_event(self, event_type: str, message: str, data: dict[str, Any] | None = None) -> None:
        entry = {"time": datetime.now(timezone.utc).isoformat(), "event": event_type, "message": _redact(message, self.secrets), "data": _redact(data or {}, self.secrets)}
        with self.events_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=True, default=str) + "\n")


def _redact(value: object, secrets: tuple[str, ...]) -> object:
    if isinstance(value, str):
        result = value
        for secret in secrets:
            result = result.replace(secret, "[REDACTED]")
        return re.sub(r"(?i)(api[_-]?key|token|password)(\s*[=:]\s*)[^\s,]+", r"\1\2[REDACTED]", result)
    if isinstance(value, dict):
        return {key: "[REDACTED]" if key.lower() in {"api_key", "apikey", "token", "password", "secret"} else _redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item, secrets) for item in value]
    return value
