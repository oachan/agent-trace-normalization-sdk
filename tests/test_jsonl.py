import pytest

from agent_trace_normalization import JsonlTraceNormalizer, SourceType, TraceProducer


def test_jsonl_normalizer_reuses_settings_and_preserves_read_diagnostics(tmp_path):
    normalizer = JsonlTraceNormalizer(
        source_type=SourceType.CODEX_EXEC_JSONL, producer=TraceProducer.CODEX, namespace="workstation#project"
    )
    path = tmp_path / "trace.jsonl"
    path.write_text('{"type":"turn.started"}\ninvalid row\n{"type":"turn.completed"}\n', encoding="utf-8")

    (first,) = normalizer.normalize_trace(path, trace_id="capture-one")
    (second,) = normalizer.normalize_trace(path, trace_id="capture-two")

    assert first.trace_id != second.trace_id
    assert first.provenance.source_trace_id == "capture-one"
    assert second.provenance.source_trace_id == "capture-two"
    assert first.provenance.source_namespace == second.provenance.source_namespace == "workstation#project"
    assert first.diagnostics[0].code == "invalid_jsonl_row"
    assert first.diagnostics[0].sequence == 2
    assert first.coverage.capabilities["source_records"] == "partial"


def test_jsonl_normalizer_rejects_untyped_or_non_jsonl_source():
    with pytest.raises(TypeError, match="SourceType"):
        JsonlTraceNormalizer(
            source_type="codex_exec_jsonl", producer=TraceProducer.CODEX, namespace="project"
        )
    with pytest.raises(ValueError, match="JSONL source"):
        JsonlTraceNormalizer(
            source_type=SourceType.LANGFUSE, producer=TraceProducer.DEEP_AGENTS, namespace="project"
        )
    with pytest.raises(TypeError, match="TraceProducer"):
        JsonlTraceNormalizer(source_type=SourceType.CODEX_EXEC_JSONL, producer="codex", namespace="project")
