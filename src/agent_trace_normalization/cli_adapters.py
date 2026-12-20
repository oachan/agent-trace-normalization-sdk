"""OpenCode and Codex Exec dialects."""

from .normalizer import TraceBuilder, identifier, object_value, record_id, status, timestamp
from .schema import LinkEndpoint, Provenance, SourceAnchor, TraceLink


def _codex_item(builder, source_id, record, item, root):
    kind = item.get("type")
    provenance_id = f"item:{source_id}"
    if kind in ("command_execution", "mcp_tool_call", "web_search", "collab_tool_call"):
        metadata = {
            key: item[key]
            for key in ("server", "exit_code", "sender_thread_id", "receiver_thread_ids", "agents_states")
            if key in item
        }
        arguments = item.get("arguments")
        if kind == "command_execution" and "command" in item:
            arguments = {"command": item["command"]}
        elif kind == "web_search" and ("query" in item or "action" in item):
            arguments = {key: item[key] for key in ("query", "action") if key in item}
        elif kind == "collab_tool_call" and "prompt" in item:
            arguments = {"prompt": item["prompt"]}
        span = builder.span(
            provenance_id,
            "TOOL",
            item.get("tool") or kind,
            {
                "tool_name": identifier(item.get("tool")) or kind,
                "arguments": arguments,
                "result": item.get("result", item.get("aggregated_output")),
                "execution_metadata": metadata,
            },
            record=record,
            parent=root,
            status=status(item.get("status")),
            error={"message": str(object_value(item["error"]).get("message", item["error"]))}
            if item.get("error") is not None
            else None,
        )
        receivers = item.get("receiver_thread_ids")
        if kind == "collab_tool_call" and span and isinstance(receivers, list):
            for receiver in receivers:
                if thread_id := identifier(receiver):
                    builder.links.append(
                        TraceLink(
                            type="DELEGATED_BY" if item.get("tool") == "spawn_agent" else "RELATED",
                            source=LinkEndpoint(
                                source_anchor=SourceAnchor(
                                    source_namespace=builder.raw.source_namespace,
                                    source_type=builder.raw.source_type,
                                    kind="session",
                                    source_id=thread_id,
                                )
                            ),
                            target=LinkEndpoint(span_id=span.span_id),
                            provenance=Provenance(source_id=provenance_id, origin="derived"),
                        )
                    )
    elif kind == "agent_message" and isinstance(item.get("text"), str):
        payload = {"role": "assistant", "text": item["text"]}
        if item.get("phase") is not None:
            payload["phase"] = item["phase"]
        builder.event(record, "MESSAGE", payload, parent=root, source_id=provenance_id)
        if item.get("phase") in ("final", "final_answer"):
            builder.output = item["text"]
    elif kind in ("file_change", "todo_list", "reasoning", "error"):
        event_type, field = {
            "file_change": ("FILE_CHANGE", "changes"),
            "todo_list": ("PLAN_UPDATE", "items"),
            "reasoning": ("REASONING_SUMMARY", "text"),
            "error": ("ERROR", "message"),
        }[kind]
        builder.event(record, event_type, {field: item.get(field)}, parent=root, source_id=provenance_id)
    else:
        builder.unknown(record, "unknown_codex_item")


def _finish_codex(builder, records, start, terminal):
    root = "root" if start is not None else None
    if root:
        builder.context.status = (
            ("succeeded" if terminal.data.get("type") == "turn.completed" else "failed")
            if terminal
            else "unknown"
        )
        if terminal:
            builder.context.usage = object_value(terminal.data.get("usage")) or None
    items = {}
    for record in records:
        data = record.data
        event_type = data.get("type")
        if event_type in ("item.started", "item.updated", "item.completed"):
            item = object_value(data.get("item"))
            source_id = identifier(item.get("id"))
            if not source_id:
                builder.unknown(record, "codex_item_missing_id")
                continue
            first, previous = items.get(source_id, (record, {}))
            if previous.get("type") and item.get("type", previous["type"]) != previous["type"]:
                builder.unknown(record, "codex_item_type_conflict")
                continue
            items[source_id] = (first, {**previous, **item})
        elif event_type in ("error", "turn.failed"):
            builder.event(
                record,
                "ERROR",
                {"error": data.get("error", data.get("message"))},
                parent=root,
                source_id=f"error:{record_id(record)}",
            )
        elif event_type == "turn.completed" and not root:
            builder.unknown(record, "unscoped_codex_turn_terminal")
        elif event_type not in ("thread.started", "turn.started", "turn.completed"):
            builder.unknown(record)
    for item_id, (record, item) in items.items():
        _codex_item(builder, item_id, record, item, root)
    builder.events = dict(sorted(builder.events.items(), key=lambda pair: pair[1].sequence or 0))
    if root:
        builder.span(
            root,
            "AGENT",
            "Codex Turn",
            {
                "invocation_type": "root",
                "session_id": builder.context.session_id,
                "usage": builder.context.usage,
                "task_input": builder.input,
                "result": builder.output,
            },
            record=start,
            status=builder.context.status,
        )
        if terminal is None:
            builder.diagnostic("missing_codex_turn_terminal", start)
        root_span = builder.spans.pop(builder.span_id(root))
        builder.spans = {root_span.span_id: root_span, **builder.spans}
    return builder.finish()


