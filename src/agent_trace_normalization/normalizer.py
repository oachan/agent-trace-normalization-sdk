"""Deterministic normalization and shared best-effort graph assembly."""

import json
from collections import defaultdict
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from pydantic import ValidationError

from .schema import (
    CanonicalTrace,
    Coverage,
    CoverageStatus,
    Diagnostic,
    LinkEndpoint,
    Message,
    MessagePart,
    Provenance,
    SourceType,
    TraceContext,
    TraceEvent,
    TraceLink,
    TraceProvenance,
    TraceSpan,
)
from .source import RawTrace, SourceError


def canonical_bytes(value):
    return json.dumps(
        _json_numbers(value.model_dump(mode="json")),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _json_numbers(value):
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [_json_numbers(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_numbers(item) for key, item in value.items()}
    return value


def stable_id(*parts):
    return str(
        uuid5(NAMESPACE_URL, json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    )


def identifier(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def object_value(value):
    return value if isinstance(value, dict) else {}


def timestamp(value):
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value / 1000, tz=UTC)
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value)
            return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        pass
    return None


def status(value):
    if not isinstance(value, str):
        return "unknown"
    return {
        "ok": "succeeded",
        "completed": "succeeded",
        "succeeded": "succeeded",
        "success": "succeeded",
        "failed": "failed",
        "error": "failed",
        "warning": "unknown",
        "running": "running",
        "in_progress": "running",
        "pending": "unknown",
        "cancelled": "cancelled",
        "canceled": "cancelled",
        "declined": "cancelled",
    }.get(value.lower(), "unknown")


def message_part(value):
    if isinstance(value, str):
        return MessagePart(type="text", content=value)
    data = object_value(value)
    kind = data.get("type")
    if kind in ("text", "input_text", "output_text") and isinstance(
        data.get("text", data.get("content")), str
    ):
        return MessagePart(type="text", content=data.get("text", data.get("content")))
    if kind in ("tool_call", "tool_use", "function"):
        function = object_value(data.get("function"))
        return MessagePart(
            type="tool_call",
            call_id=identifier(data.get("id") or data.get("call_id")),
            name=identifier(data.get("name") or function.get("name")),
            arguments=data.get("args", data.get("input", data.get("arguments", function.get("arguments")))),
        )
    if kind in ("tool_result", "function_call_output"):
        return MessagePart(
            type="tool_result",
            call_id=identifier(data.get("tool_use_id") or data.get("call_id")),
            content=data.get("content", data.get("output")),
        )
    if kind in ("image_url", "image", "audio", "media_ref"):
        return MessagePart(type="media_ref", content=value)
    if kind == "json" and "content" in data:
        return MessagePart(type="json", content=data["content"])
    return MessagePart(type="other", content=value, parsing="unparsed")


def message(value):
    outer = object_value(value)
    data = outer.get("data") if isinstance(outer.get("data"), dict) else outer
    raw_role = data.get("role", data.get("type", outer.get("type")))
    roles = {"human": "user", "ai": "assistant", "function": "tool"}
    role = roles.get(raw_role, raw_role) if isinstance(raw_role, str) else None
    if role not in ("system", "developer", "user", "assistant", "tool"):
        return Message(
            role="other",
            source_role=identifier(raw_role),
            parts=[
                MessagePart(type="other", content=value, parsing="unparsed"),
            ],
        )
    content = data.get("content")
    if role == "tool":
        parts = [
            MessagePart(type="tool_result", call_id=identifier(data.get("tool_call_id")), content=content)
        ]
    else:
        parts = [message_part(part) for part in content] if isinstance(content, list) else []
        if content is not None and not isinstance(content, list):
            parts.append(message_part(content))
    tool_calls = data.get("tool_calls")
    if isinstance(tool_calls, list):
        for call in tool_calls:
            part = (
                message_part({"type": "tool_call", **call}) if isinstance(call, dict) else message_part(call)
            )
            if not part.call_id or part not in parts:
                parts.append(part)
    if isinstance(data.get("invalid_tool_calls"), list):
        parts.extend(
            MessagePart(type="other", content=call, parsing="unparsed") for call in data["invalid_tool_calls"]
        )
    return Message(role=role, parts=parts, name=identifier(data.get("name")))


def messages(value):
    """Decode only explicitly structured message objects and lists."""
    if isinstance(value, list):
        return [message(item) for item in value]
    if isinstance(value, dict) and isinstance(value.get("messages"), list):
        return [message(item) for item in value["messages"]]
    if isinstance(value, dict) and (
        value.get("role") or value.get("type") in ("ai", "human", "tool", "system")
    ):
        return [message(value)]
    return None


def has_unparsed_parts(items):
    return any(part.parsing != "parsed" for item in items or () for part in item.parts)


def record_id(record):
    return identifier(record.data.get("id")) or (
        f"row:{record.sequence}" if record.sequence is not None else stable_id(record.data)
    )


def field_status(value, *, complete=False):
    if value is None:
        return "unavailable"
    return "complete" if complete else "partial"


class TraceBuilder:
    def __init__(self, raw, scope, boundary, *, run_id=None, session_id=None):
        self.raw = raw
        self.trace_id = stable_id(
            "agent-trace/v0.1",
            raw.source_namespace,
            raw.source_type,
            raw.producer,
            raw.source_trace_id,
            scope,
            boundary,
        )
        self.context = TraceContext(scope=scope, run_id=run_id, session_id=session_id, producer=raw.producer)
        self.input = None
        self.output = None
        self.spans = {}
        self.events = {}
        self.links = []
        self.diagnostics = list(raw.diagnostics)

    def span_id(self, source_id):
        return stable_id(self.trace_id, "span", source_id)

    def event_id(self, source_id):
        return stable_id(self.trace_id, "event", source_id)

    def diagnostic(self, code, record=None, *, source_id=None, field=None):
        self.diagnostics.append(
            Diagnostic(
                code=code,
                source_id=source_id or (record_id(record) if record is not None else None),
                sequence=record.sequence if record is not None else None,
                field=field,
            )
        )

    def span(
        self,
        source_id,
        kind,
        name,
        payload,
        *,
        record=None,
        parent=None,
        coverage=None,
        origin="derived",
        **fields,
    ):
        if kind not in ("AGENT", "MODEL", "TOOL", "MIDDLEWARE", "WORKFLOW", "RETRIEVAL", "STEP", "OTHER"):
            if record is not None:
                self.unknown(record, "unsupported_span_type")
            return None
        span_id = self.span_id(source_id)
        if span_id in self.spans:
            self.diagnostic("duplicate_span", record, source_id=source_id)
            if record is not None:
                self.unknown(record, "duplicate_span_payload")
            return self.spans[span_id]
        common = {
            "span_id": span_id,
            "parent_span_id": self.span_id(parent) if parent else None,
            "sequence": record.sequence if record is not None else None,
            "provenance": Provenance(
                source_id=source_id,
                origin=origin,
                field_origins={
                    "span_id": "derived",
                    **({"parent_span_id": "derived"} if parent else {}),
                    **(
                        {"sequence": "observed"} if record is not None and record.sequence is not None else {}
                    ),
                },
            ),
        }
        try:
            result = TraceSpan(
                **common,
                type=kind,
                name=identifier(name) or kind,
                payload={"kind": kind, **payload},
                coverage=coverage or Coverage(),
                **fields,
            )
        except ValidationError:
            self.diagnostic("invalid_span", record, source_id=source_id)
            result = TraceSpan(
                **common,
                type="OTHER",
                name=identifier(name) or kind,
                payload={
                    "kind": "OTHER",
                    "source_type": kind,
                    "unparsed": record.data if record else payload,
                },
                coverage=Coverage(parsing="unparsed"),
            )
        if parent:
            result.attributes.setdefault("source_parent_id", parent)
        self.spans[span_id] = result
        return result

    def event(
        self,
        record,
        kind,
        payload,
        *,
        parent=None,
        parsing="parsed",
        source_id=None,
        time=None,
        origin="derived",
    ):
        source_id = source_id or record_id(record)
        event_id = self.event_id(source_id)
        if event_id in self.events:
            self.diagnostic("duplicate_event", record, source_id=source_id)
            event_id = self.event_id((source_id, record.sequence, record.data))
            if event_id in self.events:
                return self.events[event_id]
        event = TraceEvent(
            event_id=event_id,
            span_id=self.span_id(parent) if parent else None,
            type=kind,
            timestamp=time,
            sequence=record.sequence,
            payload=payload,
            provenance=Provenance(source_id=source_id, origin=origin),
            coverage=Coverage(parsing=parsing),
        )
        if parent:
            event.attributes["source_span_id"] = parent
        self.events[event_id] = event
        return event

    def unknown(self, record, code="unknown_event"):
        self.diagnostic(code, record)
        return self.event(record, "OTHER", {"unparsed": record.data}, parsing="unparsed")

    def _repair_references(self):
        visited = set()
        for span in self.spans.values():
            path = set()
            current = span
            while current.span_id not in visited:
                path.add(current.span_id)
                parent = current.parent_span_id
                if parent is None:
                    break
                if parent not in self.spans or parent in path:
                    current.parent_span_id = None
                    current.coverage.fields["parent_span_id"] = CoverageStatus.PARTIAL
                    self.diagnostic("unresolved_span_parent", source_id=current.provenance.source_id)
                    break
                current = self.spans[parent]
            visited.update(path)
        for event in self.events.values():
            if event.span_id is not None and event.span_id not in self.spans:
                event.span_id = None
                event.coverage.fields["span_id"] = CoverageStatus.PARTIAL
                self.diagnostic("unresolved_event_span", source_id=event.provenance.source_id)

    def _link_tool_calls(self):
        invocations = defaultdict(list)
        requests = defaultdict(set)
        consumers = defaultdict(set)
        owning_scope = {}

        def scope(span):
            path = []
            current = span
            while current and current.span_id not in owning_scope and current.type != "AGENT":
                path.append(current.span_id)
                current = self.spans.get(current.parent_span_id)
            parent_id = None
            if current is not None:
                parent_id = current.span_id if current.type == "AGENT" else owning_scope[current.span_id]
            owning_scope.update(dict.fromkeys(path, parent_id))
            return parent_id

        for span in self.spans.values():
            if span.type == "TOOL" and span.payload.call_id:
                invocations[(scope(span), span.payload.call_id)].append(span)
            elif span.type == "MODEL":
                outputs = list(span.payload.output_messages or ())
                for candidate in span.payload.output_candidates or ():
                    outputs.extend(candidate)
                for message_list, kind, index in (
                    (outputs, "tool_call", requests),
                    (span.payload.input_messages or (), "tool_result", consumers),
                ):
                    for message in message_list:
                        for part in message.parts:
                            if part.type == kind and part.call_id:
                                index[(scope(span), part.call_id)].add(span.span_id)
        for key, tools in invocations.items():
            for tool in tools:
                evidence = Provenance(source_id=tool.provenance.source_id, origin="derived")
                if len(requests[key]) == 1:
                    self.links.append(
                        TraceLink(
                            type="TRIGGERED_BY",
                            source=LinkEndpoint(span_id=tool.span_id),
                            target=LinkEndpoint(span_id=next(iter(requests[key]))),
                            provenance=evidence,
                        )
                    )
                if len(tools) == 1:
                    for consumer in sorted(consumers[key]):
                        self.links.append(
                            TraceLink(
                                type="CONSUMES",
                                source=LinkEndpoint(span_id=consumer),
                                target=LinkEndpoint(span_id=tool.span_id),
                                provenance=evidence,
                            )
                        )

    def finish(self):
        self._repair_references()
        self._link_tool_calls()
        valid_links = []
        seen = set()
        for link in self.links:
            endpoints = (link.source, link.target)
            if any(
                end.source_anchor is None
                and end.trace_id in (None, self.trace_id)
                and end.span_id not in self.spans
                and end.event_id not in self.events
                for end in endpoints
            ):
                self.diagnostic("unresolved_link", source_id=link.provenance.source_id)
            else:
                key = (link.type, canonical_bytes(link.source), canonical_bytes(link.target))
                if key not in seen:
                    valid_links.append(link)
                    seen.add(key)
        spans = list(self.spans.values())
        events = list(self.events.values())
        capabilities = {
            "source_records": field_status(bool(spans or events) or None, complete=self.raw.complete),
            "model_context": "unavailable",
            "tool_execution": "partial" if any(span.type == "TOOL" for span in spans) else "unavailable",
            "root_input": field_status(self.input),
            "root_output": field_status(self.output),
            "run_boundary": "complete" if self.context.scope == "run" else "unavailable",
        }
        models = [
            span.coverage.fields.get("payload.input_messages") for span in spans if span.type == "MODEL"
        ]
        if models:
            if all(state == "complete" for state in models) and self.raw.complete:
                capabilities["model_context"] = "complete"
            elif any(state in ("complete", "partial") for state in models):
                capabilities["model_context"] = "partial"
            elif all(state == "redacted" for state in models):
                capabilities["model_context"] = "redacted"
        unparsed_message = any(
            has_unparsed_parts(span.payload.input_messages)
            or has_unparsed_parts(span.payload.output_messages)
            or any(has_unparsed_parts(candidate) for candidate in span.payload.output_candidates or ())
            for span in spans
            if span.type == "MODEL"
        )
        parsing = (
            "partial"
            if self.diagnostics
            or unparsed_message
            or any(item.coverage.parsing != "parsed" for item in [*spans, *events])
            else "parsed"
        )
        return CanonicalTrace(
            trace_id=self.trace_id,
            context=self.context,
            input=self.input,
            output=self.output,
            spans=spans,
            events=events,
            links=valid_links,
            diagnostics=self.diagnostics,
            coverage=Coverage(capabilities=capabilities, parsing=parsing),
            provenance=TraceProvenance(
                source_type=self.raw.source_type,
                producer=self.raw.producer,
                source_namespace=self.raw.source_namespace,
                source_trace_id=self.raw.source_trace_id,
                source_ref=self.raw.source_ref,
                format_version=self.raw.format_version,
                source_version=self.raw.source_version,
            ),
        )


def normalize(raw: RawTrace) -> list[CanonicalTrace]:
    """Select a versioned dialect explicitly and normalize a single source."""
    from .cli_adapters import normalize_codex, normalize_opencode
    from .hook_events import normalize_canonical
    from .langfuse import normalize_langfuse

    adapters = {
        SourceType.CODEX_EXEC_JSONL: ({"1", "exec-v1"}, normalize_codex),
        SourceType.OPENCODE_JSONL: ({"1", "exec-v1"}, normalize_opencode),
        SourceType.CANONICAL_JSONL: ({"0.1"}, normalize_canonical),
        SourceType.LANGFUSE: ({"1", "v1", "2", "v2"}, normalize_langfuse),
    }
    versions, adapter = adapters[raw.source_type]
    if raw.format_version not in versions:
        raise SourceError(f"unsupported {raw.source_type} dialect: {raw.format_version}")
    if not raw.records and raw.diagnostics:
        raise SourceError("source contains no readable records; inspect source diagnostics")
    return adapter(raw) if raw.records else []
