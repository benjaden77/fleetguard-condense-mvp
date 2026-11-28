"""Run a labeled telemetry scenario and benchmark the local FleetGuard engine."""

from argparse import ArgumentParser
from collections import Counter
from json import dumps
from math import ceil
from time import perf_counter_ns

from fleetguard.intelligence import FleetIntelligence
from fleetguard.state_engine import StateConfig
from fleetguard.telemetry import iso_timestamp, normalize_event


_START = 1_790_000_000
_METERS_PER_DEGREE = 111_195
_CHALLENGE = "P0-SCENARIO"
_CONTROL = "P0-CONTROL"

# second, east meters, north meters, speed km/h, ignition, engine temperature
_SCENARIO = (
    (0, -40, 0, 0, False, 82),
    (1, -25, 0, 30, True, 82),
    (2, -10, 0, 54, True, 82),
    (3, 7, 0, 100, True, 82),
    (4, 32, 0, 102, True, 82),
    (5, 15_000, 0, 100, True, 82),
    (6, 80, 37, 98, True, 82),
    (6, 80, 37, 98, True, 82),
    (6.5, 91, 35, 98, True, 82),
    (6.25, 87, 36, 98, True, 82),
    (7, 100, 15, 0, True, 82),
    (8, 100, 15, 0, True, 112),
    (9, 100, 15, 0, True, 112),
    (10, 100, 15, 0, True, 112),
    (11, 100, 15, 0, True, 85),
    (12, 100, 15, 0, False, 85),
    (13, 100, 15, 0, False, 85),
    (14, 100, 15, 0, False, 85),
    (15, 100, 15, 0, False, 85),
    (16, 100, 15, 0, False, 85),
    (23, 100, 15, 0, True, 85),
    (24, 104, 15, 10, True, 85),
)
_EXPECTED_EVENTS = Counter({
    "engine_overtemperature:started": 1,
    "engine_overtemperature:resolved": 1,
    "geofence_enter:occurred": 1,
    "geofence_exit:occurred": 1,
    "gps_quality:started": 1,
    "gps_quality:resolved": 1,
    "harsh_acceleration:occurred": 1,
    "harsh_braking:occurred": 1,
    "offline:started": 1,
    "offline:resolved": 1,
    "overspeed:started": 1,
    "overspeed:resolved": 1,
    "prolonged_idle:started": 1,
    "prolonged_idle:resolved": 1,
    "prolonged_parking:started": 1,
    "prolonged_parking:resolved": 1,
    "route_deviation:started": 1,
    "route_deviation:resolved": 1,
    "trip_started:occurred": 2,
    "trip_ended:occurred": 1,
    "unexpected_stop:started": 1,
    "unexpected_stop:resolved": 1,
})


def _raw_event(vehicle_id, timestamp, east, north, speed, ignition, temperature=None):
    return {
        "event_type": "fleet_telemetry",
        "schema_version": "1.0",
        "asset_id": vehicle_id,
        "timestamp": timestamp,
        "gps": {"latitude": north / _METERS_PER_DEGREE, "longitude": east / _METERS_PER_DEGREE, "accuracy_m": 2},
        "speed_kmh": speed,
        "ignition_on": ignition,
        "engine_temp_c": temperature,
        "fuel_consumption_lph": (12 if speed else 3) if ignition else 0,
    }


def _scenario_engine():
    return FleetIntelligence(
        state_config=StateConfig(
            overspeed_seconds=3, prolonged_idle_seconds=3, prolonged_parking_seconds=4,
            unexpected_stop_seconds=4, offline_seconds=5, health_sustain_seconds=2,
            temp_baseline_min_samples=3,
        ),
        zones=({
            "id": "p0-yard", "latitude": 0, "longitude": 0, "radiusM": 20,
        },),
        routes=({
            "id": "p0-corridor", "points": [(0, -50 / _METERS_PER_DEGREE), (0, 110 / _METERS_PER_DEGREE)],
            "corridorM": 24, "vehicleIds": [_CHALLENGE],
        },),
        trip_options={"minimum_stop_seconds": 2},
    )


