"""Adapt broker messages to the shared optimization session."""

import json

from fleetguard.planning import PlanningError


class PlanningStream:
    def __init__(self, session, output_topic, *, interval=15):
        self.session = session
        self.output_topic = output_topic
        self.interval = interval
        self._last_output = float("-inf")

    def result(self, identifier):
        return self.output_topic, b"fleetguard-optimization", {
            "event_type": "optimization_result",
            "eventId": identifier,
            "snapshot": self.session.view(),
        }

    def observe(self, telemetry, quality, now):
        changed = self.session.observe(telemetry, quality)
        if quality["accepted"] and (changed or now - self._last_output >= self.interval):
            self._last_output = now
            return self.result(f"telemetry:{telemetry['vehicleId']}:{telemetry['timestamp']}")
        return None

    def business(self, payload):
        if payload is None or len(payload) > 16 * 1024:
            raise PlanningError("The business message is missing or exceeds the 16 KiB limit.")
        try:
            event = json.loads(payload.decode("utf-8"))
        except (ValueError, RecursionError):
            raise PlanningError("The business message must be valid UTF-8 JSON.") from None
        self.session.apply(event)
        return self.result(event["eventId"])
