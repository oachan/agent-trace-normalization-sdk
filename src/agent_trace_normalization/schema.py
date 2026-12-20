"""Versioned, framework-independent trace and evidence contracts."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

SCHEMA_VERSION = "0.1"
NORMALIZER_VERSION = "0.1.1"

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
JsonMap = dict[str, JsonValue]
SequenceNumber = Annotated[int, Field(ge=0)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, validate_assignment=True)


class TraceProducer(StrEnum):
    DEEP_AGENTS = "deepagents"
    OPENCODE = "opencode"
    CODEX = "codex"


class SourceType(StrEnum):
    LANGFUSE = "langfuse"
    OPENCODE_JSONL = "opencode_jsonl"
    CODEX_EXEC_JSONL = "codex_exec_jsonl"
    CANONICAL_JSONL = "canonical_jsonl"


class CoverageStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"
    REDACTED = "redacted"
    NOT_APPLICABLE = "not_applicable"


class Diagnostic(Contract):
    code: Identifier
    source_id: Identifier | None = None
    sequence: SequenceNumber | None = None
    field: str | None = None


class Coverage(Contract):
    capabilities: dict[str, CoverageStatus] = Field(default_factory=dict)
    fields: dict[str, CoverageStatus] = Field(default_factory=dict)
    parsing: Literal["parsed", "partial", "unparsed"] = "parsed"


class Provenance(Contract):
    source_id: Identifier | None = None
    origin: Literal["observed", "derived"] = "observed"
    field_origins: dict[str, Literal["observed", "derived"]] = Field(default_factory=dict)


class TraceProvenance(Contract):
    source_type: SourceType
    producer: Identifier
    source_namespace: Identifier
    source_trace_id: Identifier
    format_version: Identifier
    source_version: Identifier | None = None
    normalizer_version: Identifier = NORMALIZER_VERSION
    source_ref: Identifier | None = None


class MessagePart(Contract):
    type: Literal["text", "tool_call", "tool_result", "json", "media_ref", "other"]
    content: JsonValue = None
    call_id: Identifier | None = None
    name: Identifier | None = None
    arguments: JsonValue = None
    parsing: Literal["parsed", "partial", "unparsed"] = "parsed"


class Message(Contract):
    role: Literal["system", "developer", "user", "assistant", "tool", "other"]
    parts: list[MessagePart]
    source_role: str | None = None
    name: str | None = None


TraceContent = list[Message] | JsonValue
Status = Literal["unknown", "running", "succeeded", "failed", "cancelled"]


class TraceContext(Contract):
    scope: Literal["run", "session", "unknown"]
    producer: Identifier
    run_id: Identifier | None = None
    session_id: Identifier | None = None
    start_time: AwareDatetime | None = None
    end_time: AwareDatetime | None = None
    status: Status = "unknown"
    usage: JsonMap | None = None


class ErrorInfo(Contract):
    message: str | None = None
    code: str | None = None


class AgentPayload(Contract):
    kind: Literal["AGENT"] = "AGENT"
    agent_name: str | None = None
    agent_id: str | None = None
    agent_version: str | None = None
    invocation_type: Literal["root", "subagent", "unknown"] = "unknown"
    task_input: TraceContent = None
    result: TraceContent = None
    harness_ref: JsonValue = None
    skill_refs: list[JsonValue] = Field(default_factory=list)
    session_id: str | None = None
    usage: JsonMap | None = None


class ModelPayload(Contract):
    kind: Literal["MODEL"] = "MODEL"
    provider: str | None = None
    model: str | None = None
    model_parameters: JsonMap | None = None
    system_instructions: TraceContent = None
    input_messages: list[Message] | None = None
    output_messages: list[Message] | None = None
    output_candidates: list[list[Message]] | None = None
    tool_definitions: list[JsonValue] | None = None
    finish_reason: str | None = None
    usage: JsonMap | None = None


class ToolPayload(Contract):
    kind: Literal["TOOL"] = "TOOL"
    call_id: Identifier | None = None
    tool_name: str | None = None
    tool_definition_ref: JsonValue = None
    arguments: JsonValue = None
    result: JsonValue = None
    attempt: SequenceNumber | None = None
    execution_metadata: JsonMap = Field(default_factory=dict)
    artifact_refs: list[JsonValue] = Field(default_factory=list)


class StateChange(Contract):
    path: Identifier
    before: JsonValue = None
    after: JsonValue = None


class MiddlewarePayload(Contract):
    kind: Literal["MIDDLEWARE"] = "MIDDLEWARE"
    middleware_name: str | None = None
    hook: str | None = None
    operation: str | None = None
    state_changes: list[StateChange] = Field(default_factory=list)
    configuration_ref: JsonValue = None
    state_snapshot_ref: JsonValue = None


class WorkflowPayload(Contract):
    kind: Literal["WORKFLOW"] = "WORKFLOW"
    node_name: str | None = None
    input: TraceContent = None
    output: TraceContent = None
    state_changes: list[StateChange] = Field(default_factory=list)
    next_node: str | None = None
    state_snapshot_ref: JsonValue = None


class RetrievalPayload(Contract):
    kind: Literal["RETRIEVAL"] = "RETRIEVAL"
    query: JsonValue = None
    documents: JsonValue = None


class StepPayload(Contract):
    kind: Literal["STEP"] = "STEP"
    input: TraceContent = None
    output: TraceContent = None
    usage: JsonMap | None = None


class OtherPayload(Contract):
    kind: Literal["OTHER"] = "OTHER"
    source_type: str | None = None
    unparsed: JsonValue = None


SpanPayload = Annotated[
    AgentPayload
    | ModelPayload
    | ToolPayload
    | MiddlewarePayload
    | WorkflowPayload
    | RetrievalPayload
    | StepPayload
    | OtherPayload,
    Field(discriminator="kind"),
]


class TraceSpan(Contract):
    span_id: Identifier
    parent_span_id: Identifier | None = None
    type: Literal["AGENT", "MODEL", "TOOL", "MIDDLEWARE", "WORKFLOW", "RETRIEVAL", "STEP", "OTHER"]
    name: Identifier
    sequence: SequenceNumber | None = None
    start_time: AwareDatetime | None = None
    end_time: AwareDatetime | None = None
    status: Status = "unknown"
    error: ErrorInfo | None = None
    payload: SpanPayload
    attributes: JsonMap = Field(default_factory=dict)
    provenance: Provenance
    coverage: Coverage = Field(default_factory=Coverage)

    @model_validator(mode="after")
    def validate_payload(self):
        if self.type != self.payload.kind:
            raise ValueError("span type and payload kind disagree")
        if self.start_time and self.end_time and self.end_time < self.start_time:
            raise ValueError("span ends before it starts")
        return self


EventType = Literal[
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
]


class TraceEvent(Contract):
    event_id: Identifier
    span_id: Identifier | None = None
    type: EventType
    timestamp: AwareDatetime | None = None
    sequence: SequenceNumber | None = None
    payload: JsonMap = Field(default_factory=dict)
    attributes: JsonMap = Field(default_factory=dict)
    provenance: Provenance
    coverage: Coverage = Field(default_factory=Coverage)


class SourceAnchor(Contract):
    source_namespace: Identifier
    source_type: SourceType
    kind: Literal["session", "run"]
    source_id: Identifier


class LinkEndpoint(Contract):
    span_id: Identifier | None = None
    event_id: Identifier | None = None
    trace_id: Identifier | None = None
    source_anchor: SourceAnchor | None = None

    @model_validator(mode="after")
    def validate_target(self):
        if self.source_anchor:
            if self.trace_id or self.span_id or self.event_id:
                raise ValueError("a source anchor is distinct from a canonical endpoint")
        elif bool(self.span_id) == bool(self.event_id) and (self.span_id or not self.trace_id):
            raise ValueError("endpoint requires one span, event, or external trace")
        return self


class TraceLink(Contract):
    type: Literal["TRIGGERED_BY", "RETRY_OF", "DELEGATED_BY", "CONSUMES", "RELATED"]
    source: LinkEndpoint
    target: LinkEndpoint
    provenance: Provenance


class CanonicalTrace(Contract):
    schema_version: Literal["0.1"] = SCHEMA_VERSION
    trace_id: Identifier
    context: TraceContext
    input: TraceContent = None
    output: TraceContent = None
    spans: list[TraceSpan] = Field(default_factory=list)
    events: list[TraceEvent] = Field(default_factory=list)
    links: list[TraceLink] = Field(default_factory=list)
    provenance: TraceProvenance
    coverage: Coverage = Field(default_factory=Coverage)
    diagnostics: list[Diagnostic] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_relationships(self):
        if self.context.producer != self.provenance.producer:
            raise ValueError("context and provenance producers disagree")
        if (
            self.context.start_time
            and self.context.end_time
            and self.context.end_time < self.context.start_time
        ):
            raise ValueError("trace ends before it starts")
        spans = {span.span_id: span.parent_span_id for span in self.spans}
        events = {event.event_id for event in self.events}
        if len(spans) != len(self.spans) or len(events) != len(self.events):
            raise ValueError("duplicate span or event ID")
        visited = set()
        for start in spans:
            path = set()
            current = start
            while current is not None and current not in visited:
                if current in path or current not in spans:
                    raise ValueError("cyclic or missing span parent")
                path.add(current)
                current = spans[current]
            visited.update(path)
        for event in self.events:
            if event.span_id is not None and event.span_id not in spans:
                raise ValueError("event references an unknown span")
        for link in self.links:
            for endpoint in (link.source, link.target):
                if endpoint.source_anchor or endpoint.trace_id not in (None, self.trace_id):
                    continue
                if endpoint.span_id not in spans and endpoint.event_id not in events:
                    raise ValueError("link references an unknown local endpoint")
        return self


class TraceSnapshotRef(Contract):
    project_id: Identifier
    trace_id: Identifier
    snapshot_id: Identifier


class EvidenceRef(Contract):
    snapshot: TraceSnapshotRef
    span_id: Identifier | None = None
    event_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_reference(self):
        if self.span_id and self.event_id:
            raise ValueError("a reference points to a trace, span, or event")
        return self


class TraceQuery(Contract):
    project_id: Identifier
    trace_id: Identifier | None = None
    producer: Identifier | None = None
    source_type: SourceType | None = None
    source_trace_id: Identifier | None = None
    status: Status | None = None
    schema_version: Identifier | None = None
    normalizer_version: Identifier | None = None
    created_from: AwareDatetime | None = None
    created_before: AwareDatetime | None = None
    limit: Annotated[int, Field(gt=0, le=1000)] = 100
    offset: SequenceNumber = 0

    @model_validator(mode="after")
    def validate_window(self):
        if self.created_from and self.created_before and self.created_from >= self.created_before:
            raise ValueError("created_from must precede created_before")
        return self


class SnapshotMetadata(Contract):
    ref: TraceSnapshotRef
    created_at: AwareDatetime
    source_time: datetime | None = None
    producer: Identifier
    source_type: SourceType
    source_trace_id: Identifier
    status: Status
    schema_version: Identifier
    normalizer_version: Identifier
