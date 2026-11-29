"""Rebuild derived dashboard views from retained telemetry when necessary."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from .geofence import GeofenceEngine
from .intelligence import FleetIntelligence
from .telemetry import _vehicle_status, iso_timestamp, latest_vehicles, parse_timestamp


def public_point(point):
    return {key: value for key, value in point.items() if key != "deviceId"}


class DashboardIntelligence:
    def __init__(self, options, *, collect_dispatch=False, planning=None, geography_path=None):
        self._options = options
        self._planning = planning
        self._geography_path = Path(geography_path) if geography_path else None
        if self._geography_path and self._geography_path.is_file():
            saved = json.loads(self._geography_path.read_text(encoding="utf-8"))
            self._options.update(zones=saved["zones"], routes=saved["routes"])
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
                    if self._planning is not None and (position := self._planning.match_road_position(vehicle)):
                        vehicle["roadPosition"] = position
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

    def add_geography(self, payload):
        """Add rules without altering existing dispatch references or replaying old crossings."""
        if not isinstance(payload, dict) or not payload or payload.keys() - {"zones", "routes"}:
            raise ValueError("Provide one or more zones or routes.")
        if any(not isinstance(rows, list) for rows in payload.values()) or not any(payload.values()):
            raise ValueError("Zones and routes must be arrays with at least one new rule.")
        with self._lock:
            next_config = {key: [*self._options[key], *payload.get(key, [])] for key in ("zones", "routes")}
            if any(len(rows) > 64 for rows in next_config.values()):
                raise ValueError("Use up to 64 geofences and 64 route corridors.")
            validated = GeofenceEngine(**next_config, **self._options["geofence_options"])
            if self._geography_path:
                self._geography_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = None
                try:
                    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self._geography_path.parent, delete=False) as file:
                        temporary = Path(file.name)
                        json.dump(next_config, file, allow_nan=False, ensure_ascii=False)
                    temporary.replace(self._geography_path)
                finally:
                    if temporary:
                        temporary.unlink(missing_ok=True)
            self._options.update(next_config)
            self._engine.geofence.zones = validated.zones
            self._engine.geofence.routes = validated.routes
            return {"zoneCount": len(validated.zones), "routeCount": len(validated.routes)}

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
