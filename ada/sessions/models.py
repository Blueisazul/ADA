from dataclasses import dataclass
from typing import Any


@dataclass
class Session:
    session_id: str
    messages: list[dict[str, Any]]
