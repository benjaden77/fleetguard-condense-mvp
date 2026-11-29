import os
import json
import re
import urllib.request
import urllib.error

from pathlib import Path
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)

from fleetguard.planning_english import localize_legacy_planning_view
from fleetguard.public_mount import mounted_target, public_asset, public_base_path
from fleetguard.dispatch_proxy import (
    DISPATCH_READ_PATH,
    OPTIMIZATION_EVENTS,
    OPTIMIZATION_PATH,
    SIMULATION_PATH,
    forward_dispatch,
    is_dispatch_write,
    is_https_dispatch_base,
)


ROOT = Path(__file__).resolve().parent
PUBLIC = (ROOT / "public").resolve()

CLOUD_URL = os.environ.get(
    "FLEET_CLOUD_URL", ""
).rstrip("/")

HOST = "127.0.0.1"
PORT = 3000


class FleetGuardHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # Keep periodic refresh logs quiet.
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "X-Content-Type-Options", "nosniff"
        )
        super().end_headers()

    def send_json(self, status, data):
        body = json.dumps(
            data, ensure_ascii=False
        ).encode("utf-8")

        self.send_raw_json(status, body)

    def send_raw_json(self, status, body):
        self.send_content(status, body, "application/json; charset=utf-8")

    def send_content(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header(
            "Content-Length", str(len(body))
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def serve_dispatch(self, target):
        if not is_https_dispatch_base(CLOUD_URL):
            return self.send_json(503, {"error": "Dispatch and planning require a configured HTTPS cloud address."})
        status, body = forward_dispatch(self, CLOUD_URL, target, timeout=8)
        if status in (404, 405) and target.path == SIMULATION_PATH and self.command == "GET":
            return self.send_json(200, {"enabled": False, "canWrite": False})
        if 200 <= status < 300 and target.path in {OPTIMIZATION_PATH, OPTIMIZATION_EVENTS}:
            return self.send_json(status, localize_legacy_planning_view(json.loads(body)))
        return self.send_raw_json(status, body)

    def serve_request(self):
        prefix = getattr(self.server, "public_base_path", "")
        try:
            target, redirect = mounted_target(self.path, prefix)
        except ValueError:
            return self.send_json(400, {"error": "The request path is invalid."})
        if redirect:
            self.send_response(308)
            self.send_header("Location", redirect)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        path = target.path
        if self.command == "GET" and path in {DISPATCH_READ_PATH, OPTIMIZATION_PATH, SIMULATION_PATH}:
            return self.serve_dispatch(target)

        # Local service health check.
        if path == "/healthz":
            self.send_json(200, {
                "status": "running",
                "source": "condense_cloud",
            })
            return

        # Allow read-only FleetGuard APIs.
        expected_key = {"/api/fleet": "vehicles", "/api/intelligence": "quality"}.get(path)
        if re.fullmatch(r"/api/vehicles/[^/]+/track", path):
            expected_key = "points"
        if expected_key and self.command == "GET":
            remote_url = CLOUD_URL + path

            if target.query:
                remote_url += "?" + target.query

            try:
                request = urllib.request.Request(
                    remote_url,
                    headers={
                        "Accept": "application/json",
                    },
                )

                with urllib.request.urlopen(
                    request, timeout=8
                ) as response:
                    data = json.load(response)

                if (
                    not isinstance(data, dict)
                    or expected_key not in data
                ):
                    raise ValueError(
                        "Unexpected cloud response"
                    )

                self.send_json(200, data)

            except urllib.error.HTTPError as error:

                print(
                    f"CLOUD_HTTP_ERROR | {error.code}",
                    flush=True,
                )

                self.send_json(error.code, {
                    "error": "Cloud API request failed",
                })

            except (
                OSError,
                ValueError,
                TypeError,
            ) as error:

                print(
                    f"CLOUD_ERROR | "
                    f"{type(error).__name__}",
                    flush=True,
                )

                self.send_json(502, {
                    "error": "Cloud API unavailable",
                })

            return

        # Block other API endpoints.
        if path.startswith("/api/"):
            self.send_json(404, {
                "error": "API not available",
            })
            return

        try:
            asset = public_asset(PUBLIC, target.path, prefix)
        except ValueError:
            return self.send_error(400)
        except PermissionError:
            return self.send_error(403)
        if asset is None:
            return self.send_error(404)
        content, mime_type = asset
        return self.send_content(200, content, mime_type)

    def do_GET(self):
        self.serve_request()

    def do_HEAD(self):
        self.serve_request()

    def do_POST(self):
        try:
            target, redirect = mounted_target(self.path, getattr(self.server, "public_base_path", ""))
        except ValueError:
            return self.send_json(400, {"error": "The request path is invalid."})
        if redirect is None and (is_dispatch_write(target.path) or target.path in {OPTIMIZATION_EVENTS, SIMULATION_PATH}):
            return self.serve_dispatch(target)
        self.send_json(405, {"error": "This write endpoint is unavailable."})


def main():

    if not PUBLIC.is_dir():
        raise RuntimeError("public directory not found")

    if not is_https_dispatch_base(CLOUD_URL):
        raise RuntimeError("Set FLEET_CLOUD_URL to an HTTPS cloud address.")
    prefix = public_base_path(os.environ.get("FLEET_PUBLIC_BASE_PATH", ""))

    print("=" * 55)
    print("FleetGuard Local Visualization")
    print("=" * 55)
    print(f"Local: http://{HOST}:{PORT}/")
    print(f"Cloud: {CLOUD_URL}")
    print("Mode: Condense live telemetry")
    print("Refresh: controlled by cloud API")
    print("Press Ctrl+C to stop.")
    print("=" * 55)

    with ThreadingHTTPServer(
        (HOST, PORT),
        FleetGuardHandler,
    ) as server:
        server.public_base_path = prefix

        try:
            server.serve_forever()

        except KeyboardInterrupt:
            print("\nFleetGuard stopped.")


if __name__ == "__main__":
    main()
