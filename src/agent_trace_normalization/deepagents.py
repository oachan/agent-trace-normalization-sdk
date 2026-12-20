"""Optional Deep Agents producer using LangChain middleware and explicit run scope."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from logging import getLogger
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage, message_to_dict
from langchain_core.utils.function_calling import convert_to_openai_tool

from .normalizer import message

logger = getLogger(__name__)


def _messages(values):
    return [message(message_to_dict(value)).model_dump(mode="json") for value in values]


class TraceMiddleware(AgentMiddleware):
    """Install as the innermost observer to capture the request passed to the handler.

    Place each root invocation in capture(). A separately scoped subagent may share
    the root run by passing the parent agent or delegation span ID explicitly.
    """

    def __init__(self, writer, *, on_capture_error=None):
        self.writer = writer
        self.on_capture_error = on_capture_error
        self._run = ContextVar("trace_normalization_run", default=None)
        self._agent = ContextVar("trace_normalization_agent", default=None)
        self._tool = ContextVar("trace_normalization_tool", default=None)

    def _observe(self, callback, *args, **kwargs):
        try:
            return callback(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - instrumentation must preserve handler behavior
            if self.on_capture_error:
                try:
                    self.on_capture_error(exc)
                except Exception as reporting_error:  # noqa: BLE001 - optional callbacks are observational
                    logger.warning("trace capture error handler failed (%s)", type(reporting_error).__name__)
            else:
                logger.warning("trace capture failed (%s)", type(exc).__name__)
            return None

    def _emit(self, event, **fields):
        run_id = self._run.get()
        if run_id:
            self._observe(self.writer.emit, event, run_id, **fields)

    @contextmanager
    def capture(
        self, *, run_id=None, session_id=None, agent_name="Deep Agents", input=None, harness_ref=None
    ):
        run_id = run_id or str(uuid4())
        token = self._run.set(run_id)
        self._emit("run.started", session_id=session_id, input=input)
        try:
            with self.agent(agent_name, input=input, harness_ref=harness_ref, root=True) as result:
                yield result
        except BaseException as exc:
            self._emit("run.finished", session_id=session_id, status="failed")
            self._emit("semantic", type="ERROR", payload={"exception_type": type(exc).__name__})
            raise
        else:
            self._emit("run.finished", session_id=session_id, status="succeeded", output=result.get("output"))
        finally:
            self._run.reset(token)

    @contextmanager
    def agent(self, name, *, input=None, harness_ref=None, parent_id=None, root=False):
        run_id = self._run.get()
        if not run_id:
            raise RuntimeError("agent observations require an active capture")
        parent = parent_id or (None if root else self._tool.get() or self._agent.get())
        source_id = str(uuid4())
        token = self._agent.set(source_id)
        start = datetime.now(UTC)
        result = {}
        state, error = "succeeded", None
        try:
            yield result
        except BaseException as exc:
            state, error = "failed", {"code": type(exc).__name__}
            raise
        finally:
            self._emit(
                "span",
                id=source_id,
                type="AGENT",
                name=name,
                parent_id=parent,
                status=state,
                start_time=start.isoformat(),
                end_time=datetime.now(UTC).isoformat(),
                error=error,
                payload={
                    "agent_name": name,
                    "invocation_type": "root" if root else "subagent",
                    "task_input": input,
                    "result": result.get("output"),
                    "harness_ref": harness_ref,
                },
            )
            self._agent.reset(token)

    def _model_input(self, request):
        system = request.system_message
        model = request.model
        return {
            "model": getattr(model, "model_name", None) or getattr(model, "model", None),
            "system_instructions": _messages([system]) if system is not None else None,
            "input_messages": _messages(request.messages),
            "model_parameters": {**request.model_settings, "tool_choice": request.tool_choice},
            "tool_definitions": [
                tool if isinstance(tool, dict) else convert_to_openai_tool(tool) for tool in request.tools
            ],
        }

    def _model_output(self, result):
        response = getattr(result, "model_response", result)
        output = [response] if isinstance(response, AIMessage) else response.result
        ai = next((item for item in reversed(output) if isinstance(item, AIMessage)), None)
        return {
            "output_messages": _messages(output),
            "usage": getattr(ai, "usage_metadata", None),
            "finish_reason": (ai.response_metadata.get("finish_reason") if ai is not None else None),
        }

    def _tool_input(self, request):
        return {
            "call_id": request.tool_call.get("id"),
            "tool_name": request.tool_call.get("name"),
            "arguments": request.tool_call.get("args"),
        }

    def _tool_output(self, result):
        if isinstance(result, ToolMessage):
            return (
                {"result": result.content, "execution_metadata": {"tool_message_status": result.status}},
                "failed" if result.status == "error" else "succeeded",
            )
        update = getattr(result, "update", None)
        if isinstance(update, dict):
            return {"result": {"messages": _messages(update.get("messages", []))}}, "succeeded"
        return {}, "succeeded"

    @contextmanager
    def _observe_call(self, kind, request):
        if not self._run.get():
            yield {}
            return
        source_id = str(uuid4())
        token = self._tool.set(source_id) if kind == "TOOL" else None
        parent = self._agent.get()
        start = datetime.now(UTC)
        payload = self._observe(self._model_input if kind == "MODEL" else self._tool_input, request) or {}
        result = {}
        state, error = "unknown", None
        try:
            yield result
            if "value" in result:
                if kind == "MODEL":
                    output = self._observe(self._model_output, result["value"]) or {}
                    state = "succeeded"
                else:
                    output, state = self._observe(self._tool_output, result["value"]) or ({}, "unknown")
                payload.update(output)
        except BaseException as exc:
            state, error = "failed", {"code": type(exc).__name__}
            raise
        finally:
            fields = {}
            if kind == "MODEL":
                # The provider may transform the request after the middleware boundary.
                for key in ("input_messages", "output_messages", "tool_definitions"):
                    fields[f"payload.{key}"] = "partial" if key in payload else "unavailable"
            self._emit(
                "span",
                id=source_id,
                type=kind,
                name=payload.get("tool_name") or kind,
                parent_id=parent,
                start_time=start.isoformat(),
                end_time=datetime.now(UTC).isoformat(),
                payload=payload,
                status=state,
                error=error,
                coverage={"fields": fields},
            )
            if token is not None:
                self._tool.reset(token)

    def wrap_model_call(self, request, handler):
        with self._observe_call("MODEL", request) as observed:
            observed["value"] = handler(request)
            return observed["value"]

    async def awrap_model_call(self, request, handler):
        with self._observe_call("MODEL", request) as observed:
            observed["value"] = await handler(request)
            return observed["value"]

    def wrap_tool_call(self, request, handler):
        with self._observe_call("TOOL", request) as observed:
            observed["value"] = handler(request)
            return observed["value"]

    async def awrap_tool_call(self, request, handler):
        with self._observe_call("TOOL", request) as observed:
            observed["value"] = await handler(request)
            return observed["value"]
