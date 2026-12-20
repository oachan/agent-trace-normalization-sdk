from pathlib import Path

import pytest

from agent_trace_normalization import (
    JsonlTraceNormalizer,
    SourceType,
    TraceProducer,
    canonical_bytes,
    normalize,
    read_jsonl,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    ("producer", "source_type", "version", "span_types", "tool_result", "known_output"),
    [
        (TraceProducer.CODEX, SourceType.CODEX_EXEC_JSONL, "0.175.0", ["AGENT", "TOOL"], "42\n", "42"),
        (
            TraceProducer.OPENCODE,
            SourceType.OPENCODE_JSONL,
            "1.19.6",
            ["STEP", "STEP", "TOOL"],
            "1: 42",
            None,
        ),
    ],
)
def test_live_cli_captures(producer, source_type, version, span_types, tool_result, known_output):
    path = FIXTURES / f"{producer}-{version}.jsonl"
    namespace = "live-cli-fixtures"
    trace_id = "read-fixture"
    capture = {
        "source_version": version,
        "single_invocation": True,
        "known_input": "Use the fixture tool to read the value, then respond with only the value.",
        "known_output": known_output,
    }
    normalizer = JsonlTraceNormalizer(source_type=source_type, producer=producer, namespace=namespace)
    traces = normalizer.normalize_trace(path, trace_id=trace_id, **capture)
    raw = read_jsonl(
        path,
        source_type=source_type,
        producer=producer,
        format_version="exec-v1",
        source_namespace=namespace,
        source_trace_id=trace_id,
        **capture,
    )
    (trace,) = [candidate for candidate in traces if candidate.context.scope == "run"]
    assert trace.provenance.source_version == version
    assert sorted(span.type for span in trace.spans) == span_types
    (tool,) = [span for span in trace.spans if span.type == "TOOL"]
    assert tool_result in tool.payload.result
    assert tool.status == "succeeded"
    if producer == TraceProducer.CODEX:
        assert trace.output == "42"
        assert all(span.start_time is None for span in trace.spans)
    else:
        assert trace.output[-1]["text"] == "42"
    assert [canonical_bytes(trace) for trace in traces] == [
        canonical_bytes(trace) for trace in normalize(raw)
    ]


@pytest.mark.parametrize(("producer", "tool_name"), [("deepagents", "read_fixture"), ("opencode", "read")])
def test_live_langfuse_observations(producer, tool_name):
    raw = read_jsonl(
        FIXTURES / f"langfuse-4.101.0-{producer}.jsonl",
        source_type="langfuse",
        format_version="2",
        source_version="4.101.0",
        producer=producer,
        source_namespace="live-langfuse-fixtures",
        source_trace_id="trace-read-fixture",
    )
    raw.records = [record.model_copy(update={"sequence": None}) for record in raw.records]
    (trace,) = normalize(raw)
    assert trace.context.scope == "run"
    (root,) = [span for span in trace.spans if span.type == "AGENT"]
    assert root.payload.invocation_type == "root"
    (tool,) = [span for span in trace.spans if span.type == "TOOL"]
    assert tool.payload.tool_name == tool_name and "42" in tool.payload.result
    assert len([span for span in trace.spans if span.type == "MODEL"]) == 2
    assert {link.type for link in trace.links} == {"TRIGGERED_BY", "CONSUMES"}
    assert trace.coverage.capabilities["model_context"] == "partial"
    if producer == "deepagents":
        assert trace.output == "42"
        assert any(span.type == "WORKFLOW" for span in trace.spans)
    else:
        assert trace.output == [{"role": "assistant", "content": "42"}]
    assert canonical_bytes(trace) == canonical_bytes(normalize(raw)[0])


def test_deepagents_callback_only_preserves_root_and_tool_links():
    raw = read_jsonl(
        FIXTURES / "langfuse-4.101.0-deepagents-callback.jsonl",
        source_type="langfuse",
        producer="deepagents",
        format_version="2",
        source_version="4.101.0",
        source_namespace="live-langfuse-fixtures",
        source_trace_id="trace-read-fixture",
    )
    raw.records = [record.model_copy(update={"sequence": None}) for record in raw.records]
    (trace,) = normalize(raw)
    (root,) = [span for span in trace.spans if span.type == "AGENT"]
    (tool,) = [span for span in trace.spans if span.type == "TOOL"]
    assert trace.context.scope == "run"
    assert trace.context.run_id == root.provenance.source_id
    assert root.attributes["observation_type"] == "CHAIN"
    assert root.parent_span_id is None
    assert trace.output["messages"][-1]["content"] == "42"
    assert root.payload.result == trace.output
    assert tool.payload.result == "42"
    assert tool.payload.call_id == "call-fixture"
    assert {link.type for link in trace.links} == {"TRIGGERED_BY", "CONSUMES"}

    # Without callback root evidence, a CHAIN named LangGraph does not define a run.
    records = []
    for record in raw.records:
        data = record.data
        metadata = {key: value for key, value in data["metadata"].items() if key != "is_langchain_root"}
        records.append(record.model_copy(update={"data": {**data, "metadata": metadata}}))
    (fallback,) = normalize(raw.model_copy(update={"records": records}))
    assert fallback.context.scope == "unknown"
    assert all(span.type != "AGENT" for span in fallback.spans)
