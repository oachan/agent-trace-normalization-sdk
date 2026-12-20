"""On-demand Langfuse Observations API selection, reading and mapping."""

import base64
import json
import time
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import quote, urlencode, urlsplit
from uuid import uuid4

from pydantic import AwareDatetime, Field, ValidationError, model_validator

from .http import RequestError, request_json
from .normalizer import (
    TraceBuilder,
    field_status,
    has_unparsed_parts,
    identifier,
    messages,
    object_value,
    stable_id,
    status,
    timestamp,
)
from .schema import Contract, Diagnostic, Identifier, JsonMap
from .source import RawTrace, SourceError, SourceRecord, reject_constant

FILTERS = {
    "environment",
    "traceId",
    "name",
    "type",
    "level",
    "userId",
    "sessionId",
    "version",
    "parentObservationId",
    "isRootObservation",
    "filter",
}
FULL_FIELDS = "core,basic,time,io,metadata,model,usage,trace_context"
CLAIM_FIELDS = (
    "canonical_span_type",
    "canonical_operation",
    "canonical_invocation_type",
    "canonical_input_complete",
    "canonical_output_complete",
    "canonical_input_redacted",
    "canonical_output_redacted",
    "tool_call_id",
    "is_langchain_root",
    "ls_integration",
)


class SelectionQuery(Contract):
    from_start_time: AwareDatetime
    to_start_time: AwareDatetime
    filters: JsonMap = Field(default_factory=dict)
    sort: Literal["newest", "oldest"] = "newest"
    limit: Annotated[int, Field(ge=1, le=1000)] = 100
    cursor: str | None = None
    reason: str | None = None
    query_version: str | None = None

    @model_validator(mode="after")
    def validate_window(self):
        if self.from_start_time >= self.to_start_time:
            raise ValueError("selection requires an increasing source time window")
        if unknown := self.filters.keys() - FILTERS:
            raise ValueError(f"unsupported observations filters: {', '.join(sorted(unknown))}")
        return self


class TraceReference(Contract):
    project_id: Identifier
    source_trace_id: Identifier
    producer: Identifier
    source_namespace: Identifier | None = None
    matched_time: AwareDatetime | None = None


class SelectionPage(Contract):
    references: list[TraceReference]
    next_cursor: str | None = None
    batch_id: Identifier
    selected_at: AwareDatetime
    query: SelectionQuery


