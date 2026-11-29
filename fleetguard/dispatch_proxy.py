"""Proxy the narrow dispatch API with bounded requests and no redirects."""

import json
import re
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from .simulation_runtime import SIMULATION_PATH


DISPATCH_READ_PATH = "/api/dispatch"
OPTIMIZATION_PATH = "/api/optimization"
OPTIMIZATION_EVENTS = "/api/optimization/events"
MAX_DISPATCH_JSON_BYTES = 16 * 1024
_ALERT_PATH = re.compile(r"/api/dispatch/alerts/[A-Za-z0-9_-]{1,64}")


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


_OPENER = build_opener(ProxyHandler({}), _RejectRedirects())


def is_dispatch_write(path):
    return path == "/api/dispatch/tasks" or _ALERT_PATH.fullmatch(path) is not None


def is_https_dispatch_base(base):
    try:
        target = urlsplit(base)
        port = target.port
    except ValueError:
        return False
    return (
        target.scheme == "https" and bool(target.hostname) and target.username is None
        and target.password is None and not target.query and not target.fragment and "#" not in base
        and "?" not in base and (port is None or port > 0)
    )


def _error(status, message):
    return status, json.dumps({"error": message}, ensure_ascii=False).encode("utf-8")


def _request_body(handler, timeout):
    if handler.headers.get_content_type() != "application/json":
        return None, _error(415, "Use application/json.")
    lengths = handler.headers.get_all("Content-Length", [])
    if handler.headers.get("Transfer-Encoding") is not None or len(lengths) != 1:
        return None, _error(400, "Provide a valid Content-Length header.")
    if not re.fullmatch(r"[0-9]+", lengths[0]):
        return None, _error(400, "Provide a valid Content-Length header.")
    digits = lengths[0].lstrip("0")
    if len(digits) > 5:
        return None, _error(413, "The request body exceeds the 16 KiB limit.")
    size = int(digits) if digits else 0
    if size > MAX_DISPATCH_JSON_BYTES:
        return None, _error(413, "The request body exceeds the 16 KiB limit.")
    if size == 0:
        return None, _error(400, "Send valid UTF-8 JSON.")

    previous_timeout = handler.connection.gettimeout()
    try:
        handler.connection.settimeout(timeout)
        body = handler.rfile.read(size)
    except TimeoutError:
        return None, _error(408, "The request timed out while reading the body.")
    finally:
        handler.connection.settimeout(previous_timeout)
    if len(body) != size:
        return None, _error(400, "The request body is incomplete.")
    return body, None


def forward_dispatch(handler, base, target, *, timeout):
    """Forward a whitelisted path and only the caller's optional Authorization."""
    if target.scheme or target.netloc or target.query or target.fragment:
        handler.close_connection = True
        return _error(400, "The request path is invalid.")
    if not (
        (handler.command == "GET" and target.path in {DISPATCH_READ_PATH, OPTIMIZATION_PATH, SIMULATION_PATH})
        or (handler.command == "POST" and (is_dispatch_write(target.path) or target.path in {OPTIMIZATION_EVENTS, SIMULATION_PATH}))
    ):
        return _error(405, "This dispatch or planning request is unsupported.")

    authorizations = handler.headers.get_all("Authorization", [])
    if len(authorizations) > 1:
        return _error(400, "The Authorization header is invalid.")
    headers = {"Accept": "application/json"}
    if authorizations:
        authorization = authorizations[0]
        if len(authorization) > 1024 or any(not " " <= char <= "~" for char in authorization):
            return _error(400, "The Authorization header is invalid.")
        headers["Authorization"] = authorization

    body = None
    if handler.command == "POST":
        body, error = _request_body(handler, timeout)
        if error:
            handler.close_connection = True
            return error
        headers["Content-Type"] = "application/json"

    try:
        request = Request(base + target.path, data=body, headers=headers, method=handler.command)
        try:
            response = _OPENER.open(request, timeout=timeout)
        except HTTPError as error:
            response = error
        with response:
            if 300 <= response.code < 400:
                return _error(502, "The upstream service returned a redirect.")
            invalid_status = response.code if response.code >= 400 else 502
            if response.headers.get_content_type() != "application/json":
                return _error(invalid_status, "The upstream service returned an invalid response.")
            content = response.read()
            try:
                data = json.loads(content)
            except (ValueError, RecursionError):
                return _error(invalid_status, "The upstream service returned an invalid response.")
            if not isinstance(data, dict):
                return _error(invalid_status, "The upstream service returned an invalid response.")
            return response.code, content
    except (HTTPException, OSError, ValueError):
        return _error(502, "The upstream service is temporarily unavailable.")
