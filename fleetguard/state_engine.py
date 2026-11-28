"""Track vehicle operation, connectivity and health from normalized telemetry."""

from dataclasses import dataclass, field

from .anomaly import Lifecycle, domain_event
from .telemetry import parse_timestamp


@dataclass(frozen=True)
class StateConfig:
    moving_speed_kmh: float = 2.0
    idle_speed_kmh: float = 0.5
    overspeed_kmh: float = 90.0
    overspeed_seconds: float = 10.0
    prolonged_idle_seconds: float = 300.0
    prolonged_parking_seconds: float = 1800.0
    unexpected_stop_seconds: float = 60.0
    harsh_acceleration_mps2: float = 3.0
    harsh_braking_mps2: float = 3.5
    harsh_cooldown_seconds: float = 5.0
    offline_seconds: float = 30.0
    max_sample_gap_seconds: float = 15.0
    engine_temp_limit_c: float = 110.0
    coolant_temp_limit_c: float = 105.0
    temp_baseline_min_samples: int = 12
    temp_above_baseline_c: float = 18.0
    temp_baseline_min_c: float = 70.0
    health_sustain_seconds: float = 30.0
    tyre_pressure_min_psi: float = 25.0


@dataclass
class _TemperatureBaseline:
    sample_count: int = 0
    average: float = 0

    def add(self, reading, minimum_count):
        self.sample_count += 1
        sample_weight = 1 / min(self.sample_count, minimum_count * 5)
        self.average += sample_weight * (reading - self.average)


@dataclass
class _VehicleState:
    status: str = "unknown"
    last_seen: float | None = None
    last_speed: float | None = None
    offline_id: str | None = None
    stop_after_motion: bool = False
    rules: dict[str, Lifecycle] = field(default_factory=dict)
    last_instant: dict[str, float] = field(default_factory=dict)
    temperatures: dict[str, _TemperatureBaseline] = field(default_factory=dict)


