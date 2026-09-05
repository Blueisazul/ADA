from ada.tools.mcp.client import McpClient


class McpRegistry:
    def __init__(self) -> None:
        self._clients: dict[str, McpClient] = {}

    def register(self, name: str, client: McpClient) -> None:
        self._clients[name] = client

    def names(self) -> list[str]:
        return list(self._clients)
