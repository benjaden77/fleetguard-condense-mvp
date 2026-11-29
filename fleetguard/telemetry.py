"""Validate and index the FleetGuard and Condense telemetry formats."""

import math
import re
from datetime import UTC, datetime, timedelta


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,3})?(?:Z|[+-][0-9]{2}:[0-5][0-9])"
)
_INVALID_ID = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")
_INVALID_UNICODE = re.compile(r"[\ud800-\udfff]")
_SIM_ID = re.compile(r"[A-Za-z0-9_.:-]{1,160}")


# Source names describe the units used by the simulator and the canonical event.
SENSOR_FIELDS = {
    "altitude_m": ("altitudeM", -12000, 100000),
    "odometer_km": ("odometerKm", 0, None),
    "trip_distance_km": ("tripDistanceKm", 0, None),
    "engine_rpm": ("engineRpm", 0, None),
    "engine_temp_c": ("engineTempC", -100, 300),
    "coolant_temp_c": ("coolantTempC", -100, 300),
    "throttle_position_pct": ("throttlePositionPct", 0, 100),
    "fuel_level_pct": ("fuelLevelPct", 0, 100),
    "fuel_consumption_lph": ("fuelConsumptionLph", 0, None),
    "battery_voltage": ("batteryVoltage", 0, None),
    "tyre_pressure_front_psi": ("tyrePressureFrontPsi", 0, None),
    "tyre_pressure_rear_psi": ("tyrePressureRearPsi", 0, None),
    "ambient_temp_c": ("ambientTempC", -100, 100),
}


def parse_timestamp(value):
    """Return seconds since the Unix epoch for a timestamp with an explicit offset."""
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError("expected an ISO 8601 timestamp with a timezone")
    try:
        instant = datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise ValueError("invalid ISO 8601 timestamp") from error
    return (instant - _EPOCH).total_seconds()


