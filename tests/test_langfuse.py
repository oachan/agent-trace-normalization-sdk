import json
from pathlib import Path

import pytest

from agent_trace_normalization import SourceError, canonical_bytes, normalize_langfuse_observations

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
        cursor = request.url.params.get("cursor")
        cursors.append(cursor)
        if cursor is None:
            return httpx.Response(200, json={"data": rows[:3], "meta": {"cursor": "next"}})
        assert cursor == "next"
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
            observations = []
            cursor = None
            while True:
                page = client.api.observations.get_many(
                    trace_id=TRACE_ID, fields="core,basic,time,io,metadata,model,usage", cursor=cursor
                )
                observations.extend(page.data)
                cursor = page.meta.cursor
                if not cursor:
                    break
        finally:
            client.shutdown()

    assert cursors == [None, "next"]
    (trace,) = normalize_langfuse_observations(iter(observations), trace_id=TRACE_ID, complete=True, **SOURCE)
    (from_wire,) = normalize_langfuse_observations(rows, trace_id=TRACE_ID, complete=True, **SOURCE)
    assert canonical_bytes(trace) == canonical_bytes(from_wire)
    assert trace.context.scope == "run"
    assert trace.output["messages"][-1]["content"] == "42"
    assert {link.type for link in trace.links} == {"TRIGGERED_BY", "CONSUMES"}
