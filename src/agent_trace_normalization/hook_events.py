"""Canonical JSONL emission and reconstruction."""

import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from pydantic import ValidationError

from .normalizer import TraceBuilder, identifier, object_value, record_id, status, timestamp
from .schema import Coverage, LinkEndpoint, Provenance, TraceLink

SEMANTIC_EVENTS = {
    "ERROR",
    "RETRY",
    "PLAN_UPDATE",
    "STATE_UPDATE",
    "CONTEXT_COMPACTION",
    "PERMISSION_DECISION",
    "CHECKPOINT",
    "MESSAGE",
    "FILE_CHANGE",
    "REASONING_SUMMARY",
    "OTHER",
}


class CanonicalEventWriter:
    """Append observations from a single process to a private JSONL capture file."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = Lock()

    def emit(self, event, run_id, **fields):
        import os

        data = {
            "schema_version": "0.1",
            "event": event,
            "run_id": run_id,
            "timestamp": datetime.now(UTC).isoformat(),
            **fields,
        }
        line = json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n"
        with self._lock:
            fd = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as stream:
                stream.write(line)


def _reference_endpoint(builder, data):
    external_trace_id = identifier(data.get("trace_id"))
    if external_trace_id == builder.trace_id:
        external_trace_id = None
    span_id = identifier(data.get("span_id"))
    event_id = identifier(data.get("event_id"))
    return LinkEndpoint(
        trace_id=external_trace_id,
        span_id=builder.span_id(span_id) if span_id and not external_trace_id else span_id,
        event_id=builder.event_id(event_id) if event_id and not external_trace_id else event_id,
    )


def _group_trace(raw, run_id, records):
    starts = [record for record in records if record.data.get("event") == "run.started"]
    ends = [record for record in records if record.data.get("event") == "run.finished"]
    session_ids = {identifier(record.data.get("session_id")) for record in records} - {None}
    session_id = next(iter(session_ids)) if len(session_ids) == 1 else None
    reliable = bool(run_id and len(starts) == 1)
    builder = TraceBuilder(
        raw,
        "run" if reliable else "session" if session_id else "unknown",
        [run_id, session_id],
        run_id=run_id if reliable else None,
        session_id=session_id,
    )
    if reliable:
        start = starts[0]
        builder.input = start.data.get("input")
        builder.context.start_time = timestamp(start.data.get("timestamp"))
        if len(ends) == 1 and (
            start.sequence is None or ends[0].sequence is None or start.sequence < ends[0].sequence
        ):
            end = ends[0]
            builder.output = end.data.get("output")
            ended = timestamp(end.data.get("timestamp"))
            if not ended or not builder.context.start_time or ended >= builder.context.start_time:
                builder.context.end_time = ended
            else:
                builder.diagnostic("invalid_run_end_time", end)
            builder.context.status = status(end.data.get("status"))
        else:
            builder.diagnostic("missing_or_ambiguous_run_finish", start)
    elif run_id:
        builder.diagnostic("missing_or_ambiguous_run_start", source_id=run_id)
    for record in records:
        row = record.data
        event = row.get("event")
        source_id = record_id(record)
        if event in ("run.started", "run.finished"):
            continue
        try:
            if event == "span":
                kind = identifier(row.get("type"))
                builder.span(
                    source_id,
                    kind,
                    row.get("name"),
                    object_value(row.get("payload")),
                    record=record,
                    parent=identifier(row.get("parent_id")),
                    origin="observed",
                    start_time=timestamp(row.get("start_time")),
                    end_time=timestamp(row.get("end_time")),
                    status=status(row.get("status")),
                    attributes=object_value(row.get("attributes")),
                    coverage=Coverage.model_validate(row.get("coverage", {})),
                    error=row.get("error"),
                )
            elif event == "semantic" and identifier(row.get("type")) in SEMANTIC_EVENTS:
                builder.event(
                    record,
                    row["type"],
                    object_value(row.get("payload")),
                    source_id=source_id,
                    parent=identifier(row.get("span_id")),
                    time=timestamp(row.get("timestamp")),
                    origin="observed",
                )
            elif event == "link":
                builder.links.append(
                    TraceLink(
                        type=row.get("type"),
                        source=_reference_endpoint(builder, object_value(row.get("source"))),
                        target=_reference_endpoint(builder, object_value(row.get("target"))),
                        provenance=Provenance(source_id=source_id),
                    )
                )
            else:
                builder.unknown(record)
        except ValidationError:
            builder.unknown(record, "invalid_canonical_event")
    return builder.finish()


def normalize_canonical(raw):
    groups = defaultdict(list)
    for record in raw.records:
        valid_version = record.data.get("schema_version") == "0.1"
        key = identifier(record.data.get("run_id")) if valid_version else None
        groups[key].append(
            record
            if valid_version
            else record.model_copy(
                update={
                    "data": {
                        "event": "unsupported_event_version",
                        "unparsed": record.data,
                    }
                }
            )
        )
    return [_group_trace(raw, run_id, records) for run_id, records in groups.items()]
