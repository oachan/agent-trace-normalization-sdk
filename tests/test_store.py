import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4
from wsgiref.util import setup_testing_defaults

import pytest
from test_normalization import feed

from agent_trace_normalization import (
    BearerProjects,
    EvidenceRef,
    LocalFileStore,
    PostgresTraceStore,
    RemoteTraceStore,
    SnapshotNotFound,
    TraceQuery,
    canonical_bytes,
    create_store_app,
    normalize,
    resolve_evidence,
)
from agent_trace_normalization.autotuning import HistoryEvidenceError, encode_history, historical_record
from agent_trace_normalization.http import RequestError


def retained_trace():
    return normalize(
        feed(
            "canonical_jsonl",
            "0.1",
            [
                {
                    "schema_version": "0.1",
                    "run_id": "run-1",
                    "event": "run.started",
                    "input": {"scalar": 1e20},
                },
                {
                    "schema_version": "0.1",
                    "run_id": "run-1",
                    "id": "load",
                    "event": "semantic",
                    "type": "CHECKPOINT",
                    "payload": {"event": "harness_loaded", "sha256": "synthetic-hash"},
                },
                {
                    "schema_version": "0.1",
                    "run_id": "run-1",
                    "event": "run.finished",
                    "status": "succeeded",
                    "output": "42",
                },
            ],
        )
    )[0]


def exercise_store(store):
    trace = retained_trace()
    project = f"p-{uuid4()}"
    with ThreadPoolExecutor(max_workers=6) as pool:
        references = list(pool.map(lambda _: store.save(project, trace), range(12)))
    ref = references[0]
    assert all(item == ref for item in references)
    assert canonical_bytes(store.get(ref)) == canonical_bytes(trace)
    event = trace.events[0]
    assert resolve_evidence(store, EvidenceRef(snapshot=ref, event_id=event.event_id)) == event
    with pytest.raises(SnapshotNotFound):
        resolve_evidence(store, EvidenceRef(snapshot=ref, event_id="absent"))
    edited = trace.model_copy(deep=True)
    edited.provenance.normalizer_version = "99.0.0"
    following = store.save(project, edited)
    assert following.trace_id == ref.trace_id and following.snapshot_id != ref.snapshot_id
    assert store.get(ref).provenance.normalizer_version == trace.provenance.normalizer_version
    query = TraceQuery(project_id=project, producer=trace.context.producer, status="succeeded")
    assert [item.ref for item in store.search(query)] == [following, ref]
    assert [item.provenance.normalizer_version for item in store.export(query)] == [
        edited.provenance.normalizer_version,
        trace.provenance.normalizer_version,
    ]
    assert len(store.search(query.model_copy(update={"limit": 1, "offset": 1}))) == 1
    assert store.search(query.model_copy(update={"producer": "absent"})) == []
    assert store.search(query.model_copy(update={"project_id": "foreign"})) == []
    with pytest.raises(SnapshotNotFound):
        store.get(ref.model_copy(update={"project_id": "foreign"}))
    return trace, ref


def test_local_atomic_store(tmp_path):
    store = LocalFileStore(tmp_path)
    exercise_store(store)
    assert len(list(tmp_path.rglob("*.json"))) == 2
    assert not list(tmp_path.rglob(".snapshot-*"))


@pytest.mark.postgres
def test_postgres_jsonb_store():
    dsn = os.environ.get("TRACE_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("TRACE_TEST_POSTGRES_DSN requires a disposable database")
    store = PostgresTraceStore(dsn)
    store.initialize()
    trace, ref = exercise_store(store)
    connect = store._connect
    with connect() as connection:
        stored_type, rows = connection.execute(
            """
            SELECT pg_typeof(payload)::text, count(*) FROM agent_trace_snapshots
            WHERE project_id = %s GROUP BY pg_typeof(payload)
        """,
            (ref.project_id,),
        ).fetchone()
    assert stored_type == "jsonb" and rows == 2
    verify_remote_store(store, trace, ref.project_id)


def verify_remote_store(store, trace, project):
    grants = {
        "full": {project: {"read", "write", "export"}},
        "limited": {project: {"read"}},
        "other": {"some-other-project": {"read", "write", "export"}},
    }
    app = create_store_app(store, BearerProjects(grants))

    def transport(method, url, *, headers, timeout, payload):
        environ = {}
        setup_testing_defaults(environ)
        body = json.dumps(payload).encode()
        environ.update(
            {
                "PATH_INFO": url.removeprefix("https://test.example"),
                "REQUEST_METHOD": method,
                "CONTENT_LENGTH": str(len(body)),
                "HTTP_AUTHORIZATION": headers["Authorization"],
                "wsgi.input": io.BytesIO(body),
            }
        )
        status = []
        response = b"".join(app(environ, lambda code, _: status.append(int(code.split()[0]))))
        if status[0] != 200:
            raise RequestError("test response", status=status[0])
        return json.loads(response)

    def connect(token):
        return RemoteTraceStore("https://test.example", bearer_token=token, transport=transport)

    full, limited, other = (connect(token) for token in ("full", "limited", "other"))
    ref = full.save(project, trace)
    query = TraceQuery(project_id=project, normalizer_version=trace.provenance.normalizer_version)
    assert canonical_bytes(limited.get(ref)) == canonical_bytes(trace)
    assert [result.ref for result in limited.search(query)] == [ref]
    assert [canonical_bytes(item) for item in full.export(query)] == [canonical_bytes(trace)]
    for operation, argument in (
        (other.get, ref),
        (other.search, query),
        (other.export, query),
        (limited.export, query),
    ):
        with pytest.raises(PermissionError, match="denied"):
            operation(argument)
    with pytest.raises(PermissionError):
        limited.save(project, trace)
    with pytest.raises(SnapshotNotFound):
        full.get(ref.model_copy(update={"snapshot_id": "0" * 64}))


def test_remote_client_and_app(tmp_path):
    verify_remote_store(LocalFileStore(tmp_path), retained_trace(), "project")


def test_autotuning_history_uses_existing_loader(tmp_path, monkeypatch):
    dependency = Path(__file__).resolve().parents[2] / "agent-auto-tuning-sdk"
    if not dependency.is_dir():
        pytest.skip("requires the sibling Agent Auto-Tuning SDK checkout")
    monkeypatch.syspath_prepend(str(dependency))
    from agent_auto_tuning.runtime.history import load_history

    trace = retained_trace()
    ref = LocalFileStore(tmp_path / "store").save("training project", trace)
    task = {"id": "task-42", "prompt": "Read fixture"}
    row = historical_record(trace, ref, task=task, harness_sha256="synthetic-hash", stdout="42")
    path = tmp_path / "history.jsonl"
    path.write_text(encode_history([row]), encoding="utf-8")
    assert load_history(path, [task]) == {"task-42": row}
    assert row["source"]["ref"].endswith(ref.snapshot_id)
    with pytest.raises(HistoryEvidenceError, match="matching harness"):
        historical_record(trace, ref, task=task, harness_sha256="mismatch", stdout="42")


@pytest.mark.postgres
def test_postgres_retains_payload_with_embedded_nul():
    dsn = os.environ.get("TRACE_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("TRACE_TEST_POSTGRES_DSN requires a disposable database")
    store = PostgresTraceStore(dsn)
    store.initialize()
    trace = retained_trace()
    trace.output = "a\x00b"
    ref = store.save(f"binary-{uuid4()}", trace)
    assert store.get(ref).output == "a\x00b"
    assert store.export(TraceQuery(project_id=ref.project_id))[0].output == "a\x00b"
