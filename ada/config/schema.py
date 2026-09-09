from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppConfig:
    provider: str = "ollama"
    model: str = "qwen3:8b"
    api_key: str | None = None
    base_url: str | None = None
    router_mode: str | None = None
    local_model: str = "qwen3:8b"
    cloud_model: str = "gpt-oss:20b"
    workspace: Path = Path("workspace")
    session_db: Path = Path(".ada/sessions.sqlite3")
    max_iterations: int = 12
    max_errors: int = 3
    command_timeout: float = 30.0
    max_output_chars: int = 20_000
    provider_config_path: Path = Path(".ada/providers.json")
    model_timeout: float = 60.0
    web_timeout: float = 15.0
    web_max_redirects: int = 5
    web_max_bytes: int = 5_000_000
    web_max_chars: int = 50_000
    search_results_file: Path = Path(".ada/search-results.json")
    search_max_results: int = 5
    search_timeout: float = 10.0
    search_max_result_chars: int = 4_000
