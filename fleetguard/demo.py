"""Generate a reproducible local sample fleet and rolling track history."""

from dataclasses import dataclass
from math import atan2, cos, degrees, inf, sin, tau
from time import time

from .telemetry import index_events, iso_timestamp


_STEP = 10
_DURATION = 22 * 60


@dataclass(frozen=True)
class _DemoVehicle:
    id: str
    name: str
    latitude: float
    longitude: float
    phase: float
    speed: float
    stop_after_minutes: int | None = None
    ignition_when_stopped: bool = False
    stale: bool = False


_VEHICLES = (
    _DemoVehicle("TRUCK_001", "Tata Signa 4825", 11.886, 75.738, 0.28, 29),
    _DemoVehicle("TRUCK_002", "Ashok Leyland 4825", 11.899, 75.750, 0.21, 24),
    _DemoVehicle("TRUCK_003", "BharatBenz 3523R", 11.891, 75.758, 0.12, 18, 3, True),
    _DemoVehicle("TRUCK_004", "Eicher Pro 6028", 11.881, 75.752, 0.34, 21, 7),
    _DemoVehicle("TRUCK_005", "Tata Signa 4825", 11.898, 75.736, 0.71, 26, stale=True),
)


def _step_start(instant):
    return int(instant // _STEP) * _STEP


class DemoSource:
    def __init__(self, stale_ms=30_000, *, clock=time):
        self._clock = clock
        self._started_at = clock()
        self._origin = _step_start(self._started_at - _DURATION)
        self._stale_end = _step_start(self._started_at - stale_ms / 1000 - _STEP)

    def snapshot(self):
        latest = _step_start(self._clock())
        return {
            **index_events(self._events(latest)),
            "rejectedRecords": 0,
            "skippedFiles": 0,
        }

    def _events(self, latest):
        for vehicle in _VEHICLES:
            end = self._stale_end if vehicle.stale else latest
            start = min(self._origin, end) if vehicle.stale else max(self._origin, end - _DURATION)
            parked_at = (
                inf if vehicle.stop_after_minutes is None
                else self._started_at - vehicle.stop_after_minutes * 60
            )
            for instant in range(start, end + 1, _STEP):
                stopped = instant >= parked_at
                angle = (min(instant, parked_at) - self._origin) / 340 + vehicle.phase * tau
                latitude = vehicle.latitude + 0.007 * sin(angle) + 0.0015 * sin(angle * 2)
                longitude = vehicle.longitude + 0.011 * cos(angle) + 0.0012 * cos(angle * 3)
                heading = atan2(
                    -sin(angle) * 0.011 - sin(angle * 3) * 0.0036,
                    cos(angle) * 0.007 + cos(angle * 2) * 0.003,
                )
                yield {
                    "vehicleId": vehicle.id,
                    "vehicleName": vehicle.name,
                    "timestamp": iso_timestamp(instant),
                    "latitude": round(latitude, 6),
                    "longitude": round(longitude, 6),
                    "speedKmh": 0 if stopped else round(vehicle.speed + 4 * sin(angle * 3), 1),
                    "ignition": vehicle.ignition_when_stopped if stopped else True,
                    "accuracyM": round(4 + 1.5 * sin(angle * 4), 1),
                    "headingDeg": degrees(heading) % 360,
                }
