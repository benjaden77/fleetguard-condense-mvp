import hmac
import json
import os
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fleetguard.telemetry import normalize_event


MAX_REQUEST_BYTES = 256 * 1024
MAX_BATCH_EVENTS = 500
ROTATE_AT_BYTES = 4 * 1024 * 1024


def timestamp_now():
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def valid_token(token):
    return bool(token and len(token) >= 24 and token.isascii() and all("!" <= char <= "~" for char in token))


class LiveIngest:
    def __init__(self, directory, token):
        if not valid_token(token):
            raise ValueError("FLEET_INGEST_TOKEN must contain at least 24 visible ASCII characters")

        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.authorization = f"Bearer {token}".encode("ascii")
        self.run_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
        self.lock = threading.Lock()
        self.bytes_written = 0
        self.part = 1
        self.received_events = 0
        self.last_received_at = None

    def authorized(self, value):
        return hmac.compare_digest(value.encode("latin-1", errors="replace"), self.authorization)

    def metadata(self):
        with self.lock:
            return {"receivedEvents": self.received_events, "lastReceivedAt": self.last_received_at}

    def receive(self, payload):
        records = payload if isinstance(payload, list) else [payload]
        if not 1 <= len(records) <= MAX_BATCH_EVENTS:
            return 400, {"error": f"A request must contain 1 to {MAX_BATCH_EVENTS} telemetry records."}

        events = []
        for index, record in enumerate(records):
            event = normalize_event(record)
            if event is None:
                return 400, {"error": "The telemetry record contains invalid fields.", "invalidIndex": index}
            if event.get("runId"):
                event["receivedAt"] = timestamp_now()
            events.append(event)

        content = "".join(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n" for event in events).encode("utf-8")
        with self.lock:
            if self.bytes_written + len(content) > ROTATE_AT_BYTES:
                self.bytes_written = 0
                self.part += 1
            path = self.directory / f"stream-{self.run_id}-{self.part:05d}.ndjson"
            with path.open("ab") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            self.bytes_written += len(content)
            self.received_events += len(events)
            self.last_received_at = timestamp_now()
            return 202, {"accepted": len(events), "receivedAt": self.last_received_at}
