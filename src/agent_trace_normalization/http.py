"""Small JSON transport shared by the two HTTP clients."""

import json
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .source import reject_constant


class RequestError(RuntimeError):
    def __init__(self, message, *, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class _DisableRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(method, url, *, headers, timeout, payload=None):
    body = json.dumps(payload, allow_nan=False).encode() if payload is not None else None
    request = Request(
        url,
        data=body,
        method=method,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            **headers,
        },
    )
    try:
        with build_opener(_DisableRedirects()).open(request, timeout=timeout) as response:
            return json.load(response, parse_constant=reject_constant)
    except HTTPError as exc:
        try:
            raise RequestError(
                f"HTTP {exc.code}",
                status=exc.code,
                retry_after=exc.headers.get("Retry-After"),
            ) from exc
        finally:
            exc.close()
    except (OSError, HTTPException, ValueError, RecursionError) as exc:
        raise RequestError("request or JSON response failed") from exc
