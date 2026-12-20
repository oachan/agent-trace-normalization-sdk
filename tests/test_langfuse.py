from urllib.parse import parse_qs, urlsplit

import pytest

from agent_trace_normalization import LangfuseClient, SelectionQuery, SourceError, normalize
from agent_trace_normalization.http import RequestError

FROM = "2026-12-19T00:00:00Z"
TO = "2026-12-21T00:00:00Z"
T0 = "2026-12-20T00:00:00Z"
T1 = "2026-12-20T00:01:00Z"


def client(transport, **options):
    return LangfuseClient(
        "https://example.test",
        project_id="project",
        producer="deepagents",
        secret_key="synthetic",
        retries=0,
        transport=transport,
        **options,
    )


def test_selection_deduplicates_child_hits_across_pages_and_reader_fetches_parents():
    observed = []

    def transport(method, url, *, headers, timeout):
        params = parse_qs(urlsplit(url).query)
        observed.append(params)
        cursor = params.get("cursor", [None])[0]
        if params.get("traceId") == ["trace-a"]:
            assert "filter" not in params and "type" not in params
            assert set(params["fields"][0].split(",")) >= {"io", "model", "usage", "metadata"}
            if not cursor:
                return {
                    "data": [
                        {"id": "tool", "traceId": "trace-a", "type": "TOOL", "parentObservationId": "root"}
                    ],
                    "meta": {"cursor": "parent"},
                }
            return {
                "data": [
                    {
                        "id": "root",
                        "traceId": "trace-a",
                        "type": "AGENT",
                        "parentObservationId": None,
                        "output": "42",
                    }
                ],
                "meta": {"cursor": None},
            }
        if not cursor:
            return {"data": [{"traceId": "trace-a", "startTime": T1}], "meta": {"cursor": "empty"}}
        if cursor == "empty":
            return {"data": [], "meta": {"cursor": "last"}}
        return {
            "data": [{"traceId": "trace-a", "startTime": T0}, {"traceId": "trace-b", "startTime": T0}],
            "meta": {"cursor": None},
        }

    api = client(transport)
    query = SelectionQuery(
        from_start_time=FROM, to_start_time=TO, filters={"type": "TOOL"}, limit=1, reason="regression"
    )
    first = api.select(query)
    assert first.query.reason == "regression"
    assert [ref.source_trace_id for ref in first.references] == ["trace-a"]
    second = api.select(query.model_copy(update={"cursor": first.next_cursor}))
    assert [ref.source_trace_id for ref in second.references] == ["trace-b"]
    assert second.next_cursor is None
    with pytest.raises(ValueError, match="cursor"):
        api.select(query.model_copy(update={"cursor": first.next_cursor, "sort": "oldest"}))
    assert [params["type"] for params in observed] == [["TOOL"]] * 6
    raw = api.read(first.references[0])
    (trace,) = normalize(raw)
    assert trace.context.scope == "run" and trace.output == "42"
    tool = next(span for span in trace.spans if span.type == "TOOL")
    root = next(span for span in trace.spans if span.type == "AGENT")
    assert tool.parent_span_id == root.span_id


def test_interrupted_reader_and_project_boundary():
    def transport(method, url, *, headers, timeout):
        params = parse_qs(urlsplit(url).query)
        if "cursor" in params:
            raise RequestError("limit", status=429)
        if "traceId" in params:
            row = {"id": "tool", "traceId": "trace", "type": "TOOL"}
        else:
            row = {"traceId": "trace", "startTime": T0}
        return {"data": [row], "meta": {"cursor": "more" if "traceId" in params else None}}

    api = client(transport)
    (ref,) = api.select(SelectionQuery(from_start_time=FROM, to_start_time=TO)).references
    with pytest.raises(SourceError, match="429"):
        api.read(ref)
    raw = api.read(ref, allow_partial=True)
    assert not raw.complete and raw.diagnostics[0].code == "langfuse_incomplete_pagination"
    (trace,) = normalize(raw)
    assert trace.coverage.capabilities["source_records"] == "partial"
    with pytest.raises(SourceError, match="does not belong"):
        api.read(ref.model_copy(update={"project_id": "another-project"}))


def test_advanced_v2_filter_preserves_time_window():
    import json

    def transport(method, url, *, headers, timeout):
        params = parse_qs(urlsplit(url).query)
        conditions = json.loads(params["filter"][0])
        assert conditions[0]["column"] == "metadata"
        assert [item["operator"] for item in conditions[1:]] == [">=", "<"]
        assert all(item["column"] == "startTime" for item in conditions[1:])
        return {"data": [{"traceId": "trace", "startTime": T0}], "meta": {"cursor": None}}

    api = client(transport)
    advanced = [
        {"type": "stringObject", "column": "metadata", "key": "agent", "operator": "=", "value": "test"}
    ]
    query = SelectionQuery(from_start_time=FROM, to_start_time=TO, filters={"filter": advanced})
    assert len(api.select(query).references) == 1
    with pytest.raises(ValueError, match="all filters"):
        api.select(query.model_copy(update={"filters": {"filter": advanced, "name": "misplaced"}}))


def test_v1_reader_preserves_native_json_and_paginates():
    def transport(method, url, *, headers, timeout):
        parsed = urlsplit(url)
        assert parsed.path == "/api/public/observations"
        params = parse_qs(parsed.query)
        assert "fields" not in params and "cursor" not in params
        if params["page"] == ["1"]:
            data = [
                {
                    "id": "root",
                    "traceId": "trace",
                    "startTime": T0,
                    "type": "AGENT",
                    "parentObservationId": None,
                    "output": "42",
                }
            ]
        else:
            data = [
                {
                    "id": "tool",
                    "traceId": "trace",
                    "startTime": T1,
                    "type": "TOOL",
                    "parentObservationId": "root",
                    "input": {"path": "fixture.txt"},
                }
            ]
        return {"data": data, "meta": {"totalPages": 2}}

    api = client(transport, api_version="1", server_version="3.test")
    (ref,) = api.select(SelectionQuery(from_start_time=FROM, to_start_time=TO)).references
    (trace,) = normalize(api.read(ref))
    assert trace.output == "42"
    assert trace.provenance.source_version == "3.test"
    assert sorted(span.type for span in trace.spans) == ["AGENT", "TOOL"]
