"""Produce destination records without depending on a running Kafka broker."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Destinations:
    telemetry: str
    events: str | None = None
    quality: str | None = None
    rejected: str | None = None


def telemetry_routes(telemetry, destinations, intelligence=None, *, observe=None):
    key = telemetry["vehicleId"].encode("utf-8")
    if intelligence is None:
        yield destinations.telemetry, key, telemetry
        return

    quality, events = intelligence.observe(telemetry)
    yield destinations.telemetry, key, {
        **telemetry,
        "intelligence": {"quality": quality, "events": events},
    }
    if destinations.quality is not None:
        yield destinations.quality, key, {
            "type": "telemetry_quality",
            "vehicleId": telemetry["vehicleId"],
            "timestamp": telemetry["timestamp"],
            **quality,
        }
    for event in events:
        yield from timer_route(event, destinations)
    if observe is not None and (optimization := observe(telemetry, quality)) is not None:
        yield optimization


def invalid_route(destinations, source, partition, offset):
    if destinations.rejected is not None:
        key = f"{partition}:{offset}".encode("ascii")
        yield destinations.rejected, key, {
            "type": "rejected_telemetry",
            "reason": "invalid_telemetry",
            "source": {"topic": source, "partition": partition, "offset": offset},
        }


def timer_route(event, destinations):
    if destinations.events is not None:
        yield destinations.events, event["vehicleId"].encode("utf-8"), event
