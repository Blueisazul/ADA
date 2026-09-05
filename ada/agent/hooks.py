from collections.abc import Callable
from typing import Any


Hook = Callable[[dict[str, Any]], None]


class HookSet:
    def __init__(self) -> None:
        self.before_tool: list[Hook] = []
        self.after_tool: list[Hook] = []
        self.on_event: list[Hook] = []

    def emit(self, event: dict[str, Any]) -> None:
        for hook in self.on_event:
            hook(event)
