"""Normalize observations supplied by the caller's Langfuse integration."""

import json
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from pydantic import BaseModel, JsonValue, ValidationError

from .normalizer import (
    TraceBuilder,
    field_status,
    has_unparsed_parts,
    identifier,
    messages,
    normalize,
    object_value,
    status,
    timestamp,
)
from .schema import CanonicalTrace, Diagnostic, TraceProducer
from .source import RawTrace, SourceError, SourceRecord, reject_constant

if TYPE_CHECKING:
    from langfuse import Langfuse

_OBSERVATION_FIELDS = "core,basic,time,io,metadata,model,usage,trace_context"


class LangfuseTraceNormalizer:
    """Read and normalize a known trace using the caller's official Langfuse client."""

    def __init__(self, *, client: "Langfuse", producer: TraceProducer, namespace: str) -> None:
        if not isinstance(producer, TraceProducer):
            raise TypeError("producer must be a TraceProducer")
        source_namespace = identifier(namespace)
        if source_namespace is None:
            raise ValueError("namespace must be a non-empty string")
        self._client = client
        self._producer = producer
        self._namespace = source_namespace

    def normalize_trace(self, trace_id: str) -> list[CanonicalTrace]:
        """Read all observation pages for a trace before normalizing it."""
        source_trace_id = identifier(trace_id)
        if source_trace_id is None:
            raise ValueError("trace_id must be a non-empty string")

        observations = []
        cursor = None
        seen_cursors = set()
        while True:
            page = self._client.api.observations.get_many(
                trace_id=source_trace_id,
                fields=_OBSERVATION_FIELDS,
                limit=100,
                cursor=cursor,
            )
            observations.extend(page.data)
            cursor = page.meta.cursor
            if cursor is None:
                break
            if not cursor or cursor in seen_cursors:
                raise SourceError("invalid or repeated Langfuse observation cursor")
            seen_cursors.add(cursor)

        return normalize_langfuse_observations(
            observations,
            trace_id=source_trace_id,
            producer=self._producer.value,
            source_namespace=self._namespace,
            complete=True,
        )


def normalize_langfuse_observations(
    observations: Iterable[Mapping[str, JsonValue] | BaseModel],
    *,
    trace_id: str,
    producer: str,
    source_namespace: str,
    api_version: str = "2",
    source_version: str | None = None,
    source_ref: str | None = None,
    complete: bool = False,
) -> list[CanonicalTrace]:
    """Normalize one trace's SDK observation models or wire-format objects.

    Set complete only when the supplied observations cover the entire trace.
    """
    records = []
    for observation in observations:
        data = (
            observation.model_dump(mode="json", by_alias=True, exclude_unset=True)
            if isinstance(observation, BaseModel)
            else dict(observation)
        )
        if data.get("traceId") not in (None, trace_id):
            raise SourceError("observations must belong to the requested Langfuse trace")
        records.append(SourceRecord(data=data))
    return normalize(
        RawTrace(
            source_type="langfuse",
            producer=producer,
            source_trace_id=trace_id,
            source_namespace=source_namespace,
            format_version=api_version,
            source_version=source_version,
            source_ref=source_ref,
            complete=complete,
            records=records,
        )
    )


def _decode_io(value, format_version):
    # V2 can return plain scalar text, including strings such as "42" and "true".
    if format_version in ("2", "v2") and isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            return json.loads(value, parse_constant=reject_constant)
        except (ValueError, RecursionError):
            return value
    return value


def _observation_type(data, *, is_root=False):
    native = identifier(data.get("type"))
    metadata = object_value(data.get("metadata"))
    claim = metadata.get("canonical_span_type")
    supported = ("AGENT", "MODEL", "TOOL", "MIDDLEWARE", "WORKFLOW", "RETRIEVAL", "STEP", "OTHER")
    if native in ("AGENT", "CHAIN", "SPAN") and claim in supported:
        return claim
    if (
        is_root
        and native == "CHAIN"
        and metadata.get("ls_integration") == "deepagents"
        and metadata.get("is_langchain_root") is True
        and not metadata.get("langgraph_node")
        and data.get("parentObservationId") is None
    ):
        return "AGENT"
    # LangChain tags some Deep Agents graph callbacks as AGENT. Structured
    # LangGraph metadata identifies these observations as graph-node executions.
    if (
        native in ("AGENT", "CHAIN")
        and metadata.get("ls_integration") == "deepagents"
        and identifier(metadata.get("langgraph_node"))
        and isinstance(metadata.get("langgraph_path"), list)
    ):
        return "WORKFLOW"
    known = {"GENERATION": "MODEL", "AGENT": "AGENT", "TOOL": "TOOL", "RETRIEVER": "RETRIEVAL"}
    if native in known:
        return known[native]
    if claim in supported:
        return claim
    return "OTHER"