def normalize_codex(raw):
    traces = []
    session = None
    start = None
    pending = []
    turn_index = 0
    total_turns = sum(record.data.get("type") == "turn.started" for record in raw.records)

    def flush(terminal=None):
        nonlocal pending, start, turn_index
        if not pending:
            return
        if start is None and all(record.data.get("type") == "thread.started" for record in pending):
            pending = []
            return
        if start is not None:
            turn_index += 1
            anchor = identifier(start.data.get("turn_id")) or f"turn:{turn_index}"
            builder = TraceBuilder(
                raw,
                "run",
                [session, anchor],
                run_id=identifier(start.data.get("turn_id")),
                session_id=session,
            )
            if total_turns == 1:
                builder.input = raw.known_input
                builder.output = raw.known_output
        else:
            builder = TraceBuilder(
                raw, "session" if session else "unknown", [session, record_id(pending[0])], session_id=session
            )
        traces.append(_finish_codex(builder, pending, start, terminal))
        pending, start = [], None

    for record in raw.records:
        kind = record.data.get("type")
        if kind == "thread.started":
            flush()
            session = identifier(record.data.get("thread_id"))
            pending.append(record)
        elif kind == "turn.started":
            flush()
            start = record
            pending.append(record)
        else:
            pending.append(record)
            if start is not None and kind in ("turn.completed", "turn.failed"):
                flush(record)
    flush()
    if not traces:
        builder = TraceBuilder(raw, "session" if session else "unknown", session, session_id=session)
        traces.append(builder.finish())
    return traces


def _opencode_trace(raw, records, session, known_run):
    builder = TraceBuilder(
        raw,
        "run" if known_run else "session" if session else "unknown",
        session,
        session_id=session,
    )
    builder.input = raw.known_input if known_run else None
    builder.output = raw.known_output if known_run else None
    active_steps = {}
    final_messages = []
    for record in records:
        data = record.data
        part = object_value(data.get("part"))
        source_id = identifier(part.get("id")) or record_id(record)
        message_id = identifier(part.get("messageID"))
        kind = data.get("type")
        if kind == "step_start" and message_id:
            active_steps.setdefault(message_id, []).append((source_id, record))
        elif kind in ("step_start", "step_finish"):
            candidates = active_steps.get(message_id, [])
            # A message without an unambiguous start is a partial STEP.
            if kind == "step_finish" and len(candidates) == 1:
                start_id, start = candidates.pop()
            else:
                start_id, start = source_id, record
            started = (
                timestamp(start.data.get("timestamp")) if start.data.get("type") == "step_start" else None
            )
            ended = timestamp(data.get("timestamp")) if kind == "step_finish" else None
            usage = object_value(part.get("tokens"))
            if "cost" in part:
                usage = {**usage, "cost": part["cost"]}
            builder.span(
                start_id,
                "STEP",
                "OpenCode Step",
                {"usage": usage or None},
                record=start,
                start_time=started,
                end_time=ended,
                attributes={key: part[key] for key in ("reason", "snapshot") if key in part},
                coverage={"fields": {"boundary": "complete" if start is not record else "partial"}},
            )
        elif kind == "tool_use" and part:
            state = object_value(part.get("state"))
            timing = object_value(state.get("time"))
            builder.span(
                source_id,
                "TOOL",
                part.get("tool"),
                {
                    "tool_name": identifier(part.get("tool")),
                    "call_id": identifier(part.get("callID")),
                    "arguments": state.get("input"),
                    "result": state.get("output"),
                    "execution_metadata": object_value(state.get("metadata")),
                },
                record=record,
                status=status(state.get("status")),
                start_time=timestamp(timing.get("start")),
                end_time=timestamp(timing.get("end")),
                error={"message": state["error"]} if isinstance(state.get("error"), str) else None,
            )
        elif kind == "text" and isinstance(part.get("text"), str):
            builder.event(
                record,
                "MESSAGE",
                {"role": "assistant", "text": part["text"]},
                time=timestamp(data.get("timestamp")),
                source_id=source_id,
            )
            final_messages.append((message_id, part["text"]))
        elif kind == "error":
            builder.event(
                record, "ERROR", {"error": data.get("error")}, time=timestamp(data.get("timestamp"))
            )
        else:
            builder.unknown(record)
    for entries in active_steps.values():
        for source_id, record in entries:
            builder.span(
                source_id,
                "STEP",
                "OpenCode Step",
                {},
                record=record,
                start_time=timestamp(record.data.get("timestamp")),
                coverage={"fields": {"boundary": "partial"}},
            )
            builder.diagnostic("missing_opencode_step_finish", record)
    if final_messages and known_run and builder.output is None:
        # CLI text events are emitted outputs. The dialect supplies no final phase.
        builder.output = [{"message_id": key, "text": value} for key, value in final_messages]
    return builder.finish()


def normalize_opencode(raw):
    groups = {}
    for record in raw.records:
        session = identifier(record.data.get("sessionID"))
        groups.setdefault(session, []).append(record)
    return [
        _opencode_trace(raw, records, session, raw.single_invocation and len(groups) == 1)
        for session, records in groups.items()
    ]
