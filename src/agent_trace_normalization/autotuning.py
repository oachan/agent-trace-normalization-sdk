"""Upper-layer bridge for Agent Auto-Tuning's historical trace_jsonl format."""

import json
from hashlib import sha256
from urllib.parse import quote

from .schema import CanonicalTrace, TraceSnapshotRef
from .store import verify_snapshot


class HistoryEvidenceError(ValueError):
    """The run is missing evidence required by the historical loader."""


def historical_record(
    trace: CanonicalTrace,
    snapshot: TraceSnapshotRef,
    *,
    task: dict,
    harness_sha256: str,
    stdout: str,
) -> dict:
    """Combine retained canonical evidence with the caller's task and captured stdout."""
    verify_snapshot(snapshot, trace)
    run_id = trace.context.run_id
    task_id = task.get("id")
    if trace.context.scope != "run" or not run_id:
        raise HistoryEvidenceError("historical import requires a source-supported run ID")
    if not isinstance(task_id, str) or not task_id.strip() or not isinstance(stdout, str):
        raise HistoryEvidenceError("historical import requires a task ID and captured stdout")
    loads = [
        event
        for event in trace.events
        if event.type == "CHECKPOINT" and event.payload.get("event") == "harness_loaded"
    ]
    if (
        not isinstance(harness_sha256, str)
        or not harness_sha256
        or len(loads) != 1
        or loads[0].payload.get("sha256") != harness_sha256
    ):
        raise HistoryEvidenceError(
            "historical import requires one observed matching harness_loaded checkpoint"
        )
    serialized_task = json.dumps(task, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    reference = "/".join(
        quote(part, safe="") for part in (snapshot.project_id, snapshot.trace_id, snapshot.snapshot_id)
    )
    evidence = [*trace.spans, *trace.events]
    evidence.sort(key=lambda item: (item.sequence is None, item.sequence or 0))
    events = []
    for item in evidence:
        if item is loads[0]:
            events.append(
                {
                    "event": "harness_loaded",
                    "run_id": run_id,
                    "step_id": f"event:{item.event_id}",
                    "sha256": harness_sha256,
                }
            )
        else:
            is_span = hasattr(item, "span_id") and not hasattr(item, "event_id")
            kind = "span" if is_span else "event"
            step_id = item.span_id if is_span else item.event_id
            events.append(
                {
                    "event": f"canonical_{kind}",
                    "run_id": run_id,
                    "step_id": f"{kind}:{step_id}",
                    "evidence": item.model_dump(mode="json"),
                }
            )
    return {
        "task_id": task_id,
        "task_sha256": sha256(serialized_task).hexdigest(),
        "harness_sha256": harness_sha256,
        "run_id": run_id,
        "source": {"provider": trace.provenance.producer, "ref": f"canonical-trace:{reference}"},
        "stdout": stdout,
        "events": events,
    }


def encode_history(records) -> str:
    """Serialize one provider batch and enforce the loader's ID constraints."""
    rows = list(records)
    if not rows:
        raise HistoryEvidenceError("historical batch requires at least one record")
    if len({row["source"]["provider"] for row in rows}) != 1:
        raise HistoryEvidenceError("historical batch must use one source provider")
    for field in ("task_id", "run_id"):
        if len({row[field] for row in rows}) != len(rows):
            raise HistoryEvidenceError(f"historical batch contains duplicate {field}")
    return "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows)
