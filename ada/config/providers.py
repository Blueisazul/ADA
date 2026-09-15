from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    provider: str
    model: str
    base_url: Optional[str] = None
    api_key_env: Optional[str] = None
    capabilities: Optional[Dict[str, Any]] = None


class ProviderConfigStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def save(self, profile: ProviderProfile) -> None:
        profiles = self.list()
        profiles[profile.name] = profile
        payload = {}
        for name, item in profiles.items():
            values = asdict(item)
            values.pop("name", None)
            payload[name] = values
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def get(self, name: str) -> Optional[ProviderProfile]:
        return self.list().get(name)

    def list(self) -> Dict[str, ProviderProfile]:
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return {
            name: ProviderProfile(name=name, **{key: value for key, value in values.items() if key != "name"})
            for name, values in data.items()
        }

    def delete(self, name: str) -> bool:
        profiles = self.list()
        if name not in profiles:
            return False
        del profiles[name]
        payload = {}
        for key, item in profiles.items():
            values = asdict(item)
            values.pop("name", None)
            payload[key] = values
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return True