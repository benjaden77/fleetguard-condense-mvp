"""Detect vehicle journeys and measure time and distance between trusted samples."""

from collections import defaultdict, deque
from dataclasses import dataclass, field

from .anomaly import domain_event
from .quality import distance_m
from .telemetry import iso_timestamp, parse_timestamp

_MOVING_KMH = 2
_IDLE_FUEL_KMH = 0.5
_MAX_FUEL_LPH = 1000
_DAY_SECONDS = 24 * 60 * 60


def _status(point):
    speed = point.get("speedKmh")
    if speed is not None and speed >= _MOVING_KMH:
        return "moving"
    ignition = point.get("ignition")
    if ignition is False:
        return "stopped"
    if ignition is True and speed is not None:
        return "idling"
    return "unknown"


def _fuel_rate(point):
    rate = point.get("fuelConsumptionLph")
    return rate if type(rate) in (int, float) and 0 <= rate <= _MAX_FUEL_LPH else None


def _fuel_idle(point):
    speed = point.get("speedKmh")
    return point.get("ignition") is True and speed is not None and speed <= _IDLE_FUEL_KMH


@dataclass
class _Metrics:
    distance_m: float = 0
    moving_seconds: float = 0
    idle_seconds: float = 0
    stopped_seconds: float = 0
    unknown_seconds: float = 0
    gap_seconds: float = 0
    fuel_liters: float = 0
    fuel_seconds: float = 0
    idle_fuel_liters: float = 0
    idle_fuel_seconds: float = 0
    fuel_idle_eligible_seconds: float = 0
    completed_trips: int = 0

    def add(self, previous, current, elapsed, distance_fraction=1):
        state = _status(previous)
        if state == "moving":
            self.moving_seconds += elapsed
            self.distance_m += distance_m(previous, current) * distance_fraction
        elif state == "idling":
            self.idle_seconds += elapsed
        elif state == "stopped":
            self.stopped_seconds += elapsed
        else:
            self.unknown_seconds += elapsed

        idle = _fuel_idle(previous) and _fuel_idle(current)
        if idle:
            self.fuel_idle_eligible_seconds += elapsed
        first_rate, second_rate = _fuel_rate(previous), _fuel_rate(current)
        if first_rate is not None and second_rate is not None:
            volume = (first_rate + second_rate) / 2 * elapsed / 3600
            self.fuel_liters += volume
            self.fuel_seconds += elapsed
            if idle:
                self.idle_fuel_liters += volume
                self.idle_fuel_seconds += elapsed

    def snapshot(self):
        return {
            "distanceKm": round(self.distance_m / 1000, 4),
            "movingSeconds": round(self.moving_seconds, 3),
            "idleSeconds": round(self.idle_seconds, 3),
            "stoppedSeconds": round(self.stopped_seconds, 3),
            "unknownSeconds": round(self.unknown_seconds, 3),
            "gapSeconds": round(self.gap_seconds, 3),
            "fuelLiters": round(self.fuel_liters, 4) if self.fuel_seconds else None,
            "fuelCoverageSeconds": round(self.fuel_seconds, 3),
            "idleFuelLiters": round(self.idle_fuel_liters, 4) if self.idle_fuel_seconds else None,
            "idleFuelCoverageSeconds": round(self.idle_fuel_seconds, 3),
            "idleFuelEligibleSeconds": round(self.fuel_idle_eligible_seconds, 3),
        }


def _trip_event(kind, event, details):
    return domain_event(event["vehicleId"], kind, parse_timestamp(event["timestamp"]), "info", "occurred", details)


def _route_point(event):
    return {
        key: event.get(key)
        for key in ("timestamp", "latitude", "longitude", "speedKmh", "ignition")
    }


