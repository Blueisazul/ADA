"""
Tests for Phase 2.1 Model Streaming (`complete_stream`, `stream_completion`, `ModelRouter`, `AgentLoop`).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, List
import pytest

from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.events.models import Event
from ada.events.stream import EventStream
from ada.events.types import EventType
from ada.models.base import ModelResponse, StreamChunk, ToolCall, stream_completion
from ada.models.openai_compatible import OpenAICompatibleProvider, ProviderConnectionError
from ada.models.router import ModelRouter
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry


class _StreamingFakeModel:
    model = "fake-stream"

    def __init__(self, chunks: List[str]) -> None:
        self._chunks = chunks

    def complete(self, messages, tools=None, response_format=None) -> ModelResponse:
        return ModelResponse(text="".join(self._chunks), finish_reason="stop")

    def complete_stream(self, messages, tools=None, response_format=None) -> Iterator[StreamChunk]:
        for piece in self._chunks:
            yield StreamChunk(text_delta=piece, done=False)
        yield StreamChunk(done=True, response=ModelResponse(text="".join(self._chunks), finish_reason="stop"))

    def check_connection(self) -> None:
        return None


class _LegacySyncFakeModel:
    model = "fake-sync"

    def complete(self, messages, tools=None) -> ModelResponse:
        return ModelResponse(text="sync-only-response", finish_reason="stop")

    def check_connection(self) -> None:
        return None


def test_stream_completion_with_streaming_provider():
    provider = _StreamingFakeModel(["Hello ", "Developer ", "Studio!"])
    seen: list[str] = []
    resp = stream_completion(
        provider,
        [{"role": "user", "content": "hi"}],
        on_chunk=lambda c: seen.append(c.text_delta) if c.text_delta else None,
    )
    assert resp.text == "Hello Developer Studio!"
    assert seen == ["Hello ", "Developer ", "Studio!"]


def test_stream_completion_fallback_to_legacy_complete():
    provider = _LegacySyncFakeModel()
    seen: list[str] = []
    resp = stream_completion(
        provider,
        [{"role": "user", "content": "hi"}],
        on_chunk=lambda c: seen.append(c.text_delta) if c.text_delta else None,
    )
    assert resp.text == "sync-only-response"
    assert seen == ["sync-only-response"]


def test_stream_completion_cooperative_cancel():
    provider = _StreamingFakeModel(["a", "b", "c", "d"])
    seen: list[str] = []
    resp = stream_completion(
        provider,
        [{"role": "user", "content": "hi"}],
        on_chunk=lambda c: seen.append(c.text_delta) if c.text_delta else None,
        should_cancel=lambda: len(seen) >= 2,
    )
    assert seen == ["a", "b"]
    assert resp.finish_reason == "cancelled"


def test_model_router_complete_stream_respects_local_privacy_policy():
    local = _StreamingFakeModel(["local-", "ok"])
    cloud = _StreamingFakeModel(["cloud-", "bad"])
    router = ModelRouter(mode="local", local_provider=local, cloud_provider=cloud, allow_cloud_fallback=False)
    chunks = list(router.complete_stream([{"role": "user", "content": "test"}]))
    assert chunks[-1].done is True
    assert chunks[-1].response is not None
    assert chunks[-1].response.text == "local-ok"

    router_no_local = ModelRouter(mode="local", local_provider=None, cloud_provider=cloud, allow_cloud_fallback=True)
    with pytest.raises(ProviderConnectionError):
        list(router_no_local.complete_stream([{"role": "user", "content": "test"}]))


def test_openai_compatible_complete_stream_assembles_text_and_tool_calls():
    provider = OpenAICompatibleProvider(model="test-model", api_key="local", base_url="http://127.0.0.1:11434/v1")

    fake_events = [
        SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="Thinking...", reasoning_content="step1"), finish_reason=None)],
            usage=None,
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        content=None,
                        reasoning_content=None,
                        tool_calls=[
                            SimpleNamespace(index=0, id="call_1", function=SimpleNamespace(name="read_", arguments='{"path":'))
                        ],
                    ),
                    finish_reason=None,
                )
            ],
            usage=None,
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        content=None,
                        reasoning_content=None,
                        tool_calls=[
                            SimpleNamespace(index=0, id=None, function=SimpleNamespace(name="file", arguments='"a.py"}'))
                        ],
                    ),
                    finish_reason="tool_calls",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        ),
    ]

    provider.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: iter(fake_events)))
    )

    chunks = list(provider.complete_stream([{"role": "user", "content": "read a.py"}]))
    assert chunks[0].text_delta == "Thinking..."
    assert chunks[0].reasoning_delta == "step1"
    assert chunks[-1].done is True
    final = chunks[-1].response
    assert final is not None
    assert final.text == "Thinking..."
    assert final.reasoning == "step1"
    assert len(final.tool_calls) == 1
    assert final.tool_calls[0] == ToolCall(id="call_1", name="read_file", arguments={"path": "a.py"})
    assert final.usage == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}


def test_agent_loop_emits_token_delta_events(tmp_path: Path):
    event_stream = EventStream()
    received: list[Event] = []
    event_stream.subscribe(received.append)

    dispatcher = ToolDispatcher(
        registry=ToolRegistry(),
        policy=Policy(workspace_root=tmp_path),
        approvals=ApprovalManager(),
        audit=AuditLog(tmp_path / "audit.jsonl"),
    )
    loop = AgentLoop(
        model=_StreamingFakeModel(["Part 1 ", "Part 2"]),
        dispatcher=dispatcher,
        workspace=str(tmp_path),
        event_stream=event_stream,
    )
    state = AgentState()
    state.session_id = "sess-stream-1"
    out = loop.run("Say hello", state=state, session_id="sess-stream-1")
    assert out == "Part 1 Part 2"
    token_events = [e for e in received if e.type == EventType.TOKEN_DELTA]
    assert [e.payload["delta"] for e in token_events] == ["Part 1 ", "Part 2"]
    assert all(e.session_id == "sess-stream-1" for e in token_events)
