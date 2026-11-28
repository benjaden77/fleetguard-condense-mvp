"""Summarize observed fleet mileage, time and fuel coverage."""

from collections import defaultdict
from time import time

from .telemetry import iso_timestamp

_TIME_FIELDS = ("movingSeconds", "idleSeconds", "stoppedSeconds", "unknownSeconds", "gapSeconds")
_COUNT_FIELDS = ("completedTrips", "activeTrips")
_FUEL_FIELDS = ("fuelCoverageSeconds", "idleFuelCoverageSeconds", "idleFuelEligibleSeconds")


def _rate(numerator, denominator):
    return round(100 * numerator / denominator, 2) if denominator else None


def _summary(metrics):
    moving = metrics["movingSeconds"]
    classified = moving + metrics["idleSeconds"] + metrics["stoppedSeconds"]
    observed = classified + metrics["unknownSeconds"]
    return {
        **metrics,
        "observedSeconds": round(observed, 3),
        "classifiedSeconds": round(classified, 3),
        "utilizationPct": _rate(moving, classified),
        "idlePct": _rate(metrics["idleSeconds"], classified),
        "averageSpeedKmh": round(3600 * metrics["distanceKm"] / moving, 2) if moving else None,
        "fuelCoveragePct": _rate(metrics["fuelCoverageSeconds"], observed),
        "idleFuelCoveragePct": _rate(metrics["idleFuelCoverageSeconds"], metrics["idleFuelEligibleSeconds"]),
    }


def _rollup(source):
    vehicles = [_summary(metrics) for metrics in source]
    fleet = {
        field: round(sum(metrics[field] for metrics in vehicles), 3)
        for field in (*_TIME_FIELDS, *_FUEL_FIELDS)
    }
    for field in _COUNT_FIELDS:
        fleet[field] = sum(metrics[field] for metrics in vehicles)
    for field in ("distanceKm", "fuelLiters", "idleFuelLiters"):
        values = [metrics[field] for metrics in vehicles if metrics[field] is not None]
        fleet[field] = round(sum(values), 4) if values else (0 if field == "distanceKm" else None)
    return {"fleet": _summary({"vehicleCount": len(vehicles), **fleet}), "vehicles": vehicles}


def operational_summary(trips_snapshot, now_seconds=None):
    """Report cumulative and UTC daily metrics over the trusted observation intervals."""
    by_day = defaultdict(list)
    for metrics in trips_snapshot.get("daily", ()):
        by_day[metrics["date"]].append(metrics)
    daily = [
        {"date": day, **_rollup(by_day[day])}
        for day in sorted(by_day, reverse=True)
    ]
    today = iso_timestamp(time() if now_seconds is None else now_seconds)[:10]
    return {
        **_rollup(trips_snapshot["totals"]),
        "daily": daily,
        "today": {"date": today, **_rollup(by_day.get(today, ()))},
        "timeZone": "UTC",
    }