@dataclass
class _Trip:
    first: dict
    points: deque
    stops: deque
    metrics: _Metrics = field(default_factory=_Metrics)
    stop: dict | None = None
    start_id: str = field(init=False)
    point_count: int = 1
    stop_count: int = 0

    def __post_init__(self):
        self.start_id = _trip_event("trip_started", self.first, {})["id"]

    def append(self, point):
        self.points.append(_route_point(point))
        self.point_count += 1

    def close_stop(self, instant, minimum):
        if self.stop is None:
            return
        start = parse_timestamp(self.stop["startedAt"])
        if instant - start >= minimum:
            self.stops.append({
                **self.stop,
                "endedAt": iso_timestamp(instant),
                "durationSeconds": round(instant - start, 3),
            })
            self.stop_count += 1
        self.stop = None

    def snapshot(self, current, reason=None):
        current_stop = None
        if self.stop:
            duration = parse_timestamp(current["timestamp"]) - parse_timestamp(self.stop["startedAt"])
            current_stop = {**self.stop, "durationSeconds": round(duration, 3)}
        return {
            "id": self.start_id,
            "vehicleId": self.first["vehicleId"],
            "startedAt": self.first["timestamp"],
            "lastSampleAt": current["timestamp"],
            "endedAt": current["timestamp"] if reason else None,
            "endReason": reason,
            **self.metrics.snapshot(),
            "points": [point.copy() for point in self.points],
            "pointCount": self.point_count,
            "stops": [stop.copy() for stop in self.stops],
            "stopCount": self.stop_count,
            "currentStop": current_stop,
        }


