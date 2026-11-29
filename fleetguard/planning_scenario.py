"""Load a planning scenario and its deterministic competition demonstration."""

from copy import deepcopy
from json import load, loads
from pathlib import Path

from .telemetry import parse_timestamp


DEMO_START = parse_timestamp("2026-11-29T02:00:00Z")
DEMO_PATH = Path(__file__).with_name("planning_demo.json")
_TIME_FIELDS = {
    "now", "releaseAt", "deadlineAt", "availableAt", "loadAvailableAt", "unloadAvailableAt",
    "inboundStartedAt", "cargoReadyAt", "fixedDispatchAt", "inboundEtaAt",
}
_TIME_ARRAYS = {"shipments", "vehicles", "hubs", "docks"}


def _read_times(item, *, zero=None):
    for name, value in item.items():
        if name in _TIME_FIELDS and value is not None:
            item[name] = parse_timestamp(value) if isinstance(value, str) else zero + value * 60 if zero is not None else value
        elif name in _TIME_ARRAYS:
            for row in value:
                _read_times(row, zero=zero)
    return item


def demo_scenario(start=DEMO_START):
    with DEMO_PATH.open(encoding="utf-8") as file:
        return _read_times(load(file), zero=start)


def load_scenario(path):
    with Path(path).open(encoding="utf-8-sig") as file:
        return _read_times(load(file))


def scenario_from_json(value):
    return _read_times(loads(value))


def public_scenario(scenario):
    """Expose the configured planning inputs without deployment credentials."""
    output = deepcopy(scenario)
    output.pop("vehicleProfile", None)
    return output