def run_scenario():
    """Compare the actual event transitions against a fixed set of labeled injections."""
    engine = _scenario_engine()
    control = [
        (second, "sample", _raw_event(
            _CONTROL, iso_timestamp(_START + second), second * 8.3, 1000, 30, True,
        ))
        for second in range(25)
    ]
    challenge = []
    for second, east, north, speed, ignition, temperature in _SCENARIO:
        # The second fractional sample arrives after 6.5 even though its payload says 6.25.
        arrival = 6.75 if second == 6.25 else second
        challenge.append((arrival, "sample", _raw_event(
            _CHALLENGE, iso_timestamp(_START + second), east, north, speed, ignition, temperature,
        )))
    steps = [*control, *challenge, (21, "tick", None), (22, "tick", None)]

    events = []
    jump_quality = None
    for instant, operation, payload in sorted(steps, key=lambda step: (step[0], step[1])):
        if operation == "tick":
            events.extend(engine.tick(_START + instant))
            continue
        event = normalize_event(payload)
        if event is None:
            raise RuntimeError("Labeled scenario telemetry did not normalize.")
        quality, observed = engine.observe(event)
        events.extend(observed)
        if event["vehicleId"] == _CHALLENGE and instant == 5:
            jump_quality = quality

    snapshot = engine.snapshot(_START + 24)
    actual = Counter(
        f"{event['type']}:{event['phase']}" for event in events if event["vehicleId"] == _CHALLENGE
    )
    false_alerts = [
        event["type"] for event in events
        if event["vehicleId"] == _CONTROL and event["severity"] in {"warning", "high", "critical"}
    ]
    event_ids = {event["id"] for event in events}
    starts = {event["id"]: event for event in events if event["phase"] == "started"}
    broken_links = []
    for event in events:
        if event["phase"] == "resolved":
            started = starts.get(event["details"].get("incidentId"))
            if not started or any(event[key] != started[key] for key in ("vehicleId", "type")):
                broken_links.append(event["id"])

    quality = snapshot["quality"]
    operations = snapshot["operations"]
    challenge_trips = [trip for trip in snapshot["trips"]["completed"] if trip["vehicleId"] == _CHALLENGE]
    challenge_totals = next(row for row in operations["vehicles"] if row["vehicleId"] == _CHALLENGE)
    risk = {row["vehicleId"]: row for row in snapshot["risk"]}
    matched = sum((actual & _EXPECTED_EVENTS).values())
    checks = {
        "expectedEventCounts": actual == _EXPECTED_EVENTS,
        "qualityCounters": quality["total"] == len(control) + len(challenge) and (
            quality["duplicate"], quality["outOfOrder"], quality["byReason"].get("impossible_gps_jump")
        ) == (1, 1, 1),
        "jumpPreservesPosition": jump_quality is not None and not jump_quality["trusted"] and (
            jump_quality["lastTrusted"]["timestamp"] == iso_timestamp(_START + 4)
        ),
        "noControlAlerts": not false_alerts,
        "uniqueEventIds": len(event_ids) == len(events),
        "recoveryLinks": not broken_links,
        "completedTripWithStop": len(challenge_trips) == 1 and challenge_trips[0]["stopCount"] == 1,
        "observedIdleFuel": (challenge_totals["idleFuelLiters"] or 0) > 0,
        "riskRanksChallengeAboveControl": risk[_CHALLENGE]["score"] > risk[_CONTROL]["score"],
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "eventCounts": dict(sorted(actual.items())),
        "expectedTransitions": _EXPECTED_EVENTS.total(),
        "matchedTransitions": matched,
        "missingTransitions": dict(_EXPECTED_EVENTS - actual),
        "unlabeledTransitions": dict(actual - _EXPECTED_EVENTS),
        "controlAlertCount": len(false_alerts),
        "duplicateEventIds": len(events) - len(event_ids),
        "inputTelemetry": quality,
        "completedChallengeTripCount": len(challenge_trips),
        "observedChallengeIdleFuelLiters": challenge_totals["idleFuelLiters"],
    }


def run_load(vehicles, samples):
    """Measure a batch of normalized observations in one local Python process."""
    engine = FleetIntelligence()
    latencies_ns = []
    emitted = 0
    last_sent = 0
    vehicle_ids = [f"P0-LOAD-{index:06d}" for index in range(vehicles)]
    started = perf_counter_ns()
    for second in range(samples):
        timestamp = iso_timestamp(_START + second)
        for index, vehicle_id in enumerate(vehicle_ids):
            raw = _raw_event(vehicle_id, timestamp, second * 8.3, index * 2, 30, True)
            sent = perf_counter_ns()
            _, events = engine.observe(normalize_event(raw))
            last_sent = perf_counter_ns()
            latencies_ns.append(last_sent - sent)
            emitted += len(events)
    elapsed = (last_sent - started) / 1_000_000_000
    ordered = sorted(latencies_ns)
    count = vehicles * samples
    quality = engine.snapshot(_START + samples - 1)["quality"]
    return {
        "measurementScope": "single process, synthetic local inputs; no network, broker or web serving",
        "vehicles": vehicles,
        "samplesPerVehicle": samples,
        "inputEvents": count,
        "acceptedEvents": quality["accepted"],
        "trustedEvents": quality["trusted"],
        "emittedDomainEvents": emitted,
        "elapsedSeconds": round(elapsed, 6),
        "eventsPerSecond": round(count / elapsed, 2),
        "p95NormalizeAndObserveMs": round(ordered[ceil(count * 0.95) - 1] / 1_000_000, 3),
    }


def _positive_int(value):
    number = int(value)
    if number <= 0:
        raise ValueError("must be greater than zero")
    return number


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--vehicles", type=_positive_int, default=1000)
    parser.add_argument("--samples", type=_positive_int, default=20)
    options = parser.parse_args()
    scenario = run_scenario()
    load = run_load(options.vehicles, options.samples)
    print(dumps({"scenario": scenario, "localLoad": load}, indent=2, allow_nan=False))
    return 0 if scenario["passed"] and load["trustedEvents"] == load["inputEvents"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
