import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_trace_normalization import (
    LangfuseTraceNormalizer,
    SourceError,
    TraceProducer,
    canonical_bytes,
    normalize_langfuse_observations,
)

TRACE_ID = "trace-read-fixture"
SOURCE = {"producer": "deepagents", "source_namespace": "https://langfuse.test#project"}
CALLBACK_FIXTURE = Path(__file__).parent / "fixtures" / "langfuse-4.101.0-deepagents-callback.jsonl"


def test_single_trace_boundary_rejects_foreign_observation():
    rows = [{"id": "local", "traceId": TRACE_ID}, {"id": "foreign", "traceId": "another-trace"}]
    with pytest.raises(SourceError, match="requested Langfuse trace"):
        normalize_langfuse_observations(iter(rows), trace_id=TRACE_ID, **SOURCE)


def test_incomplete_default_and_explicit_v1_format():
    rows = [{"id": "root", "traceId": TRACE_ID, "type": "AGENT", "parentObservationId": None, "output": "42"}]
    (partial,) = normalize_langfuse_observations(iter(rows), trace_id=TRACE_ID, **SOURCE)
    assert partial.context.scope == "unknown"
    assert partial.coverage.capabilities["source_records"] == "partial"

    (trace,) = normalize_langfuse_observations(
        rows, trace_id=TRACE_ID, api_version="1", complete=True, source_version="3.test", **SOURCE
    )
    assert trace.context.scope == "run"
    assert trace.output == "42"
    assert trace.provenance.source_version == "3.test"
    assert normalize_langfuse_observations([], trace_id=TRACE_ID, **SOURCE) == []


def test_official_client_paginates_and_its_models_normalize():
    langfuse = pytest.importorskip("langfuse")
    httpx = pytest.importorskip("httpx")
    rows = [dict(json.loads(line), projectId="project") for line in CALLBACK_FIXTURE.read_text().splitlines()]
    cursors = []

    def observations_endpoint(request):
        assert request.url.path == "/api/public/v2/observations"
        assert request.url.params["traceId"] == TRACE_ID
        assert {"io", "metadata", "usage"} <= set(request.url.params["fields"].split(","))
        cursor = request.url.params.get("cursor")
        cursors.append(cursor)
        if cursor is None:
            return httpx.Response(200, json={"data": rows[:3], "meta": {"cursor": "next"}})
        if cursor == "next":
            return httpx.Response(200, json={"data": [], "meta": {"cursor": "last"}})
        assert cursor == "last"
        return httpx.Response(200, json={"data": rows[3:], "meta": {"cursor": None}})

    with httpx.Client(transport=httpx.MockTransport(observations_endpoint)) as transport:
        client = langfuse.Langfuse(
            base_url="https://langfuse.test",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            tracing_enabled=False,
            httpx_client=transport,
        )
        try:
            normalizer = LangfuseTraceNormalizer(
                client=client, producer=TraceProducer.DEEP_AGENTS, namespace=SOURCE["source_namespace"]
            )
            (trace,) = normalizer.normalize_trace(TRACE_ID)
        finally:
            client.shutdown()

    assert cursors == [None, "next", "last"]
    (from_wire,) = normalize_langfuse_observations(rows, trace_id=TRACE_ID, complete=True, **SOURCE)
    assert canonical_bytes(trace) == canonical_bytes(from_wire)
    assert trace.context.scope == "run"
    assert trace.output["messages"][-1]["content"] == "42"
    assert {link.type for link in trace.links} == {"TRIGGERED_BY", "CONSUMES"}


@pytest.mark.parametrize("repeat_cursor", [False, True])
def test_incomplete_page_read_raises(repeat_cursor):
    client = Mock()
    page = SimpleNamespace(data=[], meta=SimpleNamespace(cursor="next"))
    client.api.observations.get_many.side_effect = [
        page,
        page if repeat_cursor else TimeoutError("second page timed out"),
    ]
    normalizer = LangfuseTraceNormalizer(
        client=client, producer=TraceProducer.DEEP_AGENTS, namespace=SOURCE["source_namespace"]
    )
    if repeat_cursor:
        with pytest.raises(SourceError, match="repeated Langfuse observation cursor"):
            normalizer.normalize_trace(TRACE_ID)
    else:
        with pytest.raises(TimeoutError, match="second page timed out"):
            normalizer.normalize_trace(TRACE_ID)

    assert client.api.observations.get_many.call_count == 2


def test_constructor_requires_typed_producer_and_namespace():
    client = Mock()
    with pytest.raises(TypeError, match="TraceProducer"):
        LangfuseTraceNormalizer(client=client, producer="deepagents", namespace="project")
    with pytest.raises(ValueError, match="namespace"):
        LangfuseTraceNormalizer(client=client, producer=TraceProducer.DEEP_AGENTS, namespace=" ")
    client.api.observations.get_many.assert_not_called()
