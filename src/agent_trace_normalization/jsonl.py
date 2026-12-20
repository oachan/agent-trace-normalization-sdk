"""Read and normalize a JSONL capture with reusable source settings."""

from pathlib import Path

from pydantic import JsonValue

from .normalizer import identifier, normalize
from .schema import CanonicalTrace, SourceType, TraceProducer
from .source import read_jsonl

_FORMAT_VERSIONS = {
    SourceType.CODEX_EXEC_JSONL: "exec-v1",
    SourceType.OPENCODE_JSONL: "exec-v1",
    SourceType.CANONICAL_JSONL: "0.1",
}


class JsonlTraceNormalizer:
    """Normalize JSONL files from an explicitly configured source."""

    def __init__(self, *, source_type: SourceType, producer: TraceProducer, namespace: str) -> None:
        if not isinstance(source_type, SourceType):
            raise TypeError("source_type must be a SourceType")
        if source_type not in _FORMAT_VERSIONS:
            raise ValueError("source_type must identify a supported JSONL source")
        if not isinstance(producer, TraceProducer):
            raise TypeError("producer must be a TraceProducer")
        source_namespace = identifier(namespace)
        if source_namespace is None:
            raise ValueError("namespace must be a non-empty string")
        self._source_type = source_type
        self._producer = producer
        self._namespace = source_namespace

    def normalize_trace(
        self,
        path: str | Path,
        *,
        trace_id: str,
        source_ref: str | None = None,
        source_version: str | None = None,
        single_invocation: bool = False,
        known_input: JsonValue = None,
        known_output: JsonValue = None,
        complete: bool = True,
    ) -> list[CanonicalTrace]:
        """Read a capture with its source ID and any independently known evidence."""
        return normalize(
            read_jsonl(
                path,
                source_type=self._source_type,
                producer=self._producer.value,
                format_version=_FORMAT_VERSIONS[self._source_type],
                source_trace_id=trace_id,
                source_namespace=self._namespace,
                source_ref=source_ref,
                source_version=source_version,
                single_invocation=single_invocation,
                known_input=known_input,
                known_output=known_output,
                complete=complete,
            )
        )
