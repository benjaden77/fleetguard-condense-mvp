"""Rebuild derived dashboard views from retained telemetry when necessary."""

from threading import Lock

from .intelligence import FleetIntelligence
from .telemetry import _vehicle_status, iso_timestamp, latest_vehicles, parse_timestamp


def public_point(point):
    return {key: value for key, value in point.items() if key != "deviceId"}


class DashboardIntelligence:
    def __init__(self, options, *, collect_dispatch=False, planning=None):
        self._options = options
        self._planning = planning
        self._lock = Lock()
        self._snapshot = None
        self._events = ()
        self._engine = FleetIntelligence(**options)
        self._trusted_tracks = {}
        self._accepted_tracks = {}
        self._dispatch_events = [] if collect_dispatch else None

    def _update(self, snapshot, now):
        if self._snapshot is not snapshot:
            ordered = snapshot.get("orderedEvents")
            if ordered is None:
                ordered = tuple(event for track in snapshot["tracks"].values() for event in track)
            if ordered[:len(self._events)] != self._events:
                self._engine = FleetIntelligence(**self._options)
                self._events = ()
                self._trusted_tracks = {}
                self._accepted_tracks = {}
            for event in ordered[len(self._events):]:
                point = public_point(event)
                quality, events = self._engine.observe(point)
                if self._planning is not None:
                    self._planning.observe(point, quality)
                if self._dispatch_events is not None:
                    self._dispatch_events.extend(
                        event for event in events if event["type"] in {"geofence_enter", "geofence_exit"}
                    )
                if quality["accepted"]:
                    entry = {**point, "status": _vehicle_status(point)}
                    self._accepted_tracks[point["vehicleId"]] = [entry]
                    if quality["trusted"]:
                        self._trusted_tracks.setdefault(point["vehicleId"], []).append(entry)
            self._events = ordered
            self._snapshot = snapshot
        self._engine.tick(now)

    def fleet(self, snapshot, now, stale_ms):
        with self._lock:
            self._update(snapshot, now)
            vehicles = latest_vehicles(self._accepted_tracks, now, stale_ms)
            for index, vehicle in enumerate(vehicles):
                vehicle = public_point(vehicle)
                quality = self._engine.quality_by_vehicle.get(vehicle["vehicleId"])
                if quality is not None:
                    trusted = quality["lastTrusted"] or {}
                    vehicle.update(
                        latitude=trusted.get("latitude"),
                        longitude=trusted.get("longitude"),
                        accuracyM=trusted.get("accuracyM"),
                        positionTimestamp=trusted.get("timestamp"),
                        quality={key: quality[key] for key in ("trusted", "score", "reasons")},
                    )
                vehicles[index] = vehicle
            return vehicles

    def track(self, snapshot, vehicle_id, now):
        with self._lock:
            self._update(snapshot, now)
            return tuple(self._trusted_tracks.get(vehicle_id, ()))

    def snapshot(self, snapshot, now):
        with self._lock:
            self._update(snapshot, now)
            return {"generatedAt": iso_timestamp(now), **self._engine.snapshot(now)}

    def dispatch_view(self, snapshot, now, stale_ms):
        """Supply trusted crossings independently of the bounded dashboard event history."""
        with self._lock:
            self._update(snapshot, now)
            geofences = self._engine.geofence.snapshot(now)
            for entry in geofences["occupancy"]:
                observed = parse_timestamp(entry["enteredAt"]) + entry["dwellSeconds"]
                entry["stale"] = entry["stale"] or observed > now or now - observed >= stale_ms / 1000
            vehicles = [
                {"id": vehicle_id, "name": track[-1].get("vehicleName") or vehicle_id}
                for vehicle_id, track in sorted(self._accepted_tracks.items())
            ]
            ready = tuple(event for event in self._dispatch_events if parse_timestamp(event["timestamp"]) <= now)
            return geofences, vehicles, ready

    def ack_dispatch_events(self, events):
        if not events:
            return
        synced = {event["id"] for event in events}
        with self._lock:
            self._dispatch_events = [event for event in self._dispatch_events if event["id"] not in synced]
