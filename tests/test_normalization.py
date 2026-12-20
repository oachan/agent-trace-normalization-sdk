import json

import pytest
from pydantic import ValidationError

from agent_trace_normalization import (
    CanonicalTrace,
    RawTrace,
    SourceError,
    canonical_bytes,
    normalize,
    read_jsonl,
)


def feed(source_type, version, rows, **options):
    return RawTrace(
        source_type=source_type,
        producer=options.pop("producer", "test-agent"),
        format_version=version,
        source_namespace="fixture/project",
        source_trace_id="capture-1",
        records=[{"sequence": i, "data": row} for i, row in enumerate(rows, 1)],
        **options,
    )


def test_codex_multiple_turns_keep_lifecycle_and_usage(tmp_path):
    rows = [
        {"type": "thread.started", "thread_id": "test-thread"},
        {"type": "turn.started"},
        {
            "type": "item.started",
            "item": {
                "id": "item_0",
                "type": "command_execution",
                "command": "printf 42",
                "status": "in_progress",
            },
        },
        {
            "type": "item.updated",
            "item": {"id": "item_0", "type": "command_execution", "aggregated_output": "4"},
        },
        {
            "type": "item.completed",
            "item": {
                "id": "item_0",
                "type": "command_execution",
                "aggregated_output": "42",
                "exit_code": 0,
                "status": "completed",
            },
        },
        {
            "type": "item.completed",
            "item": {"id": "item_1", "type": "agent_message", "text": "42", "phase": "final_answer"},
        },
        {"type": "turn.completed", "usage": {"input_tokens": 9, "output_tokens": 2}},
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {
                "id": "item_0",
                "type": "collab_tool_call",
                "tool": "spawn_agent",
                "receiver_thread_ids": ["worker"],
            },
        },
        {"type": "turn.failed", "error": {"message": "synthetic failure"}},
    ]
    path = tmp_path / "codex.jsonl"
    path.write_text(
        "\n".join([*(json.dumps(row) for row in rows[:3]), "{bad", *(json.dumps(row) for row in rows[3:])]),
        encoding="utf-8",
    )
    raw = read_jsonl(
        path,
        source_type="codex_exec_jsonl",
        producer="codex",
        format_version="exec-v1",
        source_namespace="fixture",
        source_trace_id="exec-1",
    )
    first, second = normalize(raw)
    assert first.trace_id != second.trace_id
    assert first.context.session_id == second.context.session_id == "test-thread"
    assert first.context.usage == {"input_tokens": 9, "output_tokens": 2}
    assert first.output == "42"
    assert [span.type for span in first.spans] == ["AGENT", "TOOL"]
    tool = first.spans[1]
    assert tool.parent_span_id == first.spans[0].span_id
    assert tool.payload.arguments == {"command": "printf 42"}
    assert tool.payload.result == "42"
    assert tool.sequence == 3
    assert tool.start_time is None
    assert first.diagnostics[0].sequence == 4
    assert second.context.status == "failed"
    assert second.links[0].source.source_anchor.source_id == "worker"
    assert second.links[0].type == "DELEGATED_BY"
    assert [canonical_bytes(trace) for trace in normalize(raw)] == [
        canonical_bytes(first),
        canonical_bytes(second),
    ]


def test_codex_incomplete_and_unanchored_runs():
    rows = [
        {"type": "thread.started", "thread_id": "t"},
        {"type": "turn.completed", "usage": {"input_tokens": 1}},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"id": "x", "type": "agent_message", "text": "maybe"}},
    ]
    fallback, trace = normalize(feed("codex_exec_jsonl", "1", rows, known_input="known request"))
    assert fallback.context.scope == "session"
    assert fallback.events[0].payload["unparsed"]["usage"] == {"input_tokens": 1}
    assert trace.context.scope == "run"
    assert trace.input == "known request"
    assert trace.output is None
    assert trace.context.status == "unknown"
    assert trace.diagnostics[0].code == "missing_codex_turn_terminal"


def test_opencode_preserves_steps_and_missing_evidence():
    rows = [
        {
            "type": "step_start",
            "sessionID": "s",
            "timestamp": 1770000000000,
            "part": {"id": "a", "messageID": "m"},
        },
        {
            "type": "tool_use",
            "sessionID": "s",
            "part": {
                "id": "tool-part",
                "callID": "call",
                "tool": "read",
                "state": {"status": "completed", "input": {"file": "x"}, "output": "42"},
            },
        },
        {
            "type": "step_finish",
            "sessionID": "s",
            "timestamp": 1770000000123,
            "part": {"id": "b", "messageID": "m", "tokens": {"output": 2}},
        },
        {"type": "step_start", "sessionID": "s", "part": {"id": "c", "messageID": "m"}},
        {"type": "text", "sessionID": "s", "part": {"id": "d", "messageID": "m", "text": "42"}},
        {"type": "custom", "sessionID": "s", "payload": {"preserve": [1, 2]}},
    ]
    (trace,) = normalize(feed("opencode_jsonl", "exec-v1", rows, single_invocation=True))
    assert trace.context.scope == "run"
    assert trace.coverage.capabilities["root_input"] == "unavailable"
    assert sorted(span.type for span in trace.spans) == ["STEP", "STEP", "TOOL"]
    complete = next(span for span in trace.spans if span.end_time)
    assert complete.payload.usage == {"output": 2}
    assert complete.coverage.fields["boundary"] == "complete"
    assert trace.events[-1].payload["unparsed"]["payload"] == {"preserve": [1, 2]}
    assert trace.coverage.capabilities["model_context"] == "unavailable"
    (uncertain,) = normalize(feed("opencode_jsonl", "1", rows))
    assert uncertain.context.scope == "session"