def _observation(builder, record, observation_id, invocation):
    data = record.data
    metadata = object_value(data.get("metadata"))
    kind = _observation_type(data, is_root=invocation == "root")
    source_input = _decode_io(data.get("input"), builder.raw.format_version)
    source_output = _decode_io(data.get("output"), builder.raw.format_version)
    parent = identifier(data.get("parentObservationId"))
    usage = object_value(data.get("usageDetails", data.get("usage"))) or None
    is_opencode = builder.raw.producer.casefold() == TraceProducer.OPENCODE
    fields = {}
    unparsed = {}
    partial_messages = False
    if kind == "MODEL":
        input_messages = messages(source_input)
        output_messages = messages(source_output)
        candidates = None
        if isinstance(source_output, dict) and isinstance(source_output.get("choices"), list):
            raw_choices = source_output["choices"]
            converted = [messages(object_value(choice).get("message")) for choice in raw_choices]
            if converted and all(candidate is not None for candidate in converted):
                candidates = converted
        embedded_tools = source_input.get("tools") if isinstance(source_input, dict) else None
        if is_opencode and isinstance(source_input, list):
            embedded_tools = next(
                (
                    item["tools"]
                    for item in source_input
                    if isinstance(item, dict) and isinstance(item.get("tools"), list)
                ),
                None,
            )
        payload = {
            "provider": identifier(
                data.get("provider")
                or (metadata.get("providerID") if is_opencode else metadata.get("ls_provider"))
            ),
            "model": identifier(data.get("model") or data.get("providedModelName")),
            "input_messages": input_messages,
            "output_messages": output_messages,
            "output_candidates": candidates,
            "usage": usage,
            "model_parameters": object_value(data.get("modelParameters")) or None,
            "tool_definitions": embedded_tools if isinstance(embedded_tools, list) else None,
            "finish_reason": identifier(
                data.get("finishReason") or (metadata.get("finish") if is_opencode else None)
            ),
        }
        for name, original, parsed in (
            ("input", source_input, input_messages),
            ("output", source_output, output_messages or candidates),
        ):
            field = f"payload.{name}_messages"
            partial = (
                has_unparsed_parts(parsed)
                if parsed is not candidates
                else any(has_unparsed_parts(candidate) for candidate in candidates or ())
            )
            partial_messages = partial_messages or partial
            if name == "output" and candidates and output_messages is None:
                field = "payload.output_candidates"
            fields[field] = field_status(
                original,
                complete=(
                    builder.raw.complete
                    and metadata.get(f"canonical_{name}_complete") is True
                    and parsed is not None
                    and not partial
                ),
            )
            if metadata.get(f"canonical_{name}_redacted") is True:
                fields[field] = "redacted"
            elif original is not None and parsed is None:
                unparsed[name] = original
        fields["payload.tool_definitions"] = field_status(payload["tool_definitions"])
    elif kind == "AGENT":
        payload = {
            "agent_name": identifier(data.get("name")),
            "invocation_type": invocation,
            "task_input": source_input,
            "result": source_output,
            "usage": usage,
            "session_id": identifier(data.get("sessionId")),
        }
    elif kind == "TOOL":
        call_id = identifier(metadata.get("tool_call_id"))
        if is_opencode:
            call_id = call_id or identifier(metadata.get("callID"))
        output = object_value(source_output)
        call_id = call_id or identifier(output.get("tool_call_id"))
        if (
            call_id
            and output.get("role", output.get("type")) == "tool"
            and output.get("tool_call_id") == call_id
            and "content" in output
        ):
            source_output = output["content"]
        payload = {
            "tool_name": identifier(data.get("name")),
            "call_id": call_id,
            "arguments": source_input,
            "result": source_output,
        }
    elif kind == "RETRIEVAL":
        payload = {"query": source_input, "documents": source_output}
    elif kind == "MIDDLEWARE":
        payload = {
            "operation": identifier(metadata.get("canonical_operation")),
            "middleware_name": identifier(data.get("name")),
        }
    elif kind == "WORKFLOW":
        payload = {
            "node_name": identifier(metadata.get("langgraph_node")) or identifier(data.get("name")),
            "input": source_input,
            "output": source_output,
        }
    elif kind == "STEP":
        payload = {"input": source_input, "output": source_output, "usage": usage}
    else:
        payload = {"source_type": identifier(data.get("type")), "unparsed": data}
    if kind != "MODEL":
        fields.update(
            {
                name: field_status(value)
                for name, value in (("input", source_input), ("output", source_output))
            }
        )
    attributes = {"observation_type": data.get("type"), "metadata": metadata}
    if unparsed:
        attributes["unparsed_io"] = unparsed
    level = data.get("level")
    parsing = "unparsed" if kind == "OTHER" else "partial" if unparsed or partial_messages else "parsed"
    builder.span(
        observation_id,
        kind,
        data.get("name"),
        payload,
        parent=parent,
        record=record,
        origin="observed",
        start_time=timestamp(data.get("startTime")),
        end_time=timestamp(data.get("endTime")),
        status=status(data.get("status") or level),
        error={"message": data.get("statusMessage")}
        if level == "ERROR" and isinstance(data.get("statusMessage"), str)
        else None,
        attributes=attributes,
        coverage={"fields": fields, "parsing": parsing},
    )


