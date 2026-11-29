"""Emit deterministic synthetic optimization events or raw telemetry as NDJSON."""

import argparse
import json
from bisect import bisect_right
from math import atan2, cos, degrees, radians, sin
from random import Random

from fleetguard.planning_scenario import DEMO_START, demo_scenario
from fleetguard.quality import distance_m
from fleetguard.telemetry import iso_timestamp, parse_timestamp


SCENARIO_NAMES = (
    "normal", "inbound_delay", "low_fuel", "vehicle_unavailable", "occupied_docks",
    "simultaneous_orders", "eco_slack", "uncertain_eta",
)
DEFAULT_SEED = 7


def build_fixture(name, seed=DEFAULT_SEED, start=DEMO_START):
    """Return one independent static solver input and its replayable business updates."""
    scenario = demo_scenario(start)
    rng = Random(f"{name}.{seed}")
    events = []

    def add(kind, at=0, **details):
        events.append({
            "type": kind, "eventId": f"v3.{name}.{seed}.{len(events) + 1:02d}",
            "at": iso_timestamp(start + at * 60), **details,
        })

    shipments = scenario["shipments"]
    vehicles = {vehicle["id"]: vehicle for vehicle in scenario["vehicles"]}
    hub = scenario["hubs"][0]
    if name == "normal":
        add("inbound_started", shipmentId=shipments[0]["id"], routeId="A-B-FAST")
    elif name == "inbound_delay":
        delay = rng.randint(15, 22)
        shipments[0]["inboundDelayMinutes"] = delay
        add("inbound_eta_updated", shipmentId=shipments[0]["id"], delayMinutes=delay)
    elif name == "low_fuel":
        vehicle = vehicles["TRUCK_005"]
        vehicle["fuelPercent"] = rng.randint(2, 3)
        add("vehicle_updated", vehicleId=vehicle["id"], fuelPercent=vehicle["fuelPercent"])
    elif name == "vehicle_unavailable":
        vehicle = vehicles["TRUCK_004"]
        vehicle["available"] = False
        add("vehicle_updated", vehicleId=vehicle["id"], available=False)
    elif name in {"occupied_docks", "eco_slack"}:
        occupied_until = rng.randint(107, 115) if name == "occupied_docks" else rng.randint(69, 73)
        if name == "eco_slack":
            # This modeled workload has a booked pickup and wider contractual
            # delivery windows. The event stream only replays the dock changes.
            for shipment in shipments:
                shipment["deadlineAt"] += 30 * 60
        for offset, dock in enumerate(hub["docks"]):
            dock["availableAt"] = start + (occupied_until + offset * 3) * 60
            add("dock_updated", hubId=hub["id"], dockId=dock["id"], availableAt=iso_timestamp(dock["availableAt"]))
    elif name == "simultaneous_orders":
        extra = {
            "id": f"SIM_ORDER_{seed}", "originId": "E", "hubId": "B", "destinationId": "C",
            "inboundVehicleId": "TRUCK_003", "releaseAt": start, "deadlineAt": start + 178 * 60,
            "cargoKg": rng.randint(4500, 7500), "priority": 2,
        }
        shipments.append(extra)
        add("shipment_created", shipment={
            **extra, "releaseAt": iso_timestamp(extra["releaseAt"]), "deadlineAt": iso_timestamp(extra["deadlineAt"]),
        })
    elif name == "uncertain_eta":
        additional = rng.randint(10, 15)
        for route in scenario["routes"]:
            if route["fromId"] == shipments[0]["originId"] and route["toId"] == shipments[0]["hubId"]:
                route["uncertaintyMinutes"] = route.get("uncertaintyMinutes", 0) + additional
        # The online event carries a conservative ETA revision. The static benchmark
        # separately exercises the solver's route uncertainty buffer.
        add("inbound_eta_updated", shipmentId=shipments[0]["id"], delayMinutes=additional)
    else:
        raise ValueError(f"Unknown scenario: {name}")
    return scenario, events


def _coordinate(pair):
    return {"latitude": pair[0], "longitude": pair[1]}


def _bearing(start, end):
    latitude = radians(start[0])
    final_latitude = radians(end[0])
    longitude_delta = radians(end[1] - start[1])
    return round(degrees(atan2(
        sin(longitude_delta) * cos(final_latitude),
        cos(latitude) * sin(final_latitude) - sin(latitude) * cos(final_latitude) * cos(longitude_delta),
    )) % 360, 1)


