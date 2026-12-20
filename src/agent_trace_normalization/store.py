"""Snapshot storage contracts and an atomic local filesystem implementation."""

import os
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol

from .normalizer import canonical_bytes
from .schema import CanonicalTrace, EvidenceRef, SnapshotMetadata, TraceQuery, TraceSnapshotRef

QUERY_FIELDS = (
    "producer",
    "source_type",
    "source_trace_id",
    "status",
    "schema_version",
    "normalizer_version",
)


class SnapshotNotFound(LookupError):
    pass


class SnapshotIntegrityError(RuntimeError):
    pass


class TraceStore(Protocol):
    def save(self, project_id: str, trace: CanonicalTrace) -> TraceSnapshotRef: ...
    def get(self, ref: TraceSnapshotRef) -> CanonicalTrace: ...
    def search(self, query: TraceQuery) -> list[SnapshotMetadata]: ...
    def export(self, query: TraceQuery) -> list[CanonicalTrace]: ...


def sha256_hex(value):
    return sha256(value).hexdigest()


def snapshot_id(payload):
    return sha256_hex(payload)


def prepare_snapshot(project_id, trace):
    # Revalidate in-place container edits before accepting durable evidence.
    trace = CanonicalTrace.model_validate_json(canonical_bytes(trace))
    payload = canonical_bytes(trace)
    ref = TraceSnapshotRef(project_id=project_id, trace_id=trace.trace_id, snapshot_id=snapshot_id(payload))
    return trace, ref, payload


def verify_snapshot(ref, trace):
    if ref.trace_id != trace.trace_id or ref.snapshot_id != snapshot_id(canonical_bytes(trace)):
        raise SnapshotIntegrityError("snapshot contents do not match their evidence reference")
    return trace


def resolve_evidence(store: TraceStore, ref: EvidenceRef):
    trace = store.get(ref.snapshot)
    for key, items in (("span_id", trace.spans), ("event_id", trace.events)):
        value = getattr(ref, key)
        if value is not None:
            for item in items:
                if getattr(item, key) == value:
                    return item
            raise SnapshotNotFound(value)
    return trace


def snapshot_metadata(ref, trace, created_at):
    return SnapshotMetadata(
        ref=ref,
        created_at=created_at,
        source_time=trace.context.start_time,
        producer=trace.context.producer,
        source_type=trace.provenance.source_type,
        source_trace_id=trace.provenance.source_trace_id,
        status=trace.context.status,
        schema_version=trace.schema_version,
        normalizer_version=trace.provenance.normalizer_version,
    )


class LocalFileStore:
    """One canonical JSON file per snapshot; readers see only atomically published files."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _project(self, project_id):
        return self.root / sha256_hex(project_id.encode("utf-8"))

    def _trace_dir(self, project_id, trace_id):
        return self._project(project_id) / sha256_hex(trace_id.encode("utf-8"))

    def _path(self, ref):
        if len(ref.snapshot_id) != 64 or any(char not in "0123456789abcdef" for char in ref.snapshot_id):
            raise SnapshotNotFound(ref.snapshot_id)
        return self._trace_dir(ref.project_id, ref.trace_id) / f"{ref.snapshot_id}.json"

    def save(self, project_id: str, trace: CanonicalTrace) -> TraceSnapshotRef:
        _, ref, payload = prepare_snapshot(project_id, trace)
        dest = self._path(ref)
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = None
        try:
            with NamedTemporaryFile(dir=dest.parent, prefix=".snapshot-", delete=False) as stream:
                temp = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temp, dest)
            except FileExistsError:
                self.get(ref)
            directory = os.open(dest.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return ref

    def _read(self, path):
        with path.open("rb") as stream:
            payload = stream.read()
            stat = os.fstat(stream.fileno())
        return CanonicalTrace.model_validate_json(payload), datetime.fromtimestamp(stat.st_mtime, UTC)

    def get(self, ref: TraceSnapshotRef) -> CanonicalTrace:
        try:
            trace, _ = self._read(self._path(ref))
        except FileNotFoundError as exc:
            raise SnapshotNotFound(ref.snapshot_id) from exc
        return verify_snapshot(ref, trace)

    def search(self, query: TraceQuery) -> list[SnapshotMetadata]:
        candidates = []
        if query.trace_id:
            paths = self._trace_dir(query.project_id, query.trace_id).glob("*.json")
        else:
            paths = self._project(query.project_id).glob("*/*.json")
        for path in paths:
            trace, created_at = self._read(path)
            ref = TraceSnapshotRef(
                project_id=query.project_id, trace_id=trace.trace_id, snapshot_id=path.stem
            )
            if path != self._path(ref):
                raise SnapshotIntegrityError("snapshot is in the wrong storage directory")
            verify_snapshot(ref, trace)
            metadata = snapshot_metadata(ref, trace, created_at)
            if any(
                getattr(query, field) is not None and getattr(query, field) != getattr(metadata, field)
                for field in QUERY_FIELDS
            ):
                continue
            if query.created_from is not None and created_at < query.created_from:
                continue
            if query.created_before is not None and created_at >= query.created_before:
                continue
            candidates.append(metadata)
        candidates.sort(
            key=lambda item: (item.created_at, item.ref.trace_id, item.ref.snapshot_id), reverse=True
        )
        return candidates[query.offset : query.offset + query.limit]

    def export(self, query: TraceQuery) -> list[CanonicalTrace]:
        return [self.get(metadata.ref) for metadata in self.search(query)]