def iso_timestamp(epoch_seconds):
    return (_EPOCH + timedelta(seconds=epoch_seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _coalesce(value, fallback):
    return fallback if value is None else value


def _finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _simulation_fields(record):
    result = {}
    for canonical, raw in (
        ("runId", "run_id"), ("eventId", "event_id"), ("currentOrder", "current_order"),
        ("executionStage", "execution_stage"), ("routeId", "route_id"),
        ("currentSiteId", "current_site_id"), ("dataSource", "data_source"),
    ):
        alternate = {"currentOrder": "shipment_id", "executionStage": "sim_state"}.get(canonical)
        value = _coalesce(_coalesce(record.get(canonical), record.get(raw)), record.get(alternate))
        if isinstance(value, str) and _SIM_ID.fullmatch(value):
            result[canonical] = value
    for canonical, raw in (("sequence", "sequence"), ("acceptedPlanRevision", "accepted_plan_revision")):
        value = _coalesce(record.get(canonical), record.get(raw))
        if canonical == "acceptedPlanRevision":
            value = _coalesce(value, record.get("plan_revision"))
        if type(value) is int and 0 <= value <= 2**53 - 1:
            result[canonical] = value
    for canonical, raw in (("simulationTime", "simulation_time"), ("emittedAt", "emitted_at"), ("receivedAt", "received_at")):
        value = _coalesce(record.get(canonical), record.get(raw))
        if value is not None:
            try:
                result[canonical] = iso_timestamp(parse_timestamp(value))
            except ValueError:
                pass
    for canonical, raw, maximum in (("routeProgressPct", "route_progress_pct", 100), ("cargoKg", "cargo_kg", 100000)):
        value = _coalesce(record.get(canonical), record.get(raw))
        if canonical == "cargoKg":
            value = _coalesce(value, record.get("load_kg"))
        if _finite_number(value) and 0 <= value <= maximum:
            result[canonical] = value
    return result


def normalize_event(record):
    if not isinstance(record, dict):
        return None
    if record.get("event_type", "fleet_telemetry") != "fleet_telemetry":
        return None
    schema = record.get("schema_version", "1.0")
    if schema not in ("1.0", "3.2"):
        return None

    gps = record.get("gps")
    if not isinstance(gps, dict):
        gps = {}
    vehicle_id = _coalesce(record.get("vehicleId"), record.get("asset_id"))
    if not isinstance(vehicle_id, str) or len(vehicle_id) > 128 or _INVALID_ID.search(vehicle_id):
        return None
    vehicle_id = vehicle_id.strip()
    if vehicle_id in ("", ".", ".."):
        return None

    vehicle_name = _coalesce(record.get("vehicleName"), record.get("make_model"))
    if isinstance(vehicle_name, str):
        vehicle_name = _INVALID_UNICODE.sub("\ufffd", vehicle_name.strip()[:120]) or None
    else:
        vehicle_name = None
    latitude = _coalesce(record.get("latitude"), gps.get("latitude"))
    longitude = _coalesce(record.get("longitude"), gps.get("longitude"))
    speed = _coalesce(record.get("speedKmh"), record.get("speed_kmh"))
    ignition = _coalesce(record.get("ignition"), record.get("ignition_on"))
    accuracy = _coalesce(record.get("accuracyM"), gps.get("accuracy_m"))
    heading = _coalesce(record.get("headingDeg"), record.get("heading_deg"))

    if not _finite_number(latitude) or abs(latitude) > 90:
        return None
    if not _finite_number(longitude) or abs(longitude) > 180:
        return None
    if speed is not None and (not _finite_number(speed) or speed < 0):
        return None
    if ignition is not None and type(ignition) is not bool:
        return None
    try:
        timestamp = iso_timestamp(parse_timestamp(record.get("timestamp")))
    except ValueError:
        return None

    event = {
        "vehicleId": vehicle_id,
        "vehicleName": vehicle_name,
        "timestamp": timestamp,
        "latitude": latitude,
        "longitude": longitude,
        "speedKmh": speed,
        "ignition": ignition,
        "accuracyM": accuracy if _finite_number(accuracy) and accuracy >= 0 else None,
        "headingDeg": heading % 360 if _finite_number(heading) and 0 <= heading <= 360 else None,
    }
    asset_type = _coalesce(record.get("assetType"), record.get("asset_type"))
    if isinstance(asset_type, str) and len(asset_type) <= 80 and not _INVALID_ID.search(asset_type):
        if asset_type := asset_type.strip():
            event["assetType"] = asset_type

    device_id = _coalesce(record.get("deviceId"), record.get("device_id"))
    if isinstance(device_id, str) and len(device_id) <= 128 and not _INVALID_ID.search(device_id):
        if device_id := device_id.strip():
            event["deviceId"] = device_id

    for source, (target, minimum, maximum) in SENSOR_FIELDS.items():
        reading = _coalesce(record.get(target), record.get(source))
        if source == "altitude_m":
            reading = _coalesce(reading, gps.get(source))
        if _finite_number(reading) and minimum <= reading and (maximum is None or reading <= maximum):
            event[target] = reading
    if schema == "3.2" or "runId" in record or "run_id" in record:
        simulation = _simulation_fields(record)
        if not {"runId", "eventId", "sequence", "simulationTime"} <= simulation.keys():
            return None
        if simulation["simulationTime"] != timestamp:
            return None
        event.update(simulation)
    return event



def _vehicle_status(event):
    speed = event["speedKmh"]
    ignition = event["ignition"]
    if speed is not None and speed >= 2:
        return "moving"
    if ignition is False:
        return "parked"
    if ignition is True and speed is not None:
        return "idling"
    return "unknown"


def index_events(events):
    """Keep the last occurrence at each vehicle's event timestamp."""
    by_vehicle = {}
    total = duplicates = conflicts = 0
    for event in events:
        track = by_vehicle.setdefault(event["vehicleId"], {})
        timestamp = event["timestamp"]
        earlier = track.get(timestamp)
        if earlier is None:
            total += 1
        else:
            duplicates += 1
            conflicts += event != earlier
        track[timestamp] = event

    tracks = {
        vehicle_id: [
            {**track[timestamp], "status": _vehicle_status(track[timestamp])}
            for timestamp in sorted(track)
        ]
        for vehicle_id, track in by_vehicle.items()
    }
    return {
        "tracks": tracks,
        "totalRecords": total,
        "duplicateRecords": duplicates,
        "conflictingRecords": conflicts,
    }


def _vehicle_sort_key(vehicle_id):
    return tuple(
        int(part) if index % 2 else part.casefold()
        for index, part in enumerate(re.split(r"([0-9]+)", vehicle_id))
    )


def latest_vehicles(tracks, now_seconds, stale_ms):
    vehicles = []
    for vehicle_id in sorted(tracks, key=_vehicle_sort_key):
        event = tracks[vehicle_id][-1]
        age_seconds = now_seconds - parse_timestamp(event["timestamp"])
        vehicles.append({**event, "stale": age_seconds >= stale_ms / 1000})
    return vehicles
