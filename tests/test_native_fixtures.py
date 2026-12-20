from pathlib import Path

import pytest

from agent_trace_normalization import canonical_bytes, normalize, read_jsonl

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    ("producer", "source_type", "version", "span_types", "tool_result", "known_output"),
    [
        ("codex", "codex_exec_jsonl", "0.175.0", ["AGENT", "TOOL"], "42\n", "42"),
        ("opencode", "opencode_jsonl", "1.19.6", ["STEP", "STEP", "TOOL"], "1: 42", None),
    ],
)
def test_live_cli_captures(producer, source_type, version, span_types, tool_result, known_output):
    raw = read_jsonl(
        FIXTURES / f"{producer}-{version}.jsonl",
        source_type=source_type,
        producer=producer,
        format_version="exec-v1",
        source_version=version,
        source_namespace="live-cli-fixtures",
        source_trace_id="read-fixture",
        single_invocation=True,
        known_input="Use the fixture tool to read the value, then respond with only the value.",
        known_output=known_output,
    )
    traces = normalize(raw)
    (trace,) = [candidate for candidate in traces if candidate.context.scope == "run"]
    assert trace.provenance.source_version == version
    assert sorted(span.type for span in trace.spans) == span_types
    (tool,) = [span for span in trace.spans if span.type == "TOOL"]
    assert tool_result in tool.payload.result
    assert tool.status == "succeeded"
    if producer == "codex":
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
