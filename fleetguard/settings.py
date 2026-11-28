"""Load shared P0 rules and geography from one versionable JSON configuration."""

from dataclasses import fields
from json import loads

from .quality import QualityConfig
from .state_engine import StateConfig


_SECTIONS = {"quality", "state", "geofence", "trip", "risk", "zones", "routes"}


def _numbers(config, allowed):
    if not isinstance(config, dict) or config.keys() - allowed:
        raise ValueError("Invalid intelligence rule names or section.")
    for key, value in config.items():
        if type(value) not in (int, float) or not 0 < value < float("inf"):
            raise ValueError(f"Intelligence rule {key} must be a positive number.")
        if key.startswith("max_trips_") or key.startswith("max_points_") or key.startswith("max_stops_") or key in {
            "duplicate_window", "temp_baseline_min_samples", "daily_retention_days",
        }:
            if type(value) is not int:
                raise ValueError(f"Intelligence rule {key} must be an integer.")
    return config


def intelligence_options(raw=None, *, offline_seconds=None):
    try:
        config = loads(raw) if raw else {}
    except (ValueError, RecursionError):
        raise ValueError("FLEET_INTELLIGENCE_CONFIG_JSON must be valid JSON.") from None
    if not isinstance(config, dict) or config.keys() - _SECTIONS:
        raise ValueError("Invalid FLEET_INTELLIGENCE_CONFIG_JSON sections.")

    quality = _numbers(config.get("quality", {}), {item.name for item in fields(QualityConfig)})
    state = _numbers(config.get("state", {}), {item.name for item in fields(StateConfig)})
    if offline_seconds is not None:
        state = {"offline_seconds": offline_seconds, **state}

    zones, routes = config.get("zones", []), config.get("routes", [])
    if not isinstance(zones, list) or not isinstance(routes, list):
        raise ValueError("Intelligence zones and routes must be arrays.")
    return {
        "quality_config": QualityConfig(**quality),
        "state_config": StateConfig(**state),
        "zones": zones,
        "routes": routes,
        "geofence_options": _numbers(config.get("geofence", {}), {"max_gap_seconds"}),
        "trip_options": _numbers(config.get("trip", {}), {
            "max_gap_seconds", "stopped_end_seconds", "minimum_stop_seconds",
            "max_trips_per_vehicle", "max_points_per_trip", "max_stops_per_trip", "daily_retention_days",
        }),
        "risk_options": _numbers(config.get("risk", {}), {"window_seconds"}),
    }
