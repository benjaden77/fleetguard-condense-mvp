import json
import time
import urllib.request

from datetime import datetime

URL = "http://127.0.0.1:3000/api/fleet"

previous = {}
previous_count = None

for i in range(12):

    with urllib.request.urlopen(URL, timeout=10) as response:
        data = json.load(response)

    now = datetime.fromisoformat(data["serverTime"])
    count = data.get("receivedEvents", 0)

    increment = (
        0 if previous_count is None
        else count - previous_count
    )

    print(
        f"\n[{i + 1:02d}/12] "
        f"Events={count} | "
        f"New={increment} | "
        f"Rejected={data.get('rejectedRecords', 0)} | "
        f"SkippedFiles={data.get('skippedFiles', 0)}"
    )

    for vehicle in sorted(
        data["vehicles"],
        key=lambda v: v["vehicleId"]
    ):

        vid = vehicle["vehicleId"]
        stamp = vehicle["timestamp"]
        event_time = datetime.fromisoformat(stamp)

        age = (now - event_time).total_seconds()

        changed = previous.get(vid) != stamp

        print(
            f"{vid} | "
            f"Age={age:7.2f}s | "
            f"Updated={str(changed):5s} | "
            f"Stale={str(vehicle['stale']):5s} | "
            f"Speed={vehicle.get('speedKmh')} | "
            f"Status={vehicle.get('status')}"
        )

        previous[vid] = stamp

    previous_count = count

    if i < 11:
        time.sleep(5)

print("\nAUDIT COMPLETE")