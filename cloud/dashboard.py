import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error

from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

from confluent_kafka import Consumer, KafkaException

from fleetguard.kafka_security import kafka_connection_settings
from fleetguard.public_mount import mounted_target, public_asset, public_base_path
from fleetguard.dispatch_proxy import (DISPATCH_READ_PATH, OPTIMIZATION_EVENTS, OPTIMIZATION_PATH, SIMULATION_PATH,
                                       forward_dispatch, is_dispatch_write)


ROOT = Path(__file__).resolve().parent
if not (ROOT / "server.py").is_file():
    ROOT = ROOT.parent
PUBLIC = (ROOT / "public").resolve()

BACKEND = "http://127.0.0.1:3000"
INGEST_URL = BACKEND + "/api/telemetry"
OPTIMIZATION_INGEST_URL = BACKEND + "/api/optimization/result"

STOP = threading.Event()


def required(name):
    value = os.environ.get(name)

    if not value or not value.strip():
        raise RuntimeError(f"Missing environment variable: {name}")

    return value


# ============================================================
# Public HTTP gateway
# ============================================================

class GatewayHandler(BaseHTTPRequestHandler):

    def log_message(self, *args):
        # Avoid excessive logs from dashboard refresh requests.
        pass

    def respond(self, status, body, content_type):

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

        if self.command != "HEAD":
            self.wfile.write(body)

    def serve_dispatch(self, target):
        status, body = forward_dispatch(self, BACKEND, target, timeout=10)
        return self.respond(status, body, "application/json; charset=utf-8")

    def serve_request(self):

        prefix = getattr(self.server, "public_base_path", "")
        try:
            target, redirect = mounted_target(self.path, prefix)
            path = unquote(target.path, errors="strict")
        except ValueError:
            return self.send_error(400)
        if redirect:
            self.send_response(308)
            self.send_header("Location", redirect)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if self.command == "GET" and target.path in {DISPATCH_READ_PATH, OPTIMIZATION_PATH, SIMULATION_PATH}:
            return self.serve_dispatch(target)

        if path == "/healthz":
            return self.respond(
                200,
                b'{"status":"running"}',
                "application/json",
            )

        # Expose only the read-only FleetGuard APIs.
        is_read_api = (
            path in {"/api/fleet", "/api/intelligence"}
            or re.fullmatch(
                r"/api/vehicles/[^/]+/track",
                path,
            )
        )

        if is_read_api:

            endpoint = BACKEND + target.path

            if target.query:
                endpoint += "?" + target.query

            try:
                with urllib.request.urlopen(
                    endpoint,
                    timeout=10,
                ) as response:

                    return self.respond(
                        response.status,
                        response.read(),
                        response.headers.get(
                            "Content-Type",
                            "application/json",
                        ),
                    )

            except urllib.error.HTTPError as error:
                return self.respond(
                    error.code,
                    b'{"error":"Backend request failed"}',
                    "application/json",
                )

            except Exception:
                return self.respond(
                    502,
                    b'{"error":"Backend unavailable"}',
                    "application/json",
                )

        # Never expose the private telemetry ingestion API.
        if path.startswith("/api/"):
            return self.send_error(404)

        try:
            asset = public_asset(PUBLIC, target.path, prefix)
        except PermissionError:
            return self.send_error(403)
        if asset is None:
            return self.send_error(404)
        content, mime_type = asset
        return self.respond(200, content, mime_type)

    def do_GET(self):
        self.serve_request()

    def do_HEAD(self):
        self.serve_request()

    def do_POST(self):
        try:
            target, redirect = mounted_target(self.path, getattr(self.server, "public_base_path", ""))
        except ValueError:
            return self.send_error(400)
        if redirect is None and (is_dispatch_write(target.path) or target.path in {OPTIMIZATION_EVENTS, SIMULATION_PATH}):
            return self.serve_dispatch(target)
        self.send_error(405)


# ============================================================
# Start existing FleetGuard backend
# ============================================================

def start_backend(token):

    env = os.environ.copy()
    if env.get("KAFKA_OPTIMIZATION_RESULT_TOPIC", "").strip():
        env["FLEET_OPTIMIZATION_MODE"] = "remote"
    dispatch_token = env.get("FLEET_DISPATCH_TOKEN", "").strip()
    env["FLEET_DISPATCH_ENABLED"] = env.get("FLEET_DISPATCH_ENABLED", "1") if dispatch_token else "0"

    env.update({
        "FLEET_MODE": "live",
        "FLEET_LOG_DIR": env.get("FLEET_LOG_DIR") or str(ROOT / "logs" / "condense"),
        "FLEET_INGEST_TOKEN": token,
        "FLEET_HOST": "127.0.0.1",
        "FLEET_PORT": "3000",
        "PORT": "3000",
        "portNumber": "3000",
    })

    process = subprocess.Popen(
        [sys.executable, "-u", "server.py"],
        cwd=ROOT,
        env=env,
    )

    return process


def wait_backend(process):

    for _ in range(60):

        if STOP.is_set():
            raise RuntimeError("Startup stopped")

        if process.poll() is not None:
            raise RuntimeError("FleetGuard backend exited")

        try:
            with urllib.request.urlopen(
                BACKEND + "/api/fleet",
                timeout=2,
            ) as response:

                if response.status == 200:
                    print("BACKEND_READY", flush=True)
                    return

        except Exception:
            STOP.wait(1)

    raise RuntimeError("Backend startup timeout")


