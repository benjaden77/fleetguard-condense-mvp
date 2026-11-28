"""Shared incremental computation for the stream worker and the dashboard."""

from collections import Counter, deque

from .analytics import operational_summary
from .anomaly import Lifecycle
from .geofence import GeofenceEngine
from .quality import QualityEngine
from .risk import RiskEngine
from .state_engine import StateEngine
from .telemetry import parse_timestamp
from .trip_engine import TripEngine


class FleetIntelligence:
    def __init__(self, *, quality_config=None, state_config=None, zones=(), routes=(),
                 geofence_options=None, trip_options=None, risk_options=None):
        self.quality = QualityEngine(quality_config)
        self.state = StateEngine(state_config)
        self.geofence = GeofenceEngine(zones, routes, **(geofence_options or {}))
        self.trips = TripEngine(**(trip_options or {}))
        self.risk = RiskEngine(**(risk_options or {}))
        self.gps_lifecycles = {}
        self.events = deque(maxlen=300)
        self.alerts = deque(maxlen=300)
        self.quality_by_vehicle = {}
        self.quality_counts = Counter()
        self.quality_reasons = Counter()

    def observe(self, event):
        quality = self.quality.observe(event)
        self.quality_counts["total"] += 1
        self.quality_counts["accepted"] += int(quality["accepted"])
        self.quality_counts["trusted"] += int(quality["accepted"] and quality["trusted"])
        self.quality_reasons.update(quality["reasons"])
        if not quality["accepted"]:
            return quality, []

        vehicle_id = event["vehicleId"]
        self.quality_by_vehicle[vehicle_id] = quality
        gps_state = self.gps_lifecycles.setdefault(vehicle_id, Lifecycle())
        now = parse_timestamp(event["timestamp"])
        gps_alert = gps_state.check(
            vehicle_id, "gps_quality", now, "warning",
            not quality["trusted"], 0, {"reasons": quality["reasons"], "score": quality["score"]},
        )
        geofence_events = self.geofence.observe(event, quality)
        state_input = {**event, "plannedStop": True} if self.geofence.is_planned_stop(vehicle_id, now) else event
        alerts = self.state.observe(state_input, quality)
        if gps_alert is not None:
            alerts.append(gps_alert)
        events = alerts + geofence_events + self.trips.observe(event, quality)
        self.risk.observe(event, quality)
        self._record(events)
        return quality, events

    def _record(self, events):
        self.risk.record_alerts(event for event in events if event["type"] != "gps_quality")
        self.events.extend(events)
        self.alerts.extend(event for event in events if event["severity"] in {"warning", "high", "critical"})

    def tick(self, now_seconds):
        events = self.state.tick(now_seconds) + self.trips.tick(now_seconds)
        self._record(events)
        return events

    def snapshot(self, now_seconds):
        trips = self.trips.snapshot()
        return {
            "quality": self.quality_snapshot(),
            "geofences": self.geofence.snapshot(now_seconds),
            "trips": trips,
            "operations": operational_summary(trips, now_seconds),
            "risk": self.risk.snapshot(now_seconds),
            "alerts": sorted(self.alerts, key=lambda item: item["timestamp"], reverse=True),
            "events": sorted(self.events, key=lambda item: item["timestamp"], reverse=True),
        }

    def quality_snapshot(self):
        return {
            **{key: self.quality_counts[key] for key in ("total", "accepted", "trusted")},
            "rejected": self.quality_counts["total"] - self.quality_counts["trusted"],
            "duplicate": self.quality_reasons["duplicate_timestamp"],
            "outOfOrder": self.quality_reasons["out_of_order"],
            "byReason": dict(self.quality_reasons),
        }
