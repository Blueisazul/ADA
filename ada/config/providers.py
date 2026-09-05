import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    provider: str
    model: str
    base_url: str | None = None
    api_key_env: str | None = None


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

    def get(self, name: str) -> ProviderProfile | None:
        return self.list().get(name)

    def list(self) -> dict[str, ProviderProfile]:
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