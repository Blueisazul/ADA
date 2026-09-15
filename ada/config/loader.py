from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

from ada.config.schema import AppConfig


def load_config(root: Optional[Path] = None) -> AppConfig:
    root = (root or Path.cwd()).resolve()
    load_dotenv(root / ".env")
    workspace = Path(os.getenv("ADA_WORKSPACE", "workspace"))
    session_db = Path(os.getenv("ADA_SESSION_DB", ".ada/sessions.sqlite3"))
    provider_config_path = Path(os.getenv("ADA_PROVIDER_CONFIG", ".ada/providers.json"))
    search_results_file = Path(os.getenv("ADA_SEARCH_RESULTS_FILE", ".ada/search-results.json"))

    exec_mode = os.getenv("ADA_MODE") or os.getenv("ADA_ROUTER_MODE")
    allow_fallback = os.getenv("ADA_ALLOW_CLOUD_FALLBACK", "false").lower() in ("true", "1", "yes")

    return AppConfig(
        provider=os.getenv("ADA_PROVIDER", "ollama"),
        model=os.getenv("ADA_MODEL", "qwen3:8b"),
        api_key=os.getenv("ADA_API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("OLLAMA_API_KEY"),
        base_url=os.getenv("ADA_BASE_URL") or os.getenv("OLLAMA_BASE_URL"),
        router_mode=exec_mode,
        execution_mode=exec_mode,
        local_provider=os.getenv("ADA_LOCAL_PROVIDER", "ollama-local"),
        local_model=os.getenv("ADA_LOCAL_MODEL", "qwen3:8b"),
        cloud_provider=os.getenv("ADA_CLOUD_PROVIDER", "ollama-cloud"),
        cloud_model=os.getenv("ADA_CLOUD_MODEL", "gpt-oss:20b"),
        allow_cloud_fallback=allow_fallback,
        workspace=(root / workspace).resolve() if not workspace.is_absolute() else workspace,
        session_db=(root / session_db).resolve() if not session_db.is_absolute() else session_db,
        max_iterations=max(1, int(os.getenv("ADA_MAX_ITERATIONS", "12"))),
        max_errors=max(1, int(os.getenv("ADA_MAX_ERRORS", "3"))),
        command_timeout=max(1.0, float(os.getenv("ADA_COMMAND_TIMEOUT", "30"))),
        max_output_chars=max(1000, int(os.getenv("ADA_MAX_OUTPUT_CHARS", "20000"))),
        provider_config_path=(root / provider_config_path).resolve() if not provider_config_path.is_absolute() else provider_config_path,
        model_timeout=max(1.0, float(os.getenv("ADA_MODEL_TIMEOUT", "60"))),
        web_timeout=max(1.0, float(os.getenv("ADA_WEB_TIMEOUT", "15"))),
        web_max_redirects=max(0, int(os.getenv("ADA_WEB_MAX_REDIRECTS", "5"))),
        web_max_bytes=max(1, int(os.getenv("ADA_WEB_MAX_BYTES", "5000000"))),
        web_max_chars=max(1, int(os.getenv("ADA_WEB_MAX_CHARS", "50000"))),
        search_results_file=(root / search_results_file).resolve() if not search_results_file.is_absolute() else search_results_file,
        search_max_results=max(1, min(20, int(os.getenv("ADA_SEARCH_MAX_RESULTS", "5")))),
        search_timeout=max(0.1, float(os.getenv("ADA_SEARCH_TIMEOUT", "10"))),
        search_max_result_chars=max(100, int(os.getenv("ADA_SEARCH_MAX_RESULT_CHARS", "4000"))),
    )
