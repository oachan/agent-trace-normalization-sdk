"""Project-authorized WSGI resource and a matching synchronous Python client."""

import json
from collections.abc import Mapping
from hmac import compare_digest
from urllib.parse import urlsplit

from pydantic import TypeAdapter, ValidationError

from .http import RequestError, request_json
from .schema import CanonicalTrace, Contract, Identifier, SnapshotMetadata, TraceQuery, TraceSnapshotRef
from .source import reject_constant
from .store import SnapshotNotFound, TraceStore, verify_snapshot


class SaveRequest(Contract):
    project_id: Identifier
    trace: CanonicalTrace


class BearerProjects:
    """Map caller-supplied bearer tokens to project grants and operations."""

    def __init__(self, grants: Mapping[str, Mapping[str, set[str]]]):
        self._grants = {
            token.encode(): {project: frozenset(operations) for project, operations in projects.items()}
            for token, projects in grants.items()
            if token
        }

    def __call__(self, authorization, project_id, operation):
        if not authorization.startswith("Bearer "):
            return False
        token = authorization.removeprefix("Bearer ").encode()
        for candidate, projects in self._grants.items():
            if compare_digest(candidate, token):
                return operation in projects.get(project_id, ())
        return False


def create_store_app(store: TraceStore, authorize, *, max_body_bytes=16 * 1024 * 1024):
    """Build a WSGI app for an existing production WSGI server."""
    if max_body_bytes < 1:
        raise ValueError("max_body_bytes must be positive")
    routes = {
        "/v1/snapshots/save": (
            SaveRequest,
            "write",
            lambda payload: store.save(payload.project_id, payload.trace),
        ),
        "/v1/snapshots/get": (TraceSnapshotRef, "read", store.get),
        "/v1/snapshots/search": (TraceQuery, "read", store.search),
        "/v1/snapshots/export": (TraceQuery, "export", store.export),
    }

    def reply(start_response, code, value):
        body = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        start_response(
            code,
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
            ],
        )
        return [body]

    def app(environ, start_response):
        route = routes.get(environ.get("PATH_INFO"))
        if route is None:
            return reply(start_response, "404 Not Found", {"error": "unknown route"})
        if environ.get("REQUEST_METHOD") != "POST":
            return reply(start_response, "405 Method Not Allowed", {"error": "expected POST"})
        try:
            length = int(environ.get("CONTENT_LENGTH") or "0")
        except ValueError:
            length = 0
        if length > max_body_bytes:
            return reply(start_response, "413 Payload Too Large", {"error": "request exceeds size limit"})
        if length < 1:
            return reply(start_response, "400 Bad Request", {"error": "invalid content length"})
        model, operation, handler = route
        try:
            incoming = json.loads(environ["wsgi.input"].read(length), parse_constant=reject_constant)
            project_id = TypeAdapter(Identifier).validate_python(
                incoming.get("project_id") if isinstance(incoming, dict) else None,
            )
        except (ValueError, RecursionError):
            return reply(start_response, "400 Bad Request", {"error": "invalid request"})
        if not authorize(environ.get("HTTP_AUTHORIZATION", ""), project_id, operation):
            return reply(start_response, "403 Forbidden", {"error": "project permission required"})
        try:
            payload = model.model_validate(incoming)
        except ValidationError:
            return reply(start_response, "400 Bad Request", {"error": "invalid request"})
        try:
            result = handler(payload)
        except SnapshotNotFound:
            return reply(start_response, "404 Not Found", {"error": "snapshot not found"})
        if isinstance(result, list):
            serialized = [item.model_dump(mode="json") for item in result]
        else:
            serialized = result.model_dump(mode="json")
        return reply(start_response, "200 OK", serialized)

    return app


class RemoteTraceStore:
    def __init__(self, base_url, *, bearer_token, timeout=30, transport=request_json):
        url = urlsplit(base_url)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username
            or url.query
            or url.fragment
        ):
            raise ValueError("expected a trace store HTTP(S) base URL")
        if url.scheme == "http" and url.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("non-local trace store endpoints require HTTPS")
        if not bearer_token or timeout <= 0:
            raise ValueError("remote store requires a token and positive timeout")
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {bearer_token}"}
        self.timeout = timeout
        self.transport = transport

    def _request(self, operation, payload):
        try:
            return self.transport(
                "POST",
                f"{self.base_url}/v1/snapshots/{operation}",
                headers=self.headers,
                timeout=self.timeout,
                payload=payload.model_dump(mode="json"),
            )
        except RequestError as exc:
            if exc.status == 404 and operation == "get":
                raise SnapshotNotFound(payload.snapshot_id) from exc
            if exc.status == 403:
                raise PermissionError("project access denied") from exc
            raise

    def save(self, project_id: str, trace: CanonicalTrace):
        return TraceSnapshotRef.model_validate(
            self._request("save", SaveRequest(project_id=project_id, trace=trace))
        )

    def get(self, ref: TraceSnapshotRef):
        return verify_snapshot(ref, CanonicalTrace.model_validate(self._request("get", ref)))

    def search(self, query: TraceQuery):
        return TypeAdapter(list[SnapshotMetadata]).validate_python(self._request("search", query))

    def export(self, query: TraceQuery):
        return TypeAdapter(list[CanonicalTrace]).validate_python(self._request("export", query))
