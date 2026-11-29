"""Read local telemetry files and the text exported by the Condense Simulator."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import monotonic

from .telemetry import SENSOR_FIELDS, index_events, normalize_event


_MAX_FILE_BYTES = 8 * 1024 * 1024
_LOG_EXTENSIONS = {".json", ".jsonl", ".ndjson", ".log", ".txt"}
_SIM_HEADER = re.compile(r"^\[[^\]\r\n]+\][ \t]+Telemetry generated for (.+?):[ \t]*\{[ \t]*\r?$", re.M)
_SIM_END = re.compile(r"^}[ \t]*\r?$", re.M)
_SIM_GPS = re.compile(r"^\s*gps\s*:\s*\{([^{}]*)\}", re.M)
_SIM_IGNITION = re.compile(r"^\s*ignition_on\s*:\s*(true|false)[ \t]*,?[ \t]*\r?$", re.M)
_NUMBER = r"(-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)"


def _string_field(text, key):
    match = re.search(rf"^\s*{key}\s*:\s*(['\"])([^\r\n]*?)\1\s*,?\s*$", text, re.M)
    return match[2] if match else None


def _number_field(text, key):
    match = re.search(rf"(?:^|[,\r\n])\s*{key}\s*:\s*{_NUMBER}(?=\s*(?:,|$|\r?\n))", text)
    return float(match[1]) if match else None


def _simulator_record(block, header_vehicle):
    close = _SIM_END.search(block)
    if not close:
        return None
    body = block[: close.start()]
    asset_id = _string_field(body, "asset_id")
    if asset_id != header_vehicle.strip():
        return None
    gps_match = _SIM_GPS.search(body)
    gps = gps_match[1] if gps_match else ""
    ignition = _SIM_IGNITION.search(body)
    record = {
        "asset_id": asset_id,
        "asset_type": _string_field(body, "asset_type"),
        "device_id": _string_field(body, "device_id"),
        "make_model": _string_field(body, "make_model"),
        "timestamp": _string_field(body, "timestamp"),
        "speed_kmh": _number_field(body, "speed_kmh"),
        "heading_deg": _number_field(body, "heading_deg"),
        "ignition_on": ignition[1] == "true" if ignition else None,
        "gps": {key: _number_field(gps, key) for key in ("latitude", "longitude", "accuracy_m", "altitude_m")},
    }
    for key in SENSOR_FIELDS:
        if (reading := _number_field(body, key)) is not None:
            record[key] = reading
    for key in ("event_type", "schema_version"):
        value = _string_field(body, key)
        if value is not None:
            record[key] = value
    return record


def _read_simulator_records(text, headers):
    for index, header in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        yield _simulator_record(text[header.end() : end], header[1])


def _invalid_json_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def _parse_json(text):
    try:
        return json.loads(text, parse_constant=_invalid_json_constant)
    except (ValueError, RecursionError):
        return None


def _read_records(text, extension):
    if extension == ".json":
        parsed = _parse_json(text)
        yield from parsed if isinstance(parsed, list) else (parsed,)
        return

    if extension in {".log", ".txt"}:
        headers = list(_SIM_HEADER.finditer(text))
        if headers:
            yield from _read_simulator_records(text, headers)
            return

    for line in text.split("\n"):
        if line.strip():
            yield _parse_json(line)


@dataclass(frozen=True)
class _FileRecords:
    fingerprint: tuple[int, int, int, int]
    events: list
    rejected: int


class LogSource:
    def __init__(self, directory, refresh_ms):
        self._directory = Path(directory)
        self._refresh_seconds = refresh_ms / 1000
        self._lock = Lock()
        self._files = {}
        self._snapshot = None
        self._refreshed_at = float("-inf")

    def snapshot(self):
        """Return the most recent read-only index of complete and rejected records."""
        with self._lock:
            if monotonic() - self._refreshed_at >= self._refresh_seconds:
                self._refresh()
            return self._snapshot

    def _refresh(self):
        files = {}
        skipped = 0
        with os.scandir(self._directory) as directory:
            entries = sorted(directory, key=lambda item: (item.name.casefold(), item.name))
        for entry in entries:
            extension = Path(entry.name).suffix.lower()
            if extension not in _LOG_EXTENSIONS:
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                info = entry.stat(follow_symlinks=False)
                if info.st_size > _MAX_FILE_BYTES:
                    skipped += 1
                    continue
                fingerprint = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                cached = self._files.get(entry.name)
                if cached is not None and cached.fingerprint == fingerprint:
                    files[entry.name] = cached
                    continue
                with open(entry.path, "rb") as log:
                    content = log.read(_MAX_FILE_BYTES + 1)
                if len(content) > _MAX_FILE_BYTES:
                    skipped += 1
                    continue
                events = []
                rejected = 0
                for record in _read_records(content.decode("utf-8-sig", errors="replace"), extension):
                    event = normalize_event(record)
                    if event is None:
                        rejected += 1
                    else:
                        events.append(event)
                files[entry.name] = _FileRecords(fingerprint, events, rejected)
            except FileNotFoundError:
                continue
            except OSError:
                skipped += 1

        if (
            self._snapshot is None
            or self._snapshot["skippedFiles"] != skipped
            or len(files) != len(self._files)
            or any(data is not self._files.get(name) for name, data in files.items())
        ):
            events = tuple(event for data in files.values() for event in data.events)
            self._snapshot = {
                **index_events(events),
                "orderedEvents": events,
                "rejectedRecords": sum(data.rejected for data in files.values()),
                "skippedFiles": skipped,
            }
        self._files = files
        self._refreshed_at = monotonic()
