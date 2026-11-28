"""Assess ordered telemetry and retain the most recent credible position."""

from collections import OrderedDict
from dataclasses import dataclass, field
from math import asin, cos, radians, sin, sqrt

from .telemetry import parse_timestamp


@dataclass(frozen=True)
class QualityConfig:
    max_accuracy_m: float = 50.0
    max_travel_kmh: float = 180.0
    jump_margin_m: float = 15.0
    stationary_speed_kmh: float = 2.0
    stationary_travel_m: float = 25.0
    reported_speed_margin_kmh: float = 40.0
    max_sample_gap_seconds: float = 15.0
    frozen_radius_m: float = 3.0
    frozen_seconds: float = 15.0
    frozen_min_speed_kmh: float = 12.0
    odometer_margin_km: float = 0.10
    duplicate_window: int = 128


@dataclass
class _VehicleQuality:
    recent: OrderedDict = field(default_factory=OrderedDict)
    newest_at: float | None = None
    last_trusted: dict | None = None
    last_trusted_at: float | None = None
    previous: dict | None = None
    moving_anchor: dict | None = None
    moving_anchor_at: float | None = None


def distance_m(point_a, point_b):
    """Measure great-circle distance between two latitude/longitude points."""
    lat_a = radians(point_a["latitude"])
    lat_b = radians(point_b["latitude"])
    delta_lat = lat_b - lat_a
    delta_lon = radians(point_b["longitude"] - point_a["longitude"])
    chord = sin(delta_lat / 2) ** 2 + cos(lat_a) * cos(lat_b) * sin(delta_lon / 2) ** 2
    return 2 * 6_371_008.8 * asin(sqrt(min(1.0, chord)))


def _location(event):
    return {
        "timestamp": event["timestamp"],
        "latitude": event["latitude"],
        "longitude": event["longitude"],
        "accuracyM": event.get("accuracyM"),
    }


class QualityEngine:
    def __init__(self, config=None):
        self.config = config or QualityConfig()
        if self.config.duplicate_window < 1:
            raise ValueError("duplicate_window must be positive")
        self._vehicles = {}

    def observe(self, event):
        """Process a normalized event once, in each vehicle's arrival order."""
        vehicle = self._vehicles.setdefault(event["vehicleId"], _VehicleQuality())
        when = parse_timestamp(event["timestamp"])
        if when in vehicle.recent:
            reasons = ["duplicate_timestamp"]
            if event != vehicle.recent[when]:
                reasons.append("conflicting_duplicate")
            return self._result(vehicle, accepted=False, score=0, reasons=reasons)
        if vehicle.newest_at is not None and when <= vehicle.newest_at:
            return self._result(vehicle, accepted=False, score=0, reasons=["out_of_order"])

        reasons = []
        accuracy = event.get("accuracyM")
        if accuracy is not None and accuracy > self.config.max_accuracy_m:
            reasons.append(("low_gps_accuracy", 50))
        self._check_travel(vehicle, event, when, reasons)
        self._check_samples(vehicle, event, when, reasons)

        sample = event.copy()
        if not reasons:
            vehicle.last_trusted = sample
            vehicle.last_trusted_at = when
        vehicle.previous = sample
        vehicle.newest_at = when
        vehicle.recent[when] = sample
        if len(vehicle.recent) > self.config.duplicate_window:
            vehicle.recent.popitem(last=False)
        score = max(0, 100 - sum(penalty for _, penalty in reasons))
        return self._result(vehicle, accepted=True, score=score, reasons=[code for code, _ in reasons])

    @staticmethod
    def _result(vehicle, *, accepted, score, reasons):
        return {
            "accepted": accepted,
            "trusted": accepted and not reasons,
            "score": score,
            "reasons": reasons,
            "lastTrusted": _location(vehicle.last_trusted) if vehicle.last_trusted is not None else None,
        }

    def _usable_accuracy(self, event):
        accuracy = event.get("accuracyM")
        if accuracy is None or accuracy > self.config.max_accuracy_m:
            return 0
        return accuracy

    def _check_travel(self, vehicle, event, when, reasons):
        last = vehicle.last_trusted
        if last is None:
            return
        elapsed = when - vehicle.last_trusted_at
        minimum_travel = max(0, distance_m(last, event) - self._usable_accuracy(last) - self._usable_accuracy(event))
        possible_travel = elapsed * self.config.max_travel_kmh / 3.6
        if minimum_travel > possible_travel + self.config.jump_margin_m:
            reasons.append(("impossible_gps_jump", 70))
            return
        if elapsed > self.config.max_sample_gap_seconds:
            return
        current_speed = event.get("speedKmh")
        previous_speed = last.get("speedKmh")
        if current_speed is None or previous_speed is None:
            return
        reported_speed = max(current_speed, previous_speed)
        if reported_speed <= self.config.stationary_speed_kmh:
            if minimum_travel > self.config.stationary_travel_m:
                reasons.append(("stationary_travel_conflict", 50))
            return
        reported_travel = elapsed * (reported_speed + self.config.reported_speed_margin_kmh) / 3.6
        if minimum_travel > reported_travel + self.config.jump_margin_m:
            reasons.append(("reported_speed_travel_conflict", 50))

    def _check_samples(self, vehicle, event, when, reasons):
        if vehicle.previous is not None:
            elapsed = when - vehicle.newest_at
            previous_km = vehicle.previous.get("odometerKm")
            current_km = event.get("odometerKm")
            if previous_km is not None and current_km is not None:
                distance_km = current_km - previous_km
                possible_distance_km = elapsed * self.config.max_travel_kmh / 3600
                margin = self.config.odometer_margin_km
                if distance_km < -margin or distance_km > possible_distance_km + margin:
                    reasons.append(("odometer_discontinuity", 40))
            if elapsed > self.config.max_sample_gap_seconds:
                vehicle.moving_anchor = None
                vehicle.moving_anchor_at = None

        speed = event.get("speedKmh")
        if speed is None or speed < self.config.frozen_min_speed_kmh:
            vehicle.moving_anchor = None
            vehicle.moving_anchor_at = None
            return
        anchor = vehicle.moving_anchor
        if anchor is None or distance_m(anchor, event) > self.config.frozen_radius_m:
            vehicle.moving_anchor = _location(event)
            vehicle.moving_anchor_at = when
        elif when - vehicle.moving_anchor_at >= self.config.frozen_seconds:
            reasons.append(("frozen_gps_while_moving", 55))
