"""Configured geofences and route-corridor monitoring for trusted positions."""

from copy import deepcopy
from math import cos, hypot, isfinite, radians

from .anomaly import domain_event
from .quality import distance_m
from .telemetry import iso_timestamp, parse_timestamp

_EARTH_RADIUS_M = 6_371_008.8
_COORDINATE_EPSILON = 1e-10


def _number(value):
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def _coordinates(point):
    if not isinstance(point, (list, tuple)) or len(point) != 2:
        raise ValueError("Geofence and route points must be [latitude, longitude] pairs.")
    latitude, longitude = point
    if not (_number(latitude) and -90 <= latitude <= 90 and _number(longitude) and -180 <= longitude <= 180):
        raise ValueError("Geofence and route coordinates are outside the GPS bounds.")
    return latitude, longitude


def _points(value, minimum):
    if not isinstance(value, (list, tuple)):
        raise ValueError("Geofence and route points must be a list.")
    points = tuple(_coordinates(point) for point in value)
    if len(set(points)) < minimum:
        raise ValueError(f"At least {minimum} distinct GPS points are required.")
    return points


def _identity(config):
    if not isinstance(config, dict):
        raise ValueError("Each geofence or route must be an object.")
    identifier = config.get("id")
    name = config.get("name", identifier)
    if not isinstance(identifier, str) or not identifier.strip() or not isinstance(name, str) or not name.strip():
        raise ValueError("Geofences and routes require a nonempty id and name.")
    return {"id": identifier.strip(), "name": name.strip()}


def _positive(value, label):
    if not _number(value) or value <= 0:
        raise ValueError(f"{label} must be a positive number.")
    return value


def _zone(config):
    identity = _identity(config)
    category = config.get("category", "general")
    if not isinstance(category, str) or category not in {"general", "stop", "restricted"}:
        raise ValueError("Geofence category must be general, stop, or restricted.")
    identity["category"] = category
    if "points" in config:
        points = _points(config["points"], 3)
        return {**identity, "type": "polygon", "points": points}
    latitude, longitude = _coordinates((config.get("latitude"), config.get("longitude")))
    radius = _positive(config.get("radiusM"), "radiusM")
    return {**identity, "type": "circle", "latitude": latitude, "longitude": longitude, "radiusM": radius}


def _route(config):
    identity = _identity(config)
    points = _points(config.get("points"), 2)
    corridor = _positive(config.get("corridorM"), "corridorM")
    vehicle_ids = config.get("vehicleIds", ())
    if not isinstance(vehicle_ids, (list, tuple)) or any(
        not isinstance(vehicle_id, str) or not vehicle_id.strip() for vehicle_id in vehicle_ids
    ):
        raise ValueError("route vehicleIds must be a list of nonempty vehicle IDs.")
    return {**identity, "points": points, "corridorM": corridor, "vehicleIds": tuple(vehicle_id.strip() for vehicle_id in vehicle_ids)}


def _longitude_offset(longitude, origin):
    return (longitude - origin + 180) % 360 - 180


def _polygon_contains(points, latitude, longitude):
    origin = points[0][1]
    x = _longitude_offset(longitude, origin)
    inside = False
    for first, second in zip(points, (*points[1:], points[0])):
        y1, lon1 = first
        y2, lon2 = second
        x1, x2 = _longitude_offset(lon1, origin), _longitude_offset(lon2, origin)
        cross = (x - x1) * (y2 - y1) - (latitude - y1) * (x2 - x1)
        if (
            abs(cross) <= _COORDINATE_EPSILON
            and min(x1, x2) - _COORDINATE_EPSILON <= x <= max(x1, x2) + _COORDINATE_EPSILON
            and min(y1, y2) - _COORDINATE_EPSILON <= latitude <= max(y1, y2) + _COORDINATE_EPSILON
        ):
            return True
        if (y1 > latitude) != (y2 > latitude) and x < x1 + (x2 - x1) * (latitude - y1) / (y2 - y1):
            inside = not inside
    return inside


def _inside(zone, event):
    if zone["type"] == "circle":
        return distance_m(event, zone) <= zone["radiusM"]
    return _polygon_contains(zone["points"], event["latitude"], event["longitude"])


def _segment_distance(event, first, second):
    # Project each short road segment relative to its first point. Use the
    # shortest longitude offset so a corridor can cross the antimeridian.
    latitude_start, longitude_start = first
    longitude_scale = cos(radians((latitude_start + second[0]) / 2))
    x = radians(_longitude_offset(event["longitude"], longitude_start)) * longitude_scale
    y = radians(event["latitude"] - latitude_start)
    dx = radians(_longitude_offset(second[1], longitude_start)) * longitude_scale
    dy = radians(second[0] - latitude_start)
    length_squared = dx * dx + dy * dy
    if not length_squared:
        return distance_m(event, {"latitude": latitude_start, "longitude": longitude_start})
    fraction = (x * dx + y * dy) / length_squared
    if fraction <= 0:
        return distance_m(event, {"latitude": first[0], "longitude": first[1]})
    if fraction >= 1:
        return distance_m(event, {"latitude": second[0], "longitude": second[1]})
    return _EARTH_RADIUS_M * hypot(x - fraction * dx, y - fraction * dy)