# ============================================================
# Kafka -> private FleetGuard API
# ============================================================

def make_consumer():
    try:
        settings = kafka_connection_settings(os.environ, required)
    except ValueError as error:
        raise RuntimeError(str(error)) from None

    offset_reset = os.environ.get(
        "KAFKA_OFFSET_RESET",
        "latest",
    ).strip().lower()

    if offset_reset not in {"latest", "earliest"}:
        raise RuntimeError("Invalid offset reset policy")

    return Consumer({
        **settings,
        "group.id": required("KAFKA_GROUP_ID"),
        "client.id": "fleetguard-cloud-dashboard",
        "auto.offset.reset": offset_reset,
        "enable.auto.commit": False,
        "enable.auto.offset.store": False,
        "allow.auto.create.topics": False,
        "reconnect.backoff.ms": 1000,
        "reconnect.backoff.max.ms": 10000,
        "log_level": 4,
    })


def forward_event(event, token, *, url=INGEST_URL):

    body = json.dumps(
        event,
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")

    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )

    with urllib.request.urlopen(
        request,
        timeout=10,
    ) as response:

        if response.status != 202:
            raise RuntimeError(
                f"Ingest failed: HTTP {response.status}"
            )


def commit_message(consumer, message):

    partitions = consumer.commit(
        message=message,
        asynchronous=False,
    )

    if not partitions:
        raise RuntimeError("Kafka commit not acknowledged")

    for partition in partitions:
        if partition.error is not None:
            raise KafkaException(partition.error)


def consume(consumer, process, token):

    topic = required("KAFKA_INPUT_TOPIC")
    plan_topic = os.environ.get("KAFKA_OPTIMIZATION_RESULT_TOPIC", "").strip()
    run_id = os.environ.get("FLEET_SIMULATION_RUN_ID", "").strip()
    if plan_topic == topic:
        raise RuntimeError("Optimization result and telemetry topics must be distinct")
    topics = [topic, plan_topic] if plan_topic else [topic]

    def on_assign(client, partitions):
        print(
            f"KAFKA_ASSIGNED | partitions={len(partitions)}",
            flush=True,
        )

    consumer.subscribe(
        topics,
        on_assign=on_assign,
    )

    print(f"DASHBOARD_SUBSCRIBED | topics={len(topics)}", flush=True)

    received = 0
    skipped = 0

    while not STOP.is_set():

        if process.poll() is not None:
            raise RuntimeError("FleetGuard backend stopped")

        message = consumer.poll(1.0)

        if message is None:
            continue

        if message.error():
            raise KafkaException(message.error())

        try:
            event = json.loads(
                message.value().decode("utf-8")
            )

            plan_result = bool(plan_topic and message.topic() == plan_topic)
            if plan_result:
                valid = (
                    isinstance(event, dict) and event.get("event_type") == "optimization_result"
                    and isinstance(event.get("snapshot"), dict)
                )
            else:
                valid = (isinstance(event, dict) and isinstance(event.get("vehicleId"), str)
                         and isinstance(event.get("timestamp"), str))

        except (ValueError, TypeError, AttributeError):
            valid = False
        if run_id and valid:
            valid = event.get("runId") == run_id

        if not valid:

            commit_message(consumer, message)

            skipped += 1

            if skipped == 1 or skipped % 100 == 0:
                print(
                    f"SKIPPED_INVALID | count={skipped}",
                    flush=True,
                )

            continue

        # Commit only after the dashboard accepts the event.
        forward_event(event, token, url=OPTIMIZATION_INGEST_URL if plan_result else INGEST_URL)
        commit_message(consumer, message)

        received += 1

        if received == 1 or received % 100 == 0:

            print(
                f"DASHBOARD_RECEIVED | count={received}",
                flush=True,
            )


# ============================================================
# Cloud application entry point
# ============================================================

def main():

    signal.signal(
        signal.SIGTERM,
        lambda *_: STOP.set(),
    )

    signal.signal(
        signal.SIGINT,
        lambda *_: STOP.set(),
    )

    token = secrets.token_hex(32)

    process = None
    consumer = None
    gateway = None

    print("FLEETGUARD_CLOUD_START | version=0.1.0", flush=True)

    try:
        prefix = public_base_path(os.environ.get("FLEET_PUBLIC_BASE_PATH", ""))

        process = start_backend(token)

        wait_backend(process)

        port = int(
            os.environ.get("portNumber") or "8080"
        )

        if port == 3000:
            raise RuntimeError(
                "External port must differ from backend port"
            )

        gateway = ThreadingHTTPServer(
            ("0.0.0.0", port),
            GatewayHandler,
        )
        gateway.public_base_path = prefix

        gateway_thread = threading.Thread(
            target=gateway.serve_forever,
            daemon=True,
        )

        gateway_thread.start()

        print(
            f"DASHBOARD_HTTP_READY | port={port}",
            flush=True,
        )

        consumer = make_consumer()

        consume(consumer, process, token)

    except Exception as error:

        print(
            f"CLOUD_ERROR | {type(error).__name__}",
            flush=True,
        )

        # Do not print credentials or arbitrary exception details.
        if isinstance(error, RuntimeError):
            print(str(error), flush=True)

        return 1

    finally:

        if consumer is not None:
            consumer.close()

        if gateway is not None:
            gateway.shutdown()
            gateway.server_close()

        if process is not None:

            process.terminate()

            try:
                process.wait(timeout=10)

            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

        print("FLEETGUARD_CLOUD_STOP", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