class TripEngine:
    def __init__(
        self, *, max_gap_seconds=120, stopped_end_seconds=300, minimum_stop_seconds=10,
        max_trips_per_vehicle=50, max_points_per_trip=1500, max_stops_per_trip=200, daily_retention_days=31,
    ):
        timings = (max_gap_seconds, stopped_end_seconds, minimum_stop_seconds)
        if any(type(value) not in (int, float) or not 0 < value < float("inf") for value in timings):
            raise ValueError("Trip timing thresholds must be finite and positive.")
        retention = (max_trips_per_vehicle, max_points_per_trip, max_stops_per_trip, daily_retention_days)
        if any(type(value) is not int or value <= 0 for value in retention):
            raise ValueError("Trip retention limits must be positive integers.")
        self.max_gap_seconds = max_gap_seconds
        self.stopped_end_seconds = stopped_end_seconds
        self.minimum_stop_seconds = minimum_stop_seconds
        self.max_points_per_trip = max_points_per_trip
        self.max_stops_per_trip = max_stops_per_trip
        self.daily_retention_days = daily_retention_days
        self._previous = {}
        self._active = {}
        self._completed = defaultdict(lambda: deque(maxlen=max_trips_per_vehicle))
        self._totals = defaultdict(_Metrics)
        self._daily = defaultdict(dict)

    def _measure_day(self, vehicle_id, event, instant, previous, elapsed):
        day = int(instant // _DAY_SECONDS)
        days = self._daily[vehicle_id]
        days.setdefault(day, _Metrics())
        if elapsed is None:
            return
        first_instant = parse_timestamp(previous["timestamp"])
        first_day = int(first_instant // _DAY_SECONDS)
        first_retained = day - self.daily_retention_days + 1
        if first_day < day:
            for old_day in tuple(days):
                if old_day < first_retained:
                    del days[old_day]

        for day_number in range(max(first_day, first_retained), day + 1):
            start = max(first_instant, day_number * _DAY_SECONDS)
            end = min(instant, (day_number + 1) * _DAY_SECONDS)
            duration = end - start
            if duration <= 0:
                continue
            metrics = days.setdefault(day_number, _Metrics())
            if elapsed > self.max_gap_seconds:
                metrics.gap_seconds += duration
            else:
                metrics.add(previous, event, duration, duration / elapsed)

    def _finish(self, vehicle_id, point, reason):
        trip = self._active.pop(vehicle_id)
        trip.close_stop(parse_timestamp(point["timestamp"]), self.minimum_stop_seconds)
        completed = trip.snapshot(point, reason)
        self._completed[vehicle_id].append(completed)
        self._totals[vehicle_id].completed_trips += 1
        day = int(parse_timestamp(point["timestamp"]) // _DAY_SECONDS)
        self._daily[vehicle_id][day].completed_trips += 1
        return _trip_event("trip_ended", point, {
            "tripId": trip.start_id,
            "endReason": reason,
            "distanceKm": completed["distanceKm"],
            "movingSeconds": completed["movingSeconds"],
            "idleSeconds": completed["idleSeconds"],
            "stopCount": completed["stopCount"],
        })

    def observe(self, event, quality):
        if not quality["accepted"] or not quality["trusted"]:
            return []
        vehicle_id = event["vehicleId"]
        instant = parse_timestamp(event["timestamp"])
        previous = self._previous.get(vehicle_id)
        elapsed = instant - parse_timestamp(previous["timestamp"]) if previous is not None else None
        if elapsed is not None and elapsed <= 0:
            return []

        events = []
        totals = self._totals[vehicle_id]
        active = self._active.get(vehicle_id)
        if elapsed is not None:
            if elapsed > self.max_gap_seconds:
                totals.gap_seconds += elapsed
                if active:
                    events.append(self._finish(vehicle_id, previous, "telemetry_gap"))
                    active = None
            else:
                totals.add(previous, event, elapsed)
                if active:
                    active.metrics.add(previous, event, elapsed)
                    active.append(event)

        self._measure_day(vehicle_id, event, instant, previous, elapsed)
        self._previous[vehicle_id] = event.copy()
        state = _status(event)
        if active is None:
            if state == "moving":
                point = _route_point(event)
                active = _Trip(
                    first=event.copy(),
                    points=deque([point], maxlen=self.max_points_per_trip),
                    stops=deque(maxlen=self.max_stops_per_trip),
                )
                self._active[vehicle_id] = active
                events.append(_trip_event("trip_started", event, {"tripId": active.start_id}))
            return events

        if state in {"idling", "stopped"}:
            if active.stop is None:
                active.stop = {
                    "startedAt": event["timestamp"],
                    "latitude": event["latitude"],
                    "longitude": event["longitude"],
                }
            stopped_for = instant - parse_timestamp(active.stop["startedAt"])
            if state == "stopped":
                events.append(self._finish(vehicle_id, event, "ignition_off"))
            elif stopped_for >= self.stopped_end_seconds:
                events.append(self._finish(vehicle_id, event, "extended_stop"))
        else:
            active.close_stop(instant, self.minimum_stop_seconds)
        return events

    def tick(self, now_seconds):
        events = []
        for vehicle_id in sorted(self._active):
            point = self._previous[vehicle_id]
            if now_seconds - parse_timestamp(point["timestamp"]) > self.max_gap_seconds:
                events.append(self._finish(vehicle_id, point, "telemetry_gap"))
        return events

    def snapshot(self):
        return {
            "active": [
                trip.snapshot(self._previous[vehicle_id]) for vehicle_id, trip in sorted(self._active.items())
            ],
            "completed": [
                {
                    **trip,
                    "points": [point.copy() for point in trip["points"]],
                    "stops": [stop.copy() for stop in trip["stops"]],
                }
                for vehicle_id in sorted(self._completed)
                for trip in reversed(self._completed[vehicle_id])
            ],
            "totals": [
                {
                    "vehicleId": vehicle_id,
                    **metrics.snapshot(),
                    "completedTrips": metrics.completed_trips,
                    "activeTrips": int(vehicle_id in self._active),
                }
                for vehicle_id, metrics in sorted(self._totals.items())
            ],
            "daily": [
                {
                    "vehicleId": vehicle_id,
                    "date": iso_timestamp(day * _DAY_SECONDS)[:10],
                    **metrics.snapshot(),
                    "completedTrips": metrics.completed_trips,
                    "activeTrips": int(
                        vehicle_id in self._active
                        and day == int(parse_timestamp(self._previous[vehicle_id]["timestamp"]) // _DAY_SECONDS)
                    ),
                }
                for vehicle_id, days in sorted(self._daily.items())
                for day, metrics in sorted(days.items())
            ],
        }