def test_canonical_joins_parallel_evidence_without_hiding_invalid_rows():
    rows = [
        {"event": "run.started", "input": "read"},
        {"event": "span", "id": "root", "type": "AGENT", "payload": {"invocation_type": "root"}},
        {
            "event": "span",
            "id": "request",
            "parent_id": "root",
            "type": "MODEL",
            "payload": {
                "output_messages": [
                    {
                        "role": "assistant",
                        "parts": [
                            {
                                "type": "tool_call",
                                "call_id": "c1",
                                "name": "read",
                                "arguments": {"requested": "original"},
                            },
                            {
                                "type": "tool_call",
                                "call_id": "c2",
                                "name": "read",
                                "arguments": {"requested": "second"},
                            },
                        ],
                    }
                ]
            },
        },
        {
            "event": "span",
            "id": "tool-1",
            "parent_id": "root",
            "type": "TOOL",
            "payload": {
                "call_id": "c1",
                "arguments": {"effective": "altered"},
                "result": "raw full response",
            },
        },
        {
            "event": "span",
            "id": "tool-2",
            "parent_id": "root",
            "type": "TOOL",
            "status": "failed",
            "payload": {"call_id": "c2"},
        },
        {
            "event": "span",
            "id": "model-2",
            "parent_id": "root",
            "type": "MODEL",
            "payload": {
                "input_messages": [
                    {
                        "role": "tool",
                        "parts": [
                            {"type": "tool_result", "call_id": "c1", "content": "summary"},
                            {"type": "other", "content": {"novel": True}, "parsing": "unparsed"},
                        ],
                    }
                ]
            },
        },
        {"event": "semantic", "id": "retry", "type": "RETRY", "span_id": "tool-2"},
        {"event": "semantic", "id": "compact", "type": "CONTEXT_COMPACTION", "span_id": "root"},
        {
            "event": "span",
            "id": "orphan",
            "parent_id": "absent",
            "type": "MODEL",
            "payload": {"input_messages": "invalid"},
        },
        {"event": "run.finished", "status": "succeeded", "output": "42"},
    ]
    wire = [{"schema_version": "0.1", "run_id": "r1", **row} for row in rows]
    (trace,) = normalize(feed("canonical_jsonl", "0.1", wire))
    assert {link.type for link in trace.links} == {"CONSUMES", "TRIGGERED_BY"}
    assert sum(link.type == "TRIGGERED_BY" for link in trace.links) == 2
    assert [event.type for event in trace.events] == ["RETRY", "CONTEXT_COMPACTION"]
    assert {diag.code for diag in trace.diagnostics} == {"invalid_span", "unresolved_span_parent"}
    assert trace.spans[-1].type == "OTHER"
    assert trace.spans[-1].attributes["source_parent_id"] == "absent"
    bad = trace.model_dump(mode="json")
    bad["spans"][1]["type"] = "TOOL"
    with pytest.raises(ValidationError, match="payload kind"):
        CanonicalTrace.model_validate(bad)
    with pytest.raises(SourceError, match="unsupported"):
        normalize(feed("canonical_jsonl", "future", []))


@pytest.mark.parametrize("producer", ["deepagents", "opencode"])
def test_langfuse_parent_mapping_multiple_runs_and_unknown_parts(producer):
    rows = [
        {
            "id": "model-1",
            "parentObservationId": "first",
            "type": "GENERATION",
            "input": json.dumps(
                {"messages": [{"role": "user", "content": [{"type": "future", "nested": [42]}]}]}
            ),
            "output": json.dumps(
                {
                    "choices": [
                        {"message": {"role": "assistant", "content": "42"}},
                        {"message": {"role": "assistant", "content": "43"}},
                    ]
                }
            ),
        },
        {"id": "tool-1", "parentObservationId": "first", "type": "TOOL", "name": "read", "output": '"42"'},
        {"id": "first", "parentObservationId": None, "type": "AGENT", "sessionId": "s"},
        {"id": "second", "parentObservationId": None, "type": "AGENT", "sessionId": "s"},
        {"id": "custom", "parentObservationId": "missing", "type": "CHAIN", "name": "model-looking"},
    ]
    # API rows carry no reliable relative sequence.
    base = feed("langfuse", "2", rows, producer=producer)
    records = [record.model_copy(update={"sequence": None}) for record in base.records]
    forward = base.model_copy(update={"records": records})
    reverse = base.model_copy(update={"records": records[::-1]})
    first, second, orphan = normalize(forward)
    assert [canonical_bytes(trace) for trace in (first, second, orphan)] == [
        canonical_bytes(trace) for trace in normalize(reverse)
    ]
    assert first.context.scope == second.context.scope == "run"
    assert first.context.session_id == second.context.session_id == "s"
    model = next(span for span in first.spans if span.type == "MODEL")
    assert model.payload.input_messages[0].parts[0].parsing == "unparsed"
    assert model.payload.output_candidates[1][0].parts[0].content == "43"
    assert orphan.context.scope == "unknown"
    assert orphan.spans[0].payload.unparsed["name"] == "model-looking"
    assert orphan.spans[0].parent_span_id is None


def test_best_effort_cycle_and_bad_unstructured_io():
    rows = [
        {"id": "x", "parentObservationId": "y", "type": "GENERATION", "input": "not a message"},
        {
            "id": "y",
            "parentObservationId": "x",
            "type": "SPAN",
            "metadata": {"canonical_span_type": "WORKFLOW"},
        },
    ]
    (trace,) = normalize(feed("langfuse", "v2", rows))
    assert [span.type for span in trace.spans] == ["MODEL", "WORKFLOW"]
    assert trace.spans[0].attributes["unparsed_io"] == {"input": "not a message"}
    assert trace.spans[0].coverage.parsing == "partial"
    assert len([span for span in trace.spans if span.parent_span_id is None]) == 1
