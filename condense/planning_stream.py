"""Adapt broker messages to the shared optimization session."""

import json

from fleetguard.planning import PlanningError
from fleetguard.simulation_runtime import OPERATOR_EVENTS, plan_result
from fleetguard.telemetry import parse_timestamp


class PlanningStream:
    def __init__(self, session, output_topic, *, interval=15, run_id=None):
        self.session = session
        self.output_topic = output_topic
        self.interval = interval
        self.run_id = run_id
        self._last_output = float("-inf")

    def result(self, identifier):
        key = self.run_id.encode() if self.run_id else b"fleetguard-optimization"
        return self.output_topic, key, plan_result(self.session.view(), identifier, self.run_id)

    def observe(self, telemetry, quality, now):
        changed = self.session.observe(telemetry, quality)
        if self.run_id and quality["accepted"] and quality["trusted"]:
            changed = self.session.tick(parse_timestamp(telemetry["timestamp"])) or changed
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
        if self.run_id and (not isinstance(event, dict) or event.get("runId") != self.run_id):
            raise PlanningError("The business message belongs to a different simulation run.")
        if self.run_id and isinstance(event.get("type"), str) and event["type"] in OPERATOR_EVENTS:
            submitted = event.pop("submittedAtSimulation", None)
            self.session.apply(event, observed_at=submitted)
        else:
            self.session.apply(event)
        return self.result(event["eventId"])
