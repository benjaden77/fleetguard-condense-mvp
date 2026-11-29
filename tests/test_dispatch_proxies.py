"""Exercise bounded proxy requests, redirects and structured upstream responses."""

import json
import threading
import unittest
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

from fleetguard.dispatch_proxy import forward_dispatch, is_dispatch_write, is_https_dispatch_base


_AUTHORIZATION = "Bearer fixture-dispatch-only"


class _Backend(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, data):
        content = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        authorization = self.headers.get("Authorization")
        self.server.requests.append((self.path, authorization, self.headers.get("Cookie")))
        if self.server.redirect:
            self.send_response(302)
            self.send_header("Location", "/credential-capture")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if authorization is None:
            return self.reply(200, {"enabled": True, "canWrite": False, "requiresToken": True, "locked": True})
        if authorization != _AUTHORIZATION:
            return self.reply(401, {"error": "Invalid fixture authorization"})
        return self.reply(200, {"locked": False, "tasks": [{"id": "fixture"}]})

    def do_POST(self):
        content = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.requests.append((self.path, self.headers.get("Authorization"), content))
        return self.reply(409, {"error": "Version conflict", "version": 2})


def _request(method, body=b"", **headers):
    request_headers = Message()
    for name, value in headers.items():
        request_headers[name.replace("_", "-")] = str(value)
    connection = Mock()
    connection.gettimeout.return_value = None
    return SimpleNamespace(
        command=method, headers=request_headers, rfile=BytesIO(body),
        connection=connection, close_connection=False,
    )


class DispatchProxyTests(unittest.TestCase):
    def setUp(self):
        backend = ThreadingHTTPServer(("127.0.0.1", 0), _Backend)
        backend.requests = []
        backend.redirect = False
        thread = threading.Thread(target=backend.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(backend.server_close)
        self.addCleanup(backend.shutdown)
        self.backend = backend
        self.base = f"http://127.0.0.1:{backend.server_port}"

    def forward(self, request, route="/api/dispatch"):
        status, body = forward_dispatch(request, self.base, urlsplit(route), timeout=2)
        return status, json.loads(body)

    def test_guest_has_only_locked_metadata_and_forwarding_uses_supplied_auth_only(self):
        status, data = self.forward(_request("GET", Cookie="should-not-forward"))
        self.assertEqual(status, 200)
        self.assertTrue(data["locked"])
        self.assertNotIn("tasks", data)
        self.assertEqual(self.backend.requests[-1], ("/api/dispatch", None, None))

        status, data = self.forward(_request("GET", Authorization=_AUTHORIZATION))
        self.assertEqual(status, 200)
        self.assertEqual(data["tasks"], [{"id": "fixture"}])
        self.assertEqual(self.backend.requests[-1], ("/api/dispatch", _AUTHORIZATION, None))

        status, data = self.forward(_request("GET", Authorization="Bearer wrong"))
        self.assertEqual((status, data["error"]), (401, "Invalid fixture authorization"))

    def test_redirect_never_receives_authorization_at_destination(self):
        self.backend.redirect = True
        status, _ = self.forward(_request("GET", Authorization=_AUTHORIZATION))
        self.assertEqual(status, 502)
        self.assertEqual(self.backend.requests, [("/api/dispatch", _AUTHORIZATION, None)])

    def test_post_preserves_payload_and_structured_http_error(self):
        payload = b'{"action":"acknowledge","version":1}'
        request = _request(
            "POST", payload, Authorization=_AUTHORIZATION, Content_Type="application/json",
            Content_Length=len(payload),
        )
        status, data = self.forward(request, "/api/dispatch/alerts/ab_10-z")
        self.assertEqual(status, 409)
        self.assertEqual(data, {"error": "Version conflict", "version": 2})
        self.assertEqual(self.backend.requests, [("/api/dispatch/alerts/ab_10-z", _AUTHORIZATION, payload)])

    def test_post_rejects_oversized_and_disallowed_routes_without_an_upstream_call(self):
        request = _request(
            "POST", Authorization=_AUTHORIZATION, Content_Type="application/json", Content_Length=16_385,
        )
        self.assertEqual(self.forward(request, "/api/dispatch/tasks")[0], 413)
        self.assertEqual(self.forward(request, "/api/telemetry")[0], 405)
        self.assertEqual(self.forward(request, "/api/dispatch/alerts/a/b")[0], 405)
        self.assertEqual(self.forward(request, "/api/dispatch/tasks?next=elsewhere")[0], 400)
        self.assertEqual(self.backend.requests, [])
        self.assertTrue(is_dispatch_write("/api/dispatch/alerts/" + "x" * 64))
        self.assertFalse(is_dispatch_write("/api/dispatch/alerts/" + "x" * 65))

    def test_dispatch_cloud_base_must_be_an_explicit_https_location(self):
        self.assertTrue(is_https_dispatch_base("https://cloud.example/dashboard"))
        for base in (
            "http://cloud.example", "https://", "https://user@cloud.example",
            "https://cloud.example/?key=x", "https://cloud.example/#fragment", "https://cloud.example:70000",
        ):
            self.assertFalse(is_https_dispatch_base(base))
