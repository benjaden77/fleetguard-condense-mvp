"""OpenRouteService HGV alternatives and telemetry-based road cost estimates."""

import json
import os
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from http.client import HTTPException
from math import cos, hypot, isfinite, radians
from threading import Lock
from time import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .quality import distance_m
from .telemetry import parse_timestamp


_ORS_ENDPOINT = "https://api.heigit.org/openrouteservice/v2/directions/driving-hgv/geojson"
_HGV_FIELDS = {
    "lengthM": ("length", 1), "widthM": ("width", 1), "heightM": ("height", 1),
    "grossWeightKg": ("weight", 1000), "axleLoadKg": ("axleload", 1000),
}
_MAX_ORS_RESPONSE_BYTES = 4 * 1024 * 1024
_METERS_PER_DEGREE = 111_195


class RouteProviderError(RuntimeError):
    """A routing request failed or returned no usable road geometry."""


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _finite(value):
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def _positive(value):
    return _finite(value) and value > 0


def _lat_lon(latitude, longitude):
    if not (_finite(latitude) and abs(latitude) <= 90 and _finite(longitude) and abs(longitude) <= 180):
        raise ValueError("Route coordinates are outside the GPS bounds.")
    return latitude, longitude


def _road_id(from_id, to_id, coordinates, source):
    payload = json.dumps([from_id, to_id, coordinates, source], separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()[:24]


def _candidate(origin, destination, distance_km, duration_minutes, coordinates, source, vehicle, hgv_profile=None):
    rate = vehicle.get("fuelLitersPer100Km")
    fuel = distance_km * rate / 100 if _positive(rate) else None
    result = {
        "id": _road_id(origin["id"], destination["id"], coordinates, source),
        "fromId": origin["id"], "toId": destination["id"],
        "distanceKm": round(distance_km, 6), "durationMinutes": round(duration_minutes, 6),
        "fuelLiters": round(fuel, 6) if fuel is not None else None,
        "coordinates": coordinates, "hgvAllowed": True if hgv_profile else None,
        "estimateSource": source, "travelEstimateSource": source,
        "fuelEstimateSource": "configured_vehicle_rate" if fuel is not None else "unavailable",
        "restrictionEvidence": "openrouteservice_hgv_map_profile" if hgv_profile else "unverified",
    }
    if hgv_profile:
        result["evaluatedHgvProfile"] = hgv_profile
    if hgv_profile and _positive(vehicle.get("maxCargoKg")):
        result["maxCargoKg"] = vehicle["maxCargoKg"]
    return result


def _demo_candidate(origin, destination, vehicle):
    distance = distance_m(origin, destination) / 1000
    return _candidate(
        origin, destination, distance, distance / 40 * 60,
        [[origin["latitude"], origin["longitude"]], [destination["latitude"], destination["longitude"]]],
        "demo_straight_line", vehicle,
    )


def _ors_request(origin, destination, vehicle, alternatives):
    options = {"vehicle_type": "hgv"}
    restrictions = {
        target: vehicle[source] / divisor
        for source, (target, divisor) in _HGV_FIELDS.items() if _positive(vehicle.get(source))
    }
    if type(vehicle.get("hazmat")) is bool:
        restrictions["hazmat"] = vehicle["hazmat"]
    if restrictions:
        options["profile_params"] = {"restrictions": restrictions}
    payload = {
        "coordinates": [
            [origin["longitude"], origin["latitude"]],
            [destination["longitude"], destination["latitude"]],
        ],
        "instructions": False,
        "options": options,
    }
    # The hosted alternative-routes algorithm is limited to 100 km.
    if alternatives > 1 and distance_m(origin, destination) <= 100_000:
        payload["alternative_routes"] = {"target_count": alternatives, "share_factor": 0.6, "weight_factor": 1.4}
    complete = len(restrictions) == len(_HGV_FIELDS) + 1
    profile = {key: vehicle[key] for key in (*_HGV_FIELDS, "hazmat")} if complete else None
    return payload, profile


def _ors_candidates(result, origin, destination, vehicle, profile, limit):
    if not isinstance(result, dict) or result.get("type") != "FeatureCollection":
        raise RouteProviderError("OpenRouteService returned an invalid route response.")
    features = result.get("features")
    if not isinstance(features, list):
        raise RouteProviderError("OpenRouteService returned an invalid route response.")

    routes = {}
    for feature in features:
        try:
            geometry = feature["geometry"]
            summary = feature["properties"]["summary"]
            if geometry["type"] != "LineString" or not _positive(summary["distance"]) or not _positive(summary["duration"]):
                continue
            coords = [list(_lat_lon(point[1], point[0])) for point in geometry["coordinates"]]
            if len(coords) < 2 or all(point == coords[0] for point in coords):
                continue
        except (TypeError, KeyError, IndexError, ValueError):
            continue
        route = _candidate(
            origin, destination, summary["distance"] / 1000, summary["duration"] / 60,
            coords, "openrouteservice_hgv", vehicle, profile,
        )
        routes.setdefault(route["id"], route)
        if len(routes) == limit:
            break
    if not routes:
        raise RouteProviderError("OpenRouteService returned no usable road route.")
    return list(routes.values())


class RouteProvider:
    def __init__(self, mode="offline", *, api_key=None, fallback="none", timeout=6, opener=None):
        if mode not in {"offline", "demo", "ors"} or fallback not in {"none", "demo"}:
            raise ValueError("Route provider must be offline, demo or ors, and fallback must be none or demo.")
        if mode == "ors" and (
            not isinstance(api_key, str) or not api_key or len(api_key) > 1024
            or any(not "!" <= char <= "~" for char in api_key)
        ):
            raise ValueError("Provide a valid FLEET_ORS_API_KEY to enable the OpenRouteService provider.")
        if not _positive(timeout):
            raise ValueError("Routing timeout must be positive.")
        self.mode = mode
        self.fallback = fallback
        self._api_key = api_key
        self._timeout = timeout
        self._opener = opener or build_opener(_NoRedirects())

    def candidates(self, origin, destination, *, vehicle=None, max_alternatives=3):
        """Return road geometry and costs between explicit site coordinates."""
        if type(max_alternatives) is not int or not 1 <= max_alternatives <= 3:
            raise ValueError("Request between one and three routes.")
        vehicle = vehicle or {}
        for point in (origin, destination):
            _lat_lon(point.get("latitude"), point.get("longitude"))
            if not isinstance(point.get("id"), str) or not point["id"]:
                raise ValueError("Route sites require an id.")
        if origin["id"] == destination["id"] or distance_m(origin, destination) <= 0:
            return []
        if self.mode == "offline":
            return []
        if self.mode == "demo":
            return [_demo_candidate(origin, destination, vehicle)]
        try:
            return self._find_ors(origin, destination, vehicle, max_alternatives)
        except RouteProviderError:
            if self.fallback != "demo":
                raise
            return [{**_demo_candidate(origin, destination, vehicle), "fallbackReason": "openrouteservice_unavailable"}]

    def _read_ors(self, payload):
        request = Request(
            _ORS_ENDPOINT, method="POST", data=json.dumps(payload, allow_nan=False).encode("utf-8"),
            headers={"Authorization": self._api_key, "Content-Type": "application/json", "Accept": "application/geo+json"},
        )
        with self._opener.open(request, timeout=self._timeout) as response:
            content = response.read(_MAX_ORS_RESPONSE_BYTES + 1)
        if len(content) > _MAX_ORS_RESPONSE_BYTES:
            raise RouteProviderError("OpenRouteService response exceeds the route size limit.")
        return json.loads(content)

    def _find_ors(self, origin, destination, vehicle, limit):
        payload, profile = _ors_request(origin, destination, vehicle, limit)
        try:
            try:
                result = self._read_ors(payload)
            except HTTPError as error:
                # A winding route can exceed the hosted alternative distance even when
                # its endpoints are close. A retry keeps the same HGV restrictions.
                retry_primary = error.code == 400 and "alternative_routes" in payload
                error.close()
                if not retry_primary:
                    raise
                del payload["alternative_routes"]
                result = self._read_ors(payload)
        except HTTPError as error:
            code = error.code
            error.close()
            raise RouteProviderError(f"OpenRouteService could not provide a route (HTTP {code}).") from None
        except (OSError, HTTPException, ValueError, RecursionError):
            raise RouteProviderError("OpenRouteService could not provide a usable response.") from None
        return _ors_candidates(result, origin, destination, vehicle, profile, limit)


def route_provider_from_env(environ=None):
    env = os.environ if environ is None else environ
    return RouteProvider(
        env.get("FLEET_ROUTE_PROVIDER", "offline").strip().lower(),
        api_key=env.get("FLEET_ORS_API_KEY", "").strip(),
        fallback=env.get("FLEET_ROUTE_FALLBACK", "none").strip().lower(),
    )


@dataclass(frozen=True)
class RoadCostConfig:
    max_gap_seconds: float = 15.0
    max_sample_age_seconds: float = 7 * 86400
    max_intervals: int = 20_000
    min_intervals_per_section: int = 3
    min_section_coverage: float = 0.5
    matching_radius_m: float = 35.0
    section_length_m: float = 400.0
    minimum_motion_m: float = 3.0


@dataclass(frozen=True)
class _TelemetryPoint:
    at: float
    vehicle_type: str | None
    gps: dict
    trusted: bool
    odometer_km: float | None
    fuel_lph: float | None


@dataclass(frozen=True)
class _Interval:
    from_gps: dict
    to_gps: dict
    vehicle_type: str | None
    at: float
    bucket: str
    distance_m: float
    duration_seconds: float
    fuel_liters: float | None


@dataclass
class _Evidence:
    matches: list = field(default_factory=list)
    distance_m: float = 0
    duration_seconds: float = 0
    fuel_distance_m: float = 0
    fuel_liters: float = 0

    def add(self, start, end, sample, fraction):
        distance = sample.distance_m * fraction
        self.matches.append((start, end, sample.fuel_liters is not None))
        self.distance_m += distance
        self.duration_seconds += sample.duration_seconds * fraction
        if sample.fuel_liters is not None:
            self.fuel_distance_m += distance
            self.fuel_liters += sample.fuel_liters * fraction

    def get(self, metric, length, config):
        ranges = [(start, end) for start, end, has_fuel in self.matches if metric == "travel" or has_fuel]
        if len(ranges) < config.min_intervals_per_section or _covered(ranges) < config.min_section_coverage * length:
            return None
        if metric == "travel":
            return self.duration_seconds / 60 / self.distance_m
        return self.fuel_liters / self.fuel_distance_m


def _covered(ranges):
    right = float("-inf")
    span = 0
    for start, end in sorted(ranges):
        span += max(0, end - max(start, right))
        right = max(right, end)
    return span


def _bucket(instant):
    at = datetime.fromtimestamp(instant, UTC)
    start_hour = (at.hour // 6) * 6
    day = "weekday" if at.weekday() < 5 else "weekend"
    return f"{day}_{start_hour:02d}-{start_hour + 6:02d}_utc"


class _RouteGeometry:
    def __init__(self, coordinates, radius):
        lat, lon = _lat_lon(*coordinates[0])
        self.origin = lat, lon
        self.lon_scale = cos(radians(lat)) * _METERS_PER_DEGREE
        points = [self.project(*_lat_lon(*pair)) for pair in coordinates]
        span = max(max(values) - min(values) for values in zip(*points))
        self.cell_size = max(4 * radius, 100, span / 100)
        self.cells = defaultdict(list)
        self.length_m = 0
        for (x, y), (end_x, end_y) in zip(points, points[1:]):
            dx, dy = end_x - x, end_y - y
            length = hypot(dx, dy)
            if not length:
                continue
            segment = (x, y, dx, dy, length, self.length_m)
            self.length_m += length
            first_x, first_y = self.cell(min(x, end_x) - radius, min(y, end_y) - radius)
            last_x, last_y = self.cell(max(x, end_x) + radius, max(y, end_y) + radius)
            for ix in range(first_x, last_x + 1):
                for iy in range(first_y, last_y + 1):
                    self.cells[ix, iy].append(segment)

    def project(self, latitude, longitude):
        lat, lon = self.origin
        wrapped_longitude = (longitude - lon + 180) % 360 - 180
        return wrapped_longitude * self.lon_scale, (latitude - lat) * _METERS_PER_DEGREE

    def cell(self, x, y):
        return int(x // self.cell_size), int(y // self.cell_size)

    def nearest(self, point):
        x, y = self.project(point["latitude"], point["longitude"])
        distance, along = float("inf"), 0
        projected = None
        for x0, y0, dx, dy, length, offset in self.cells.get(self.cell(x, y), ()):
            portion = ((x - x0) * dx + (y - y0) * dy) / (length * length)
            portion = min(1, max(0, portion))
            lateral = hypot(x - x0 - portion * dx, y - y0 - portion * dy)
            if lateral < distance:
                distance, along = lateral, offset + portion * length
                projected = (x0 + portion * dx, y0 + portion * dy)
        return distance, along, projected

    def unproject(self, x, y):
        latitude, longitude = self.origin
        return latitude + y / _METERS_PER_DEGREE, (longitude + x / self.lon_scale + 180) % 360 - 180


class RoadPositionMatcher:
    """Optional display coordinates along nearby roads with provider geometry."""

    _radius_m = 30

    def __init__(self):
        self._indexes = {}

    def match(self, point, routes):
        accuracy = point.get("accuracyM")
        if not _positive(accuracy) or accuracy > 25:
            return None
        try:
            latitude, longitude = _lat_lon(point.get("latitude"), point.get("longitude"))
        except ValueError:
            return None
        if abs(latitude) > 85:
            return None
        verified = {
            route["id"]: route["coordinates"] for route in routes
            if route.get("estimateSource") == "openrouteservice_hgv"
            and isinstance(route.get("coordinates"), (list, tuple)) and len(route["coordinates"]) >= 2
        }
        if self._indexes.keys() != verified.keys():
            indexes = {}
            for identifier, coords in verified.items():
                try:
                    indexes[identifier] = self._indexes.get(identifier) or _RouteGeometry(coords, self._radius_m)
                except (TypeError, ValueError, IndexError):
                    continue
            self._indexes = indexes
        matches = []
        for geometry in self._indexes.values():
            distance, _, projected = geometry.nearest(point)
            if projected and distance <= min(self._radius_m, max(12, accuracy + 5)):
                lat, lon = geometry.unproject(*projected)
                matches.append({"latitude": lat, "longitude": lon, "source": "openrouteservice_hgv", "distanceM": distance})
        if not matches:
            return None
        best = min(matches, key=lambda candidate: candidate["distanceM"])
        if any(candidate["distanceM"] - best["distanceM"] <= 5 and distance_m(best, candidate) > 8 for candidate in matches):
            return None
        return {"latitude": round(best["latitude"], 7), "longitude": round(best["longitude"], 7),
                "source": best["source"], "distanceM": round(best["distanceM"], 1)}


class RoadCostModel:
    def __init__(self, config=None):
        self.config = config or RoadCostConfig()
        if (
            not all(_positive(getattr(self.config, name)) for name in (
                "max_gap_seconds", "max_sample_age_seconds", "matching_radius_m",
                "section_length_m", "minimum_motion_m", "min_section_coverage",
            ))
            or self.config.min_section_coverage > 1
            or any(type(value) is not int or value < 1 for value in (
                self.config.max_intervals, self.config.min_intervals_per_section,
            ))
        ):
            raise ValueError("Road cost limits must be positive and section coverage must be at most one.")
        self._previous = {}
        self._intervals = deque(maxlen=self.config.max_intervals)
        self._lock = Lock()

    def observe(self, event, quality, vehicle_type=None):
        """Learn from adjacent trusted fixes in a vehicle's event-time order."""
        if not quality["accepted"]:
            return
        vehicle_id = event["vehicleId"]
        at = parse_timestamp(event["timestamp"])
        current = _TelemetryPoint(
            at, vehicle_type or event.get("vehicleType"),
            {"latitude": event["latitude"], "longitude": event["longitude"]},
            quality["trusted"], event.get("odometerKm"), event.get("fuelConsumptionLph"),
        )
        with self._lock:
            previous = self._previous.get(vehicle_id)
            if previous is not None and at <= previous.at:
                return
            self._previous[vehicle_id] = current
            if previous is None or not previous.trusted or not current.trusted or previous.vehicle_type != current.vehicle_type:
                return
            elapsed = at - previous.at
            if elapsed > self.config.max_gap_seconds:
                return
            if (
                _finite(previous.odometer_km) and _finite(current.odometer_km)
                and current.odometer_km < previous.odometer_km
            ):
                return
            distance = distance_m(previous.gps, current.gps)
            if distance < self.config.minimum_motion_m:
                return
            rates = previous.fuel_lph, current.fuel_lph
            fuel = sum(rates) / 2 * elapsed / 3600 if all(_finite(rate) and rate >= 0 for rate in rates) else None
            self._intervals.append(_Interval(
                previous.gps, current.gps, current.vehicle_type, at, _bucket((at + previous.at) / 2),
                distance, elapsed, fuel,
            ))

    def _match(self, geometry, vehicle_type, bucket, now_seconds):
        cutoff = now_seconds - self.config.max_sample_age_seconds
        exact = defaultdict(_Evidence)
        same_type = defaultdict(_Evidence)
        count = 0
        distance = duration = fuel = 0
        fuel_samples = 0
        section = self.config.section_length_m
        radius = self.config.matching_radius_m
        with self._lock:
            samples = tuple(self._intervals)
        for sample in samples:
            if sample.vehicle_type != vehicle_type or not cutoff <= sample.at <= now_seconds:
                continue
            lateral_a, a, _ = geometry.nearest(sample.from_gps)
            lateral_b, b, _ = geometry.nearest(sample.to_gps)
            if max(lateral_a, lateral_b) > radius or not 0.55 <= (b - a) / sample.distance_m <= 1.8:
                continue
            count += 1
            distance += sample.distance_m
            duration += sample.duration_seconds
            if sample.fuel_liters is not None:
                fuel_samples += 1
                fuel += sample.fuel_liters
            index = int(a // section)
            while index * section < b:
                start, end = max(a, index * section), min(b, (index + 1) * section)
                fraction = (end - start) / (b - a)
                same_type[index].add(start, end, sample, fraction)
                if sample.bucket == bucket:
                    exact[index].add(start, end, sample, fraction)
                index += 1
        return exact, same_type, {
            "sampleCount": count, "observedDistanceKm": round(distance / 1000, 6),
            "observedDurationSeconds": round(duration, 3), "fuelSampleCount": fuel_samples,
            "observedFuelLiters": round(fuel, 6) if fuel_samples else None,
        }

    def _blend(self, metric, baseline, baseline_source, geometry_length, exact, same_type, scale):
        section = self.config.section_length_m
        total = covered = 0
        missing = False
        sources = set()
        for index in range(int(geometry_length // section) + 1):
            length = min(section, geometry_length - index * section)
            if length <= 0:
                continue
            preferred = exact.get(index)
            all_hours = same_type.get(index)
            rate = preferred.get(metric, length, self.config) if preferred is not None else None
            if rate is not None:
                sources.add("telemetry_vehicle_type_time_bucket")
            elif all_hours is not None:
                rate = all_hours.get(metric, length, self.config)
                if rate is not None:
                    sources.add("telemetry_vehicle_type")
            if rate is None:
                if baseline is None:
                    missing = True
                else:
                    total += baseline * length / geometry_length
                    sources.add(baseline_source)
            else:
                covered += length
                total += rate * length * scale
        source = "unavailable" if missing else next(iter(sources)) if len(sources) == 1 else "mixed"
        return (None if missing else total), source, round(100 * covered / geometry_length, 2)

    def _observed_sections(self, geometry, exact, same_type):
        section = self.config.section_length_m
        sampled = []
        for index, evidence in sorted(same_type.items())[:20]:
            start = index * section
            length = min(section, geometry.length_m - start)
            if length <= 0:
                continue
            preferred = exact.get(index)
            rate = preferred.get("fuel", length, self.config) if preferred else None
            source = "telemetry_vehicle_type_time_bucket"
            if rate is None:
                rate = evidence.get("fuel", length, self.config)
                source = "telemetry_vehicle_type" if rate is not None else "insufficient_samples"
            sampled.append({
                "fromKm": round(start / 1000, 3), "toKm": round((start + length) / 1000, 3),
                "source": source, "fuelLitersPer100Km": round(rate * 100_000, 2) if rate is not None else None,
                "fuelCoveragePct": round(100 * _covered([
                    (begin, end) for begin, end, has_fuel in evidence.matches if has_fuel
                ]) / length, 1),
            })
        return sampled

    def estimate(self, candidate, *, vehicle_type=None, departure_at, now_seconds=None, include_sections=False):
        """Blend recent same-type, same-direction evidence with the original estimates."""
        departure = parse_timestamp(departure_at) if isinstance(departure_at, str) else departure_at
        now = time() if now_seconds is None else now_seconds
        cfg = self.config
        bucket = _bucket(departure)
        coords = candidate.get("coordinates", ())
        geometry = _RouteGeometry(coords, cfg.matching_radius_m) if len(coords) >= 2 else None
        baseline_time, baseline_fuel = candidate["durationMinutes"], candidate.get("fuelLiters")
        time_source = candidate.get("travelEstimateSource", candidate["estimateSource"])
        fuel_source = candidate.get("fuelEstimateSource", "unavailable" if baseline_fuel is None else candidate["estimateSource"])
        evidence = {
            "vehicleType": vehicle_type, "timeBucket": bucket, "method": "coarse_directional_geometry",
            "sampleCount": 0, "observedDistanceKm": 0, "observedDurationSeconds": 0,
            "fuelSampleCount": 0, "observedFuelLiters": None, "travelCoveragePct": 0, "fuelCoveragePct": 0,
        }
        if geometry is None or not geometry.length_m:
            return {**candidate, "travelEstimateSource": time_source, "fuelEstimateSource": fuel_source, "roadEvidence": evidence}
        exact, same_type, matched = self._match(geometry, vehicle_type, bucket, now)
        if include_sections:
            matched["sampledSections"] = self._observed_sections(geometry, exact, same_type)
        scale = candidate["distanceKm"] * 1000 / geometry.length_m
        minutes, time_source, travel_coverage = self._blend(
            "travel", baseline_time, time_source, geometry.length_m, exact, same_type, scale,
        )
        fuel, fuel_source, fuel_coverage = self._blend(
            "fuel", baseline_fuel, fuel_source, geometry.length_m, exact, same_type, scale,
        )
        return {
            **candidate, "durationMinutes": round(minutes, 6) if minutes is not None else None,
            "fuelLiters": round(fuel, 6) if fuel is not None else None,
            "travelEstimateSource": time_source, "fuelEstimateSource": fuel_source,
            "roadEvidence": {**evidence, **matched, "travelCoveragePct": travel_coverage, "fuelCoveragePct": fuel_coverage},
        }