def normalize_langfuse(raw):
    records = {}
    invalid = []
    diagnostics = []
    for record in raw.records:
        observation_id = identifier(record.data.get("id"))
        if not observation_id or record.data.get("traceId", raw.source_trace_id) != raw.source_trace_id:
            invalid.append(record)
            continue
        previous = records.get(observation_id)
        if previous and record.data != previous.data:
            diagnostics.append(Diagnostic(code="conflicting_langfuse_observation", source_id=observation_id))
            record = min((record, previous), key=lambda row: json.dumps(row.data, sort_keys=True))
        records[observation_id] = record
    if diagnostics:
        raw = raw.model_copy(update={"diagnostics": [*raw.diagnostics, *diagnostics], "complete": False})
    roots = set()
    for key, record in records.items():
        row = record.data
        claim = object_value(row.get("metadata")).get("canonical_invocation_type")
        is_root = (
            claim == "root"
            or row.get("isRootObservation") is True
            or (raw.complete and "parentObservationId" in row and row["parentObservationId"] is None)
        )
        if is_root and _observation_type(row, is_root=True) == "AGENT":
            roots.add(key)
    groups = {root: [] for root in sorted(roots)}
    residual = []
    owners = dict.fromkeys(roots)
    for root in roots:
        owners[root] = root
    for key in sorted(records):
        chain = set()
        cursor = key
        while cursor in records and cursor not in chain and cursor not in owners:
            chain.add(cursor)
            cursor = identifier(records[cursor].data.get("parentObservationId"))
        root = owners.get(cursor)
        owners.update(dict.fromkeys(chain, root))
        group = groups[root] if root else residual
        group.append((key, records[key]))
    traces = []
    for root, group in [*groups.items(), (None, residual)]:
        if not group and (root or not invalid):
            continue
        session_ids = {identifier(record.data.get("sessionId")) for _, record in group} - {None}
        session_id = next(iter(session_ids)) if len(session_ids) == 1 else None
        explicit_run = raw.metadata.get("single_run") is True and not roots
        scope = "run" if root or explicit_run else "session" if session_id else "unknown"
        builder = TraceBuilder(raw, scope, root or raw.source_trace_id, run_id=root, session_id=session_id)
        if root:
            root_row = records[root].data
            builder.input = _decode_io(root_row.get("input"), raw.format_version)
            builder.output = _decode_io(root_row.get("output"), raw.format_version)
            start, end = timestamp(root_row.get("startTime")), timestamp(root_row.get("endTime"))
            builder.context.start_time = start
            builder.context.end_time = end if end is None or start is None or end >= start else None
            builder.context.status = status(root_row.get("status") or root_row.get("level"))
        for key, record in group:
            invocation = "root" if key == root else "subagent" if root else "unknown"
            try:
                _observation(builder, record, key, invocation)
            except ValidationError:
                builder.unknown(record, "invalid_langfuse_mapping")
        if not root:
            for record in invalid:
                builder.unknown(record, "invalid_langfuse_observation")
        traces.append(builder.finish())
    return traces
