from collections.abc import Callable


class ApprovalManager:
    def __init__(self, callback: Callable[[str], bool] | None = None) -> None:
        self.callback = callback

    def request(self, tool_name: str, arguments: dict[str, object]) -> bool:
        if self.callback is None:
            return False
        return bool(self.callback(f"Approve {tool_name} with {arguments}?"))
