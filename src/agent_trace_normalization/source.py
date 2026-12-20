"""Source records and a best-effort JSONL file reader."""

import json
from pathlib import Path

from pydantic import Field, JsonValue, model_validator

from .schema import Contract, Diagnostic, Identifier, JsonMap, SequenceNumber, SourceType


class SourceError(ValueError):
    """A source cannot be read or uses an unsupported dialect."""


class SourceRecord(Contract):
    sequence: SequenceNumber | None = None
    data: JsonMap


class RawTrace(Contract):
    source_type: SourceType
    producer: Identifier
    format_version: Identifier
    source_version: Identifier | None = None
    source_trace_id: Identifier
    source_namespace: Identifier
    source_ref: Identifier | None = None
    records: list[SourceRecord]
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    complete: bool = True
    single_invocation: bool = False
    known_input: JsonValue = None
    known_output: JsonValue = None
    metadata: JsonMap = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_source(self):
        if self.source_type == SourceType.LANGFUSE and self.single_invocation:
            raise ValueError("use explicit Langfuse run evidence in source metadata")
        return self


def reject_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def read_jsonl(
    path: str | Path,
    *,
    source_type: SourceType,
    producer: str,
    format_version: str,
    source_trace_id: str,
    source_namespace: str,
    source_ref: str | None = None,
    source_version: str | None = None,
    single_invocation: bool = False,
    known_input: JsonValue = None,
    known_output: JsonValue = None,
    complete: bool = True,
) -> RawTrace:
    """Read JSONL with physical line positions and isolated bad-row diagnostics."""
    records = []
    diagnostics = []
    try:
        with Path(path).open("rb") as source:
            for line_number, line in enumerate(source, 1):
                if not line.strip():
                    continue
                try:
                    data = json.loads(line, parse_constant=reject_constant)
                    if not isinstance(data, dict):
                        raise TypeError("expected a JSON object")
                    records.append(SourceRecord(sequence=line_number, data=data))
                except (ValueError, TypeError, RecursionError):
                    diagnostics.append(Diagnostic(code="invalid_jsonl_row", sequence=line_number))
    except OSError as exc:
        raise SourceError(f"cannot read JSONL source: {path}") from exc
    return RawTrace(
        source_type=source_type,
        producer=producer,
        format_version=format_version,
        source_trace_id=source_trace_id,
        source_namespace=source_namespace,
        source_ref=source_ref,
        source_version=source_version,
        records=records,
        diagnostics=diagnostics,
        complete=complete and not diagnostics,
        single_invocation=single_invocation,
        known_input=known_input,
        known_output=known_output,
    )