class LangfuseClient:
    """Project-scoped read client. Keep credentials in the caller's configuration."""

    def __init__(
        self,
        base_url,
        *,
        project_id,
        producer,
        public_key=None,
        secret_key,
        page_size=100,
        max_pages=100,
        timeout=30,
        retries=2,
        api_version="2",
        server_version=None,
        transport=request_json,
    ):
        base = urlsplit(base_url)
        if (
            base.scheme not in ("http", "https")
            or not base.hostname
            or base.username
            or base.query
            or base.fragment
        ):
            raise ValueError("expected a Langfuse HTTP(S) base URL")
        if base.scheme == "http" and base.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("non-local Langfuse endpoints require HTTPS")
        if api_version not in ("1", "2"):
            raise ValueError("Langfuse observations API version must be '1' or '2'")
        page_limit = 1000 if api_version == "2" else 100
        if (
            not project_id
            or not producer
            or not secret_key
            or not 1 <= page_size <= page_limit
            or max_pages < 1
        ):
            raise ValueError("invalid Langfuse project, credentials, or page bounds")
        if retries < 0 or timeout <= 0:
            raise ValueError("invalid retry or timeout configuration")
        self.base_url = base_url.rstrip("/")
        self.project_id = project_id
        self.producer = producer
        self.api_version = api_version
        self.server_version = server_version
        self.source_namespace = f"{self.base_url}#{self.project_id}"
        self.page_size = page_size
        self.max_pages = max_pages
        self.timeout = timeout
        self.retries = retries
        self.transport = transport
        authorization = f"Bearer {secret_key}"
        if public_key:
            token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
            authorization = f"Basic {token}"
        self.headers = {"Authorization": authorization, "langfuse-project-id": project_id}

    def _pages(self, params):
        cursor = None
        seen = set()
        for page_number in range(1, self.max_pages + 1):
            query = {"limit": self.page_size, **params}
            segment = "/v2" if self.api_version == "2" else ""
            if self.api_version == "1":
                query["page"] = page_number
            if cursor:
                query["cursor"] = cursor
            url = f"{self.base_url}/api/public{segment}/observations?{urlencode(query, doseq=True)}"
            for attempt in range(self.retries + 1):
                try:
                    page = self.transport("GET", url, headers=self.headers, timeout=self.timeout)
                    break
                except RequestError as exc:
                    if exc.status not in (429, 500, 502, 503, 504) or attempt == self.retries:
                        raise SourceError(
                            f"Langfuse observations request failed ({exc.status or 'transport'})"
                        ) from exc
                    delay = (
                        min(int(exc.retry_after), 10)
                        if (exc.retry_after or "").isdigit()
                        else 0.25 * 2**attempt
                    )
                    time.sleep(delay)
            if (
                not isinstance(page, dict)
                or not isinstance(page.get("data"), list)
                or not isinstance(page.get("meta"), dict)
            ):
                raise SourceError("invalid Langfuse observations response")
            yield page["data"]
            if self.api_version == "1":
                total = page["meta"].get("totalPages")
                if type(total) is not int or total < 0:
                    raise SourceError("invalid Langfuse v1 page count")
                if page_number >= total:
                    return
                continue
            cursor = page["meta"].get("cursor")
            if cursor is None:
                return
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise SourceError("invalid or repeated Langfuse observation cursor")
            seen.add(cursor)
        raise SourceError("Langfuse observation page budget exhausted")

    def select(self, query: SelectionQuery) -> SelectionPage:
        params = {
            "fromStartTime": query.from_start_time.isoformat(),
            "toStartTime": query.to_start_time.isoformat(),
        }
        if self.api_version == "2":
            params["fields"] = "core,time"
        elif {"filter", "isRootObservation"} & query.filters.keys():
            raise ValueError("advanced filters and isRootObservation require Langfuse observations v2")
        for key, value in query.filters.items():
            if key == "filter":
                if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
                    raise ValueError("advanced Langfuse filter must be a list of condition objects")
                if len(query.filters) != 1:
                    raise ValueError("put all filters in the advanced filter when supplying one")
                bounds = [
                    {"type": "datetime", "column": "startTime", "operator": operator, "value": params[field]}
                    for operator, field in ((">=", "fromStartTime"), ("<", "toStartTime"))
                ]
                params[key] = json.dumps(
                    [*value, *bounds], separators=(",", ":"), allow_nan=False, sort_keys=True
                )
            elif isinstance(value, bool):
                params[key] = str(value).lower()
            elif isinstance(value, str) or (
                key == "environment"
                and isinstance(value, list)
                and all(isinstance(item, str) for item in value)
            ):
                params[key] = value
            else:
                raise ValueError(f"unsupported value for Langfuse filter {key}")
        fingerprint = stable_id(
            self.base_url,
            self.project_id,
            self.api_version,
            self.producer,
            query.sort,
            sorted(params.items()),
        )
        previous = None
        if query.cursor:
            try:
                found, date, prior_id = json.loads(query.cursor)
                if found != fingerprint or not identifier(prior_id):
                    raise ValueError
                previous = (timestamp(date), prior_id)
                if previous[0] is None:
                    raise ValueError
            except (ValueError, TypeError) as exc:
                raise ValueError("selection cursor does not match this query") from exc
        matches = {}
        for rows in self._pages(params):
            for row in rows:
                data = object_value(row)
                trace_id = identifier(data.get("traceId"))
                matching_time = timestamp(data.get("startTime"))
                if not trace_id or not matching_time:
                    raise SourceError("Langfuse selection requires traceId and startTime")
                if not query.from_start_time <= matching_time < query.to_start_time:
                    raise SourceError("Langfuse returned a match outside the requested time window")
                if trace_id not in matches:
                    matches[trace_id] = matching_time
                else:
                    order = max if query.sort == "newest" else min
                    matches[trace_id] = order(matches[trace_id], matching_time)
        newest = query.sort == "newest"
        keys = sorted(((value, key) for key, value in matches.items()), reverse=newest)
        if previous:
            keys = (
                [key for key in keys if key < previous] if newest else [key for key in keys if key > previous]
            )
        selected = keys[: query.limit]
        cursor = None
        if len(keys) > query.limit:
            last_time, last_id = selected[-1]
            cursor = json.dumps((fingerprint, last_time.isoformat(), last_id), separators=(",", ":"))
        return SelectionPage(
            references=[
                TraceReference(
                    project_id=self.project_id,
                    source_trace_id=trace_id,
                    matched_time=match,
                    producer=self.producer,
                    source_namespace=self.source_namespace,
                )
                for match, trace_id in selected
            ],
            next_cursor=cursor,
            batch_id=str(uuid4()),
            selected_at=datetime.now(UTC),
            query=query,
        )

    def read(
        self,
        ref: TraceReference,
        *,
        from_start_time=None,
        to_start_time=None,
        covering_window=False,
        allow_partial=False,
    ) -> RawTrace:
        if (
            ref.project_id != self.project_id
            or ref.producer != self.producer
            or ref.source_namespace not in (None, self.source_namespace)
        ):
            raise SourceError("trace reference does not belong to this Langfuse client")
        if (from_start_time is None) != (to_start_time is None):
            raise ValueError("provide both read bounds or neither")
        params = {"traceId": ref.source_trace_id}
        if self.api_version == "2":
            params.update(fields=FULL_FIELDS, expandMetadata=",".join(CLAIM_FIELDS))
        if from_start_time is not None:
            window = SelectionQuery(from_start_time=from_start_time, to_start_time=to_start_time)
            params.update(
                fromStartTime=window.from_start_time.isoformat(), toStartTime=window.to_start_time.isoformat()
            )
        rows = {}
        diagnostics = []
        try:
            for observations in self._pages(params):
                for item in observations:
                    row = object_value(item)
                    observation_id = identifier(row.get("id"))
                    if row.get("traceId") != ref.source_trace_id or not observation_id:
                        diagnostics.append(Diagnostic(code="invalid_langfuse_observation"))
                        continue
                    if observation_id in rows and rows[observation_id] != row:
                        diagnostics.append(
                            Diagnostic(code="conflicting_langfuse_observation", source_id=observation_id)
                        )
                        # A stable choice regardless of pages or input order.
                        row = min(
                            (row, rows[observation_id]), key=lambda data: json.dumps(data, sort_keys=True)
                        )
                    rows[observation_id] = row
        except SourceError:
            if not allow_partial or not rows:
                raise
            diagnostics.append(Diagnostic(code="langfuse_incomplete_pagination"))
        if from_start_time is not None and not covering_window:
            diagnostics.append(Diagnostic(code="langfuse_read_window_coverage_unknown"))
        if not rows:
            raise SourceError("no observations for selected Langfuse trace")
        return RawTrace(
            source_type="langfuse",
            producer=self.producer,
            format_version=self.api_version,
            source_trace_id=ref.source_trace_id,
            source_namespace=self.source_namespace,
            source_version=self.server_version,
            source_ref=f"{self.base_url}/project/{quote(self.project_id, safe='')}/traces/{quote(ref.source_trace_id, safe='')}",
            records=[SourceRecord(data=row) for row in rows.values()],
            diagnostics=diagnostics,
            complete=not diagnostics,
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
    is_opencode = builder.raw.producer.casefold() == "opencode"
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
