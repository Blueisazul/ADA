from typing import Any


def compact_messages(messages: list[dict[str, Any]], max_messages: int = 40, max_chars: int = 100_000, max_tool_chars: int = 20_000) -> list[dict[str, Any]]:
    bounded: list[dict[str, Any]] = []
    for message in messages:
        item = dict(message)
        content = item.get("content")
        if isinstance(content, str) and item.get("role") == "tool" and len(content) > max_tool_chars:
            item["content"] = content[:max_tool_chars] + "\n[TOOL RESULT TRUNCATED FOR CONTEXT]"
        bounded.append(item)
    messages = bounded
    if len(messages) <= max_messages and sum(_message_size(item) for item in messages) <= max_chars:
        return messages
    system = [message for message in messages if message.get("role") == "system"][:1]
    retained = system + messages[-(max_messages - len(system)):]
    while len(retained) > 1 and sum(_message_size(item) for item in retained) > max_chars:
        retained.pop(1)
    if sum(_message_size(item) for item in retained) > max_chars:
        last = retained[-1]
        if isinstance(last.get("content"), str):
            budget = max(0, max_chars - _message_size({"role": last.get("role"), "content": ""}))
            last["content"] = last["content"][:budget] + "\n[CONTEXT TRUNCATED]"
    return retained


def _message_size(message: dict[str, Any]) -> int:
    content = message.get("content", "")
    return len(content) if isinstance(content, str) else len(str(content))