class GeofenceEngine:
    def __init__(self, zones=(), routes=(), *, max_gap_seconds=120):
        if not isinstance(zones, (list, tuple)) or not isinstance(routes, (list, tuple)):
            raise ValueError("zones and routes must be lists.")
        self.zones = tuple(_zone(zone) for zone in zones)
        self.routes = tuple(_route(route) for route in routes)
        for configured in (self.zones, self.routes):
            if len(configured) != len({item["id"] for item in configured}):
                raise ValueError("Geofence and route IDs must be unique within their type.")
        self.max_gap_seconds = _positive(max_gap_seconds, "max_gap_seconds")
        self._positions = {}
        self._inside = {}
        self._deviations = {}
        self._restricted = {}

    def observe(self, event, quality):
        if not quality["accepted"] or not quality["trusted"]:
            return []
        instant = parse_timestamp(event["timestamp"])
        vehicle_id = event["vehicleId"]
        previous = self._positions.get(vehicle_id)
        if previous is not None and instant <= previous:
            return []
        continuous = previous is not None and instant - previous <= self.max_gap_seconds
        self._positions[vehicle_id] = instant
        events = []
        for zone in self.zones:
            key = (vehicle_id, zone["id"])
            occupancy = self._inside.get(key)
            present = _inside(zone, event)
            if not continuous:
                self._inside.pop(key, None)
                occupancy = None
            details = {"zoneId": zone["id"], "zoneName": zone["name"], "category": zone["category"]}
            if present and occupancy is None:
                self._inside[key] = {**details, "enteredAt": event["timestamp"], "estimatedEntry": not continuous}
                if continuous:
                    events.append(domain_event(vehicle_id, "geofence_enter", instant, "info", "occurred", details, subject=zone["id"]))
            elif not present and occupancy is not None:
                del self._inside[key]
                details["dwellSeconds"] = round(instant - parse_timestamp(occupancy["enteredAt"]), 3)
                details["estimatedEntry"] = occupancy["estimatedEntry"]
                details["enteredAt"] = occupancy["enteredAt"]
                details["lastInsideAt"] = iso_timestamp(previous)
                events.append(domain_event(vehicle_id, "geofence_exit", instant, "info", "occurred", details, subject=zone["id"]))

            if zone["category"] == "restricted":
                incident = self._restricted.get(key)
                if present and incident is None:
                    alert = domain_event(
                        vehicle_id, "restricted_zone", instant, "warning", "started", details, subject=zone["id"],
                    )
                    self._restricted[key] = alert["id"]
                    events.append(alert)
                elif not present and incident is not None:
                    del self._restricted[key]
                    events.append(domain_event(
                        vehicle_id, "restricted_zone", instant, "warning", "resolved",
                        {**details, "incidentId": incident}, subject=zone["id"],
                    ))
        for route in self.routes:
            if route["vehicleIds"] and vehicle_id not in route["vehicleIds"]:
                continue
            points = route["points"]
            distance = min(
                _segment_distance(event, start, end) for start, end in zip(points, points[1:])
            )
            key = (vehicle_id, route["id"])
            deviation = self._deviations.get(key)
            details = {
                "routeId": route["id"], "routeName": route["name"], "distanceM": round(distance, 1),
                "corridorM": route["corridorM"],
            }
            if distance > route["corridorM"]:
                if deviation is None:
                    started = domain_event(
                        vehicle_id, "route_deviation", instant, "warning", "started", details, subject=route["id"],
                    )
                    events.append(started)
                    deviation = {"since": event["timestamp"], "incidentId": started["id"]}
                self._deviations[key] = {**deviation, **details}
            elif deviation is not None:
                del self._deviations[key]
                events.append(domain_event(
                    vehicle_id, "route_deviation", instant, "warning", "resolved",
                    {**details, "incidentId": deviation["incidentId"]}, subject=route["id"],
                ))
        return events

    def is_planned_stop(self, vehicle_id, now_seconds=None):
        last_seen = self._positions.get(vehicle_id)
        if last_seen is None or (now_seconds is not None and now_seconds - last_seen > self.max_gap_seconds):
            return False
        return any(zone["category"] == "stop" and (vehicle_id, zone["id"]) in self._inside for zone in self.zones)

    def snapshot(self, now_seconds=None):
        occupancy = []
        for (vehicle_id, _zone_id), entry in sorted(self._inside.items()):
            last_seen = self._positions[vehicle_id]
            occupancy.append({
                "vehicleId": vehicle_id,
                **entry,
                "dwellSeconds": round(last_seen - parse_timestamp(entry["enteredAt"]), 3),
                "stale": now_seconds is not None and now_seconds - last_seen > self.max_gap_seconds,
            })
        return {
            "zones": deepcopy(list(self.zones)),
            "routes": deepcopy(list(self.routes)),
            "occupancy": occupancy,
            "deviations": [
                {
                    "vehicleId": vehicle_id,
                    **detail,
                    "stale": now_seconds is not None and now_seconds - self._positions[vehicle_id] > self.max_gap_seconds,
                }
                for (vehicle_id, _route_id), detail in sorted(self._deviations.items())
            ],
        }