class StateEngine:
    def __init__(self, config=None):
        self.config = config or StateConfig()
        if self.config.temp_baseline_min_samples < 1:
            raise ValueError("temp_baseline_min_samples must be positive")
        self._vehicles = {}

    def status(self, vehicle_id):
        vehicle = self._vehicles.get(vehicle_id)
        if vehicle is None:
            return "unknown"
        return "offline" if vehicle.offline_id else vehicle.status

    def observe(self, event, quality):
        """Return lifecycle changes caused by one accepted telemetry observation."""
        if not quality["accepted"]:
            return []
        vehicle_id = event["vehicleId"]
        when = parse_timestamp(event["timestamp"])
        vehicle = self._vehicles.setdefault(vehicle_id, _VehicleState())
        if vehicle.last_seen is not None and when <= vehicle.last_seen:
            return []

        events = []
        self._check_offline(vehicle_id, vehicle, when, events)
        elapsed = when - vehicle.last_seen if vehicle.last_seen is not None else None
        continuous = (
            vehicle.offline_id is None
            and elapsed is not None
            and elapsed <= self.config.max_sample_gap_seconds
        )
        if vehicle.offline_id is not None:
            events.append(domain_event(
                vehicle_id, "offline", when, "warning", "resolved",
                {"incidentId": vehicle.offline_id},
            ))
            vehicle.offline_id = None
        if not continuous:
            self._break_evidence(vehicle)

        # Position checks do not invalidate independently supplied sensor readings.
        speed = event.get("speedKmh")
        status = self._classify(event)
        if continuous:
            self._check_acceleration(vehicle_id, vehicle, when, elapsed, speed, events)

        self._check_operating_rules(vehicle_id, vehicle, event, when, status, continuous, events)
        self._check_health(vehicle_id, vehicle, event, when, events)
        vehicle.status = status
        vehicle.last_speed = speed
        vehicle.last_seen = when
        return events

    def tick(self, now_seconds):
        """Emit once when each vehicle reaches its configured reporting timeout."""
        events = []
        for vehicle_id, vehicle in sorted(self._vehicles.items()):
            self._check_offline(vehicle_id, vehicle, now_seconds, events)
        return events

    def _classify(self, event):
        speed = event.get("speedKmh")
        ignition = event.get("ignition")
        if speed is not None and speed >= self.config.moving_speed_kmh:
            return "moving"
        if ignition is False:
            return "parked"
        if ignition is True and speed is not None:
            return "idling"
        return "unknown"

    @staticmethod
    def _break_evidence(vehicle):
        for rule in vehicle.rules.values():
            rule.since = None
        vehicle.last_speed = None
        vehicle.stop_after_motion = False

    def _check_offline(self, vehicle_id, vehicle, when, events):
        if vehicle.last_seen is None or vehicle.offline_id is not None:
            return
        offline_at = vehicle.last_seen + self.config.offline_seconds
        if when < offline_at:
            return
        event = domain_event(
            vehicle_id, "offline", offline_at, "warning", "started",
            {"timeoutSeconds": self.config.offline_seconds},
        )
        vehicle.offline_id = event["id"]
        vehicle.status = "unknown"
        self._break_evidence(vehicle)
        events.append(event)

    def _check_acceleration(self, vehicle_id, vehicle, when, elapsed, speed, events):
        if speed is None or vehicle.last_speed is None:
            return
        acceleration = (speed - vehicle.last_speed) / 3.6 / elapsed
        if acceleration >= self.config.harsh_acceleration_mps2:
            kind = "harsh_acceleration"
        elif acceleration <= -self.config.harsh_braking_mps2:
            kind = "harsh_braking"
        else:
            return
        last_issued = vehicle.last_instant.get(kind)
        if last_issued is not None and when - last_issued < self.config.harsh_cooldown_seconds:
            return
        vehicle.last_instant[kind] = when
        events.append(domain_event(
            vehicle_id, kind, when, "warning", "occurred",
            {"accelerationMps2": round(acceleration, 3), "speedKmh": speed},
        ))

    @staticmethod
    def _rule(vehicle_id, vehicle, kind, when, severity, condition, duration, details, events):
        tracker = vehicle.rules.setdefault(kind, Lifecycle())
        result = tracker.check(vehicle_id, kind, when, severity, condition, duration, details)
        if result is not None:
            events.append(result)

    def _check_operating_rules(self, vehicle_id, vehicle, event, when, status, continuous, events):
        speed = event.get("speedKmh")
        self._rule(
            vehicle_id, vehicle, "overspeed", when, "warning",
            speed > self.config.overspeed_kmh if speed is not None else None,
            self.config.overspeed_seconds, {"speedKmh": speed, "limitKmh": self.config.overspeed_kmh}, events,
        )
        ignition = event.get("ignition")
        idle = None
        if ignition is False or (speed is not None and speed > self.config.idle_speed_kmh):
            idle = False
        elif ignition is True and speed is not None:
            idle = True
        self._rule(
            vehicle_id, vehicle, "prolonged_idle", when, "warning", idle,
            self.config.prolonged_idle_seconds, {"ignition": ignition, "speedKmh": speed}, events,
        )

        stopped = speed is not None and speed <= self.config.idle_speed_kmh
        parked = None
        if ignition is True or (speed is not None and not stopped):
            parked = False
        elif ignition is False and stopped:
            parked = True
        self._rule(
            vehicle_id, vehicle, "prolonged_parking", when, "warning", parked,
            self.config.prolonged_parking_seconds, {"ignition": ignition, "speedKmh": speed}, events,
        )

        if stopped and continuous and vehicle.status == "moving":
            vehicle.stop_after_motion = True
        if status == "moving" or event.get("plannedStop") is True:
            vehicle.stop_after_motion = False
        stop_rule = vehicle.rules.get("unexpected_stop")
        if status == "moving" or event.get("plannedStop") is True:
            stop_condition = False
        elif not stopped:
            stop_condition = None
        else:
            stop_condition = vehicle.stop_after_motion or bool(stop_rule and stop_rule.incident_id)
        self._rule(
            vehicle_id, vehicle, "unexpected_stop", when, "warning", stop_condition,
            self.config.unexpected_stop_seconds, {"ignition": event.get("ignition")}, events,
        )

    def _check_health(self, vehicle_id, vehicle, event, when, events):
        for sensor, kind, limit in (
            ("engineTempC", "engine_overtemperature", self.config.engine_temp_limit_c),
            ("coolantTempC", "coolant_overtemperature", self.config.coolant_temp_limit_c),
        ):
            reading = event.get(sensor)
            baseline = vehicle.temperatures.setdefault(sensor, _TemperatureBaseline())
            relative_limit = None
            if baseline.sample_count >= self.config.temp_baseline_min_samples:
                relative_limit = baseline.average + self.config.temp_above_baseline_c
            active_limit = min(limit, relative_limit) if relative_limit is not None else limit
            high = reading > active_limit if reading is not None else None
            if high is False and event.get("ignition") is True and reading >= self.config.temp_baseline_min_c:
                baseline.add(reading, self.config.temp_baseline_min_samples)
            self._rule(
                vehicle_id, vehicle, kind, when, "critical", high, self.config.health_sustain_seconds,
                {"sensor": sensor, "temperatureC": reading, "limitC": round(active_limit, 2)}, events,
            )

        for sensor, kind in (
            ("tyrePressureFrontPsi", "front_tyre_low_pressure"),
            ("tyrePressureRearPsi", "rear_tyre_low_pressure"),
        ):
            pressure = event.get(sensor)
            limit = self.config.tyre_pressure_min_psi
            self._rule(
                vehicle_id, vehicle, kind, when, "warning",
                pressure < limit if pressure is not None else None, self.config.health_sustain_seconds,
                {"sensor": sensor, "pressurePsi": pressure, "minimumPsi": limit}, events,
            )
