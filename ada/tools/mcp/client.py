from typing import Protocol


class McpClient(Protocol):
    def list_tools(self) -> list[dict[str, object]]:
        ...

    def call_tool(self, name: str, arguments: dict[str, object]) -> object:
        ...


class DisabledMcpClient:
    def list_tools(self) -> list[dict[str, object]]:
        return []

    def call_tool(self, name: str, arguments: dict[str, object]) -> object:
        raise RuntimeError("MCP is not enabled in phase one")
