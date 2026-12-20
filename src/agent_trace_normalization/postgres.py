"""PostgreSQL snapshot store. Install the postgres extra to use it."""

import json

from .schema import CanonicalTrace, SnapshotMetadata, TraceQuery, TraceSnapshotRef
from .store import QUERY_FIELDS, SnapshotNotFound, prepare_snapshot, verify_snapshot

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS agent_trace_snapshots (
    project_id TEXT COLLATE "C" NOT NULL,
    trace_id TEXT COLLATE "C" NOT NULL,
    snapshot_id TEXT COLLATE "C" NOT NULL,
    source_type TEXT NOT NULL,
    source_trace_id TEXT NOT NULL,
    producer TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    normalizer_version TEXT NOT NULL,
    status TEXT NOT NULL,
    source_time TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    payload JSONB NOT NULL,
    PRIMARY KEY (project_id, trace_id, snapshot_id)
);
CREATE INDEX IF NOT EXISTS agent_trace_snapshots_project_created_idx
ON agent_trace_snapshots (project_id, created_at DESC, trace_id DESC, snapshot_id DESC);
CREATE INDEX IF NOT EXISTS agent_trace_snapshots_source_idx
ON agent_trace_snapshots (project_id, source_type, source_trace_id);
"""


class PostgresTraceStore:
    def __init__(self, dsn):
        self.dsn = dsn

    def _connect(self):
        import psycopg

        return psycopg.connect(self.dsn)

    def initialize(self):
        """Create the v0.1 storage objects in the configured database schema."""
        with self._connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(42571, 1)")
            db.execute(SCHEMA_SQL)

    def save(self, project_id: str, trace: CanonicalTrace) -> TraceSnapshotRef:
        trace, ref, payload = prepare_snapshot(project_id, trace)
        content = payload.decode("utf-8")
        # PostgreSQL JSONB cannot represent a NUL in a decoded JSON string.
        # A JSONB string wrapping the serialized object preserves that evidence.
        if "\\u0000" in content:
            content = json.dumps(content, ensure_ascii=False)
        with self._connect() as db:
            cursor = db.execute(
                """
                INSERT INTO agent_trace_snapshots (
                    project_id, trace_id, snapshot_id, source_type, source_trace_id,
                    producer, schema_version, normalizer_version, status, source_time, payload
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT (project_id, trace_id, snapshot_id) DO NOTHING
                RETURNING snapshot_id
            """,
                (
                    ref.project_id,
                    ref.trace_id,
                    ref.snapshot_id,
                    trace.provenance.source_type.value,
                    trace.provenance.source_trace_id,
                    trace.context.producer,
                    trace.schema_version,
                    trace.provenance.normalizer_version,
                    trace.context.status,
                    trace.context.start_time,
                    content,
                ),
            )
            if cursor.fetchone() is None:
                self._get(db, ref)
        return ref

    def _get(self, db, ref):
        row = db.execute(
            """
            SELECT payload::text FROM agent_trace_snapshots
            WHERE project_id = %s AND trace_id = %s AND snapshot_id = %s
        """,
            (ref.project_id, ref.trace_id, ref.snapshot_id),
        ).fetchone()
        if row is None:
            raise SnapshotNotFound(ref.snapshot_id)
        return self._decode(ref, row[0])

    def _decode(self, ref, payload):
        if payload.startswith('"'):
            payload = json.loads(payload)
        return verify_snapshot(ref, CanonicalTrace.model_validate_json(payload))

    def get(self, ref: TraceSnapshotRef) -> CanonicalTrace:
        with self._connect() as db:
            return self._get(db, ref)

    def _select(self, db, query, *, include_payload=False):
        from psycopg import sql

        conditions = [sql.SQL("project_id = %s")]
        params = [query.project_id]
        for name in ("trace_id", *QUERY_FIELDS):
            value = getattr(query, name)
            if value is not None:
                conditions.append(sql.SQL("{} = %s").format(sql.Identifier(name)))
                params.append(str(value))
        if query.created_from is not None:
            conditions.append(sql.SQL("created_at >= %s"))
            params.append(query.created_from)
        if query.created_before is not None:
            conditions.append(sql.SQL("created_at < %s"))
            params.append(query.created_before)
        columns = (
            sql.SQL("trace_id, snapshot_id, payload::text")
            if include_payload
            else sql.SQL(
                "trace_id, snapshot_id, created_at, source_time, producer, source_type, "
                "source_trace_id, status, schema_version, normalizer_version"
            )
        )
        statement = sql.SQL("""
            SELECT {} FROM agent_trace_snapshots
            WHERE {}
            ORDER BY created_at DESC, trace_id DESC, snapshot_id DESC
            LIMIT %s OFFSET %s
        """).format(columns, sql.SQL(" AND ").join(conditions))
        for trace_id, snapshot_id, *data in db.execute(statement, (*params, query.limit, query.offset)):
            ref = TraceSnapshotRef(project_id=query.project_id, trace_id=trace_id, snapshot_id=snapshot_id)
            yield ref, data

    def search(self, query: TraceQuery):
        keys = ("created_at", "source_time", *QUERY_FIELDS)
        with self._connect() as db:
            return [
                SnapshotMetadata(ref=ref, **dict(zip(keys, data, strict=True)))
                for ref, data in self._select(db, query)
            ]

    def export(self, query: TraceQuery):
        with self._connect() as db:
            return [self._decode(ref, data[0]) for ref, data in self._select(db, query, include_payload=True)]
