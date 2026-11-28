"""Summarize telemetry field coverage without printing individual records."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from fleetguard.log_source import _LOG_EXTENSIONS, _read_records
from fleetguard.telemetry import SENSOR_FIELDS, normalize_event, parse_timestamp


def audit(paths):
    source_fields = Counter()
    populated = Counter()
    times = defaultdict(set)
    latest = {}
    formats = Counter()
    invalid = duplicates = late = 0
    for path in paths:
        for record in _read_records(path.read_text(encoding="utf-8-sig", errors="replace"), path.suffix.lower()):
            if isinstance(record, dict):
                formats["raw" if "asset_id" in record else "canonical" if "vehicleId" in record else "other"] += 1
                source_fields.update(key for key, value in record.items() if key != "gps" and value is not None)
                if isinstance(record.get("gps"), dict):
                    source_fields.update(f"gps.{key}" for key, value in record["gps"].items() if value is not None)
            event = normalize_event(record)
            if event is None:
                invalid += 1
                continue
            populated.update(key for key, value in event.items() if value is not None)
            vehicle = event["vehicleId"]
            timestamp = parse_timestamp(event["timestamp"])
            if timestamp in times[vehicle]:
                duplicates += 1
            elif vehicle in latest and timestamp < latest[vehicle]:
                late += 1
            times[vehicle].add(timestamp)
            latest[vehicle] = max(latest.get(vehicle, timestamp), timestamp)

    intervals = []
    for vehicle_times in times.values():
        ordered = sorted(vehicle_times)
        intervals.extend(round(right - left, 3) for left, right in zip(ordered, ordered[1:]))
    return {
        "validRecords": populated["vehicleId"],
        "invalidRecords": invalid,
        "vehicles": len(times),
        "duplicateTimestamps": duplicates,
        "outOfOrderRecords": late,
        "medianIntervalSeconds": median(intervals) if intervals else None,
        "maxIntervalSeconds": max(intervals, default=None),
        "sourceFormats": dict(formats),
        "sourceFieldsPresent": dict(source_fields),
        "canonicalFieldsPresent": dict(populated),
        "optionalSensorsMissing": [target for target, _, _ in SENSOR_FIELDS.values() if not populated[target]],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path, help="Local JSON, NDJSON or simulator export files or directories")
    args = parser.parse_args()
    paths = []
    for path in args.paths:
        if path.is_dir():
            paths.extend(file for file in sorted(path.iterdir()) if file.is_file() and file.suffix.lower() in _LOG_EXTENSIONS)
        elif path.is_file():
            paths.append(path)
        else:
            parser.error(f"input not found: {path}")
    print(json.dumps(audit(dict.fromkeys(paths)), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
