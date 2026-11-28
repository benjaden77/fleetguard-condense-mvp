import os
import json
import re
import urllib.request
import urllib.error

from pathlib import Path
from http.server import (
    SimpleHTTPRequestHandler,
    ThreadingHTTPServer,
)
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"

CLOUD_URL = os.environ.get(
    "FLEET_CLOUD_URL", ""
).rstrip("/")

HOST = "127.0.0.1"
PORT = 3000


class FleetGuardHandler(SimpleHTTPRequestHandler):

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "application/javascript",
        ".css": "text/css",
        ".html": "text/html",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(
            *args,
            directory=str(PUBLIC),
            **kwargs,
        )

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

        self.send_response(status)
        self.send_header(
            "Content-Type",
            "application/json; charset=utf-8",
        )
        self.send_header(
            "Content-Length", str(len(body))
        )
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):

        target = urlsplit(self.path)
        path = target.path

        # Local service health check.
        if path == "/healthz":
            self.send_json(200, {
                "status": "running",
                "source": "condense_cloud",
            })
            return

        # Allow read-only FleetGuard APIs.
        is_fleet_api = path == "/api/fleet"

        is_track_api = bool(re.fullmatch(
            r"/api/vehicles/[^/]+/track",
            path,
        ))

        if is_fleet_api or is_track_api:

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

                expected_key = (
                    "vehicles" if is_fleet_api
                    else "points"
                )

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

        # Serve local HTML, CSS and JavaScript.
        super().do_GET()

    def do_POST(self):
        self.send_json(405, {
            "error": "Read-only visualization service",
        })

    def list_directory(self, path):
        self.send_error(403)


def main():

    if not PUBLIC.is_dir():
        raise RuntimeError("public directory not found")

    if not CLOUD_URL.startswith("https://"):
        raise RuntimeError(
            "Please set FLEET_CLOUD_URL first."
        )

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

        try:
            server.serve_forever()

        except KeyboardInterrupt:
            print("\nFleetGuard stopped.")


if __name__ == "__main__":
    main()