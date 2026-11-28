"""Build deterministic domain events and track sustained rule lifecycles."""

from dataclasses import dataclass
from hashlib import sha256
from json import dumps

from .telemetry import iso_timestamp


def domain_event(vehicle_id, kind, timestamp_seconds, severity, phase, details, *, subject=None):
    timestamp = iso_timestamp(timestamp_seconds)
    key = dumps([vehicle_id, kind, timestamp, phase, subject], ensure_ascii=False, separators=(",", ":"))
    return {
        "id": sha256(key.encode("utf-8")).hexdigest()[:32],
        "type": kind,
        "vehicleId": vehicle_id,
        "timestamp": timestamp,
        "severity": severity,
        "phase": phase,
        "details": details,
    }


@dataclass
class Lifecycle:
    since: float | None = None
    incident_id: str | None = None

    def check(self, vehicle_id, kind, when, severity, condition, duration, details):
        """Use None to break pending evidence while leaving a confirmed incident open."""
        if condition is not True:
            self.since = None
            if condition is False and self.incident_id is not None:
                result = domain_event(
                    vehicle_id, kind, when, severity, "resolved",
                    {**details, "incidentId": self.incident_id},
                )
                self.incident_id = None
                return result
            return None
        if self.incident_id is not None:
            return None
        if self.since is None:
            self.since = when
        if when - self.since < duration:
            return None
        result = domain_event(
            vehicle_id, kind, when, severity, "started",
            {**details, "observedSince": iso_timestamp(self.since)},
        )
        self.incident_id = result["id"]
        return result
