import argparse
import json
import os
import sys
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from fleetguard.demo import DemoSource
from fleetguard.live_ingest import valid_token


RETRY_DELAYS = (0.5, 1, 2, 4, 8)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class FleetReceiver:
    def __init__(self, url, token):
        if not valid_token(token):
            raise ValueError("Set FLEET_INGEST_TOKEN to match the server.")
        parsed_url = urlsplit(url)
        loopback = parsed_url.hostname in {"127.0.0.1", "localhost", "::1"}
        allowed = parsed_url.scheme == "https" or (parsed_url.scheme == "http" and loopback)
        if not allowed or not parsed_url.hostname or parsed_url.username or parsed_url.password:
            raise ValueError("Use HTTPS or a local HTTP endpoint without credentials in the URL.")
        self.url = url
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self.opener = build_opener(NoRedirect)

    def deliver(self, payload):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        for delay in (0, *RETRY_DELAYS):
            if delay:
                time.sleep(delay)
            request = Request(self.url, data=body, headers=self.headers, method="POST")
            try:
                with self.opener.open(request, timeout=8) as response:
                    status = response.status
            except HTTPError as error:
                status = error.code
                error.close()
            except (OSError, HTTPException):
                continue
            if status == 202:
                return True
            if status in (400, 413):
                return False
            if status != 429 and status < 500:
                raise RuntimeError(f"Receiver returned HTTP {status}.")
        raise RuntimeError("Receiver is unavailable after retries.")


def forward_stdin(receiver, stream):
    accepted = rejected = 0
    for line_number, line in enumerate(stream, 1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line.strip().removeprefix("\ufeff"))
        except json.JSONDecodeError:
            print(f"Line {line_number}: invalid JSON.", file=sys.stderr, flush=True)
            rejected += 1
            continue
        if receiver.deliver(payload):
            accepted += 1
        else:
            rejected += 1
            print(f"Line {line_number}: the receiver rejected this event.", file=sys.stderr, flush=True)
    print(f"Delivery finished: {accepted} accepted lines, {rejected} rejected lines.", flush=True)
    return int(bool(rejected))


def forward_demo(receiver):
    source = DemoSource()
    delivered = {}
    print("Streaming synthetic GPS events over HTTP. Press Ctrl+C to stop.", flush=True)
    while True:
        latest = [track[-1] for track in source.snapshot()["tracks"].values()]
        events = [event for event in latest if delivered.get(event["vehicleId"]) != event["timestamp"]]
        if events:
            if not receiver.deliver(events):
                raise RuntimeError("Receiver rejected synthetic telemetry.")
            delivered.update((event["vehicleId"], event["timestamp"]) for event in events)
            print(f"Delivered {len(events)} GPS events.", flush=True)
        time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description="Forward NDJSON telemetry to FleetGuard")
    parser.add_argument("--demo", action="store_true", help="Continuously forward synthetic vehicle events")
    args = parser.parse_args()
    try:
        receiver = FleetReceiver(
            os.environ.get("FLEET_INGEST_URL", "http://127.0.0.1:3000/api/telemetry"),
            os.environ.get("FLEET_INGEST_TOKEN"),
        )
        if args.demo:
            return forward_demo(receiver)
        sys.stdin.reconfigure(encoding="utf-8")
        return forward_stdin(receiver, sys.stdin)
    except KeyboardInterrupt:
        return 130
    except (ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