def _raw_samples(name, seed, scenario, samples, step_seconds):
    rng = Random(f"telemetry.{name}.{seed}")
    vehicles = {vehicle["id"]: vehicle for vehicle in scenario["vehicles"]}
    for shipment in scenario["shipments"]:
        vehicle = vehicles[shipment["inboundVehicleId"]]
        candidates = [
            route for route in scenario["routes"]
            if route["fromId"] == shipment["originId"] and route["toId"] == shipment["hubId"]
        ]
        route = min(candidates, key=lambda item: (item["durationMinutes"], item["id"]))
        coordinates = route["coordinates"]
        cumulative = [0.0]
        for a, b in zip(coordinates, coordinates[1:]):
            cumulative.append(cumulative[-1] + distance_m(_coordinate(a), _coordinate(b)))
        duration_seconds = (route["durationMinutes"] + shipment.get("inboundDelayMinutes", 0)) * 60
        speed_kmh = cumulative[-1] / duration_seconds * 3.6
        fuel_per_hour = route["fuelLiters"] / (duration_seconds / 3600)
        for index in range(samples):
            elapsed = index * step_seconds
            if elapsed > duration_seconds:
                break
            progress = elapsed / duration_seconds * cumulative[-1]
            segment = min(bisect_right(cumulative, progress) - 1, len(coordinates) - 2)
            fraction = (progress - cumulative[segment]) / (cumulative[segment + 1] - cumulative[segment])
            a, b = coordinates[segment:segment + 2]
            latitude = a[0] + (b[0] - a[0]) * fraction
            longitude = a[1] + (b[1] - a[1]) * fraction
            burned = route["fuelLiters"] * elapsed / duration_seconds
            remaining_pct = max(0, vehicle["fuelPercent"] - 100 * burned / vehicle["tankLiters"])
            yield {
                "event_type": "fleet_telemetry", "schema_version": "1.0", "asset_id": vehicle["id"],
                "timestamp": iso_timestamp(shipment["releaseAt"] + elapsed),
                "gps": {"latitude": round(latitude, 7), "longitude": round(longitude, 7), "accuracy_m": 3.0},
                "speed_kmh": round(speed_kmh, 2), "heading_deg": _bearing(a, b), "ignition_on": True,
                "vehicle_type": vehicle["vehicleType"],
                "fuel_level_pct": round(remaining_pct, 4),
                "fuel_consumption_lph": round(fuel_per_hour * rng.uniform(0.97, 1.03), 4),
                "odometer_km": round(130000 + progress / 1000, 5),
            }


def iter_events(name, *, seed=DEFAULT_SEED, start=DEMO_START, stream="all", samples=12, step_seconds=5):
    """Yield the requested stream in event-time order for one independent fixture."""
    if stream not in {"all", "business", "telemetry"}:
        raise ValueError("Unknown simulator stream.")
    if not 1 <= samples <= 5000 or not 1 <= step_seconds <= 15:
        raise ValueError("Samples must be 1–5000 and step seconds 1–15.")
    scenario, business = build_fixture(name, seed, start)
    events = list(business) if stream != "telemetry" else []
    if stream != "business":
        events.extend(_raw_samples(name, seed, scenario, samples, step_seconds))
    return iter(sorted(events, key=lambda event: (
        event.get("at") or event["timestamp"], "event_type" in event,
        event.get("eventId") or event["asset_id"],
    )))


def _timestamp_argument(value):
    try:
        return parse_timestamp(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _seed_argument(value):
    try:
        seed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("seed must be an integer") from None
    if not -2_147_483_648 <= seed <= 2_147_483_647:
        raise argparse.ArgumentTypeError("seed must fit in a signed 32-bit integer")
    return seed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=SCENARIO_NAMES, default="inbound_delay")
    parser.add_argument("--seed", type=_seed_argument, default=DEFAULT_SEED)
    parser.add_argument("--start", type=_timestamp_argument, default=DEMO_START, help="ISO 8601 fixture clock start")
    parser.add_argument("--stream", choices=("all", "business", "telemetry"), default="all")
    parser.add_argument("--samples", type=int, default=12, help="Maximum telemetry samples per inbound truck")
    parser.add_argument("--step-seconds", type=int, default=5, help="Seconds between each truck's telemetry samples")
    args = parser.parse_args()
    if not 1 <= args.samples <= 5000 or not 1 <= args.step_seconds <= 15:
        parser.error("samples must be 1–5000 and step seconds 1–15")
    for event in iter_events(
        args.scenario, seed=args.seed, start=args.start, stream=args.stream,
        samples=args.samples, step_seconds=args.step_seconds,
    ):
        print(json.dumps(event, ensure_ascii=True, allow_nan=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
