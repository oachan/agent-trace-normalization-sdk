import asyncio
from typing import Any

import pytest

from agent_trace_normalization import JsonlTraceNormalizer, SourceType, TraceProducer, normalize, read_jsonl
from agent_trace_normalization.hook_events import CanonicalEventWriter


@pytest.mark.parametrize("asynchronous", [False, True])
def test_deepagents_hooks_with_real_runtime_and_local_model(tmp_path, asynchronous):
    pytest.importorskip("deepagents")
    from deepagents import create_deep_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage

    from agent_trace_normalization.deepagents import TraceMiddleware

    class ToolEnabledFake(FakeMessagesListChatModel):
        def bind_tools(self, tools: list[Any], **kwargs):
            return self

    def read_fixture() -> str:
        """Read the synthetic fixture."""
        return "42"

    model = ToolEnabledFake(
        responses=[
            AIMessage(content="", tool_calls=[{"name": "read_fixture", "args": {}, "id": "call-42"}]),
            AIMessage(content="42"),
        ]
    )
    path = tmp_path / "deepagents.jsonl"
    errors = []
    middleware = TraceMiddleware(CanonicalEventWriter(path), on_capture_error=errors.append)
    agent = create_deep_agent(model=model, tools=[read_fixture], middleware=[middleware], subagents=[])
    input_data = {"messages": [{"role": "user", "content": "Read the fixture."}]}
    with middleware.capture(run_id="fake-1", input=input_data) as recorded:
        result = asyncio.run(agent.ainvoke(input_data)) if asynchronous else agent.invoke(input_data)
        recorded["output"] = result["messages"][-1].content
    assert not errors
    normalizer = JsonlTraceNormalizer(
        source_type=SourceType.CANONICAL_JSONL, producer=TraceProducer.DEEP_AGENTS, namespace="test"
    )
    (trace,) = normalizer.normalize_trace(path, trace_id="local-fake")
    assert trace.output == "42" and trace.context.scope == "run"
    spans = [span for span in trace.spans if span.type == "MODEL"]
    assert len(spans) == 2
    assert [
        part.call_id for part in spans[0].payload.output_messages[0].parts if part.type == "tool_call"
    ] == ["call-42"]
    (tool,) = [span for span in trace.spans if span.type == "TOOL"]
    assert tool.payload.arguments == {}
    assert tool.payload.result == "42"
    assert {link.type for link in trace.links} == {"TRIGGERED_BY", "CONSUMES"}


def test_hook_capture_keeps_subagent_scope_and_original_error(tmp_path):
    pytest.importorskip("deepagents")
    from agent_trace_normalization.deepagents import TraceMiddleware

    path = tmp_path / "graph.jsonl"
    trace_middleware = TraceMiddleware(CanonicalEventWriter(path))
    issue = RuntimeError("synthetic run failure")
    with (
        pytest.raises(RuntimeError) as caught,
        trace_middleware.capture(run_id="root-run", session_id="session"),
        trace_middleware.agent("worker"),
    ):
        raise issue
    assert caught.value is issue
    raw = read_jsonl(
        path,
        source_type="canonical_jsonl",
        producer="deepagents",
        format_version="0.1",
        source_trace_id="capture",
        source_namespace="test",
    )
    (trace,) = normalize(raw)
    (root,) = [span for span in trace.spans if span.payload.invocation_type == "root"]
    (child,) = [span for span in trace.spans if span.payload.invocation_type == "subagent"]
    assert trace.context.status == child.status == root.status == "failed"
    assert child.parent_span_id == root.span_id
    assert trace.events[0].type == "ERROR"
