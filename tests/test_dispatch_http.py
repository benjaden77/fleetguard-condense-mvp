import http.client
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

from fleetguard.telemetry import iso_timestamp
from server import FleetServer
from test_server import request, running_server


INGEST_TOKEN = "fixture-only-remote-ingest-token"
DISPATCH_TOKEN = "fixture-only-separate-dispatch-token"
RULES = json.dumps({"zones": [
    {"id": "dock", "name": "Dock", "category": "stop", "latitude": 0, "longitude": 0.0018, "radiusM": 45},
    {"id": "warehouse", "name": "Warehouse", "category": "stop", "latitude": 0, "longitude": 0, "radiusM": 45},
]})


class DispatchHTTPTests(unittest.TestCase):
    def test_schedule_observed_crossings_alert_processing_and_restart(self):
        base = 1_780_000_000
        clock = SimpleNamespace(now=base)
        def stamp(relative):
            return iso_timestamp(base + relative)

        def point(vehicle, seconds, longitude, speed=18, accuracy=2):
            return {
                "vehicleId": vehicle, "timestamp": stamp(seconds), "latitude": 0, "longitude": longitude,
                "speedKmh": speed, "accuracyM": accuracy, "ignition": True,
            }

        def call(port, method, path, payload=None, token=DISPATCH_TOKEN):
            status, body = request(port, method, path, json.dumps(payload) if payload is not None else None, token)
            return status, json.loads(body)

        def ingest(port, seconds, *rows):
            clock.now = base + seconds
            self.assertEqual(call(port, "POST", "/api/telemetry", list(rows), INGEST_TOKEN)[0], 202)

        with TemporaryDirectory() as directory, patch("server.time", SimpleNamespace(time=lambda: clock.now)):
            options = {
                "mode": "live", "log_dir": directory, "ingest_token": INGEST_TOKEN, "refresh_ms": 0, "rule_config": RULES,
                "dispatch_path": Path(directory) / "dispatch.sqlite3", "dispatch_token": DISPATCH_TOKEN,
            }
            with running_server(**options) as port:
                guest = call(port, "GET", "/api/dispatch", token=None)[1]
                self.assertTrue(guest["locked"])
                self.assertEqual(guest["tasks"], [])
                self.assertIn("requiresToken", guest)
                self.assertEqual(call(port, "POST", "/api/dispatch/tasks", {}, INGEST_TOKEN)[0], 401)
                ingest(port, 0, point("truck-a", 0, 0.0025), point("truck-b", 0, 0.0008))
                clock.now = base + 1
                task_data = {
                    "title": "Warehouse stop", "vehicleId": "truck-a", "zoneId": "warehouse", "originZoneId": "dock",
                    "windowStart": stamp(10), "windowEnd": stamp(25), "maxDwellMinutes": 1, "requestId": "task-fixture",
                }
                self.assertEqual(call(port, "POST", "/api/dispatch/tasks", {**task_data, "zoneId": "unknown"})[0], 400)
                status, body = call(port, "POST", "/api/dispatch/tasks", task_data)
                self.assertEqual(status, 201)
                task_id = body["task"]["id"]
                self.assertEqual(call(port, "POST", "/api/dispatch/tasks", task_data)[1]["task"]["id"], task_id)
                ingest(port, 10, point("truck-a", 10, 0.002, speed=0))
                ingest(port, 12, point("truck-b", 12, 0.0002), point("truck-a", 12, 0.0002, accuracy=180))
                status, body = call(port, "GET", "/api/dispatch")
                self.assertEqual(status, 200)
                self.assertEqual(len(body["tasks"]), 1)
                self.assertIsNone(body["tasks"][0]["arrivalAt"])
                self.assertEqual(body["alerts"], [])

                # Stay in the origin zone while the destination time window expires.
                for seconds in (20, 30, 40, 50, 60, 70, 80):
                    ingest(port, seconds, point("truck-a", seconds, 0.002, speed=0))
                _, body = call(port, "GET", "/api/dispatch")
                self.assertEqual(body["tasks"][0]["status"], "overdue")
                alerts = {alert["type"]: alert for alert in body["alerts"]}
                self.assertEqual(set(alerts), {"late_arrival", "origin_dwell_exceeded"})
                self.assertTrue(all(alert["taskId"] == task_id for alert in alerts.values()))
                late = alerts["late_arrival"]
                endpoint = f"/api/dispatch/alerts/{late['id']}"
                notification = {"action": "acknowledge", "actor": "Dispatcher", "requestId": "ack-fixture",
                                "version": late["version"]}
                status, ack = call(port, "POST", endpoint, notification)
                self.assertEqual(status, 200)
                self.assertEqual(ack["alert"]["status"], "acknowledged")
                self.assertEqual(call(port, "POST", endpoint, notification)[0], 200)
                assignment = {"action": "assign", "actor": "Dispatcher", "assignee": "Shift Lead"}
                self.assertEqual(call(port, "POST", endpoint, {**assignment, "version": late["version"]})[0], 409)
                self.assertEqual(call(port, "POST", endpoint, {**assignment, "version": ack["alert"]["version"]})[0], 200)

                ingest(port, 90, point("truck-a", 90, 0.0012))
                ingest(port, 110, point("truck-a", 110, 0.0002, speed=0))
                _, body = call(port, "GET", "/api/dispatch")
                row = body["tasks"][0]
                self.assertEqual((row["arrivalAt"], row["status"], row["timeliness"]), (stamp(110), "arrived", "late"))
                alerts = {alert["type"]: alert for alert in body["alerts"]}
                self.assertEqual(alerts["late_arrival"]["status"], "in_progress")
                self.assertEqual(alerts["late_arrival"]["conditionResolvedAt"], stamp(110))
                self.assertEqual(alerts["origin_dwell_exceeded"]["conditionResolvedAt"], stamp(90))
                ingest(port, 120, point("truck-a", 120, 0.0002, speed=0))
                ingest(port, 130, point("truck-a", 130, 0.0008, speed=20))

            with running_server(**options) as port:
                _, body = call(port, "GET", "/api/dispatch")
                self.assertEqual(body["tasks"][0]["arrivalAt"], stamp(110))
                self.assertEqual(body["tasks"][0]["departureAt"], stamp(130))
                self.assertEqual(body["metrics"]["lateArrivals"], 1)
                late = next(alert for alert in body["alerts"] if alert["type"] == "late_arrival")
                status, closed = call(port, "POST", endpoint, {
                    "action": "close", "actor": "Shift Lead", "note": "Arrival verified", "version": late["version"],
                })
                self.assertEqual(status, 200)
                self.assertEqual(closed["alert"]["status"], "closed")
                self.assertEqual(closed["alert"]["conditionResolvedAt"], stamp(110))
                self.assertEqual([row["action"] for row in closed["alert"]["history"]].count("acknowledge"), 1)

    def test_monitor_reconciles_future_crossings_without_dashboard_requests(self):
        base = 1_780_000_000
        clock = SimpleNamespace(now=base)

        def point(offset, longitude):
            return {"vehicleId": "T1", "latitude": 0, "longitude": longitude, "accuracyM": 3,
                    "timestamp": iso_timestamp(base + offset), "speedKmh": 30, "ignition": True}

        with TemporaryDirectory() as directory, patch("server.time", SimpleNamespace(time=lambda: clock.now)):
            with FleetServer(
                mode="live", log_dir=directory, ingest_token=INGEST_TOKEN, refresh_ms=0, rule_config=RULES,
                dispatch_path=Path(directory) / "dispatch.sqlite3",
            ) as app:
                thread = Thread(target=app.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                thread.start()
                try:
                    port = app.server_port
                    status, _ = request(port, "POST", "/api/telemetry", json.dumps(point(0, 0.0008)), INGEST_TOKEN)
                    self.assertEqual(status, 202)
                    clock.now = base + 1
                    task = {"title": "Future QA", "vehicleId": "T1", "zoneId": "warehouse", "maxDwellMinutes": 1,
                            "windowStart": iso_timestamp(base + 5), "windowEnd": iso_timestamp(base + 30)}
                    self.assertEqual(request(port, "POST", "/api/dispatch/tasks", json.dumps(task))[0], 201)
                    message = json.dumps([point(10, 0.0002), point(20, 0.0008)])
                    self.assertEqual(request(port, "POST", "/api/telemetry", message, INGEST_TOKEN)[0], 202)
                    _, snapshot = request(port, "GET", "/api/dispatch")
                    self.assertIsNone(json.loads(snapshot)["tasks"][0]["arrivalAt"])

                    clock.now = base + 25
                    deadline = time.monotonic() + 4
                    snapshot = app.dispatch.snapshot(clock.now)
                    while snapshot["tasks"][0]["departureAt"] is None and time.monotonic() < deadline:
                        time.sleep(0.04)
                        snapshot = app.dispatch.snapshot(clock.now)
                    observed, = snapshot["tasks"]
                    self.assertEqual(observed["arrivalAt"], iso_timestamp(base + 10))
                    self.assertEqual(observed["departureAt"], iso_timestamp(base + 20))
                finally:
                    app.shutdown()
                    thread.join()

    def test_loopback_dispatch_rejects_cross_origin_and_rebinding_hosts(self):
        with running_server(dispatch_path=":memory:") as port:
            _, content = request(port, "GET", "/api/dispatch")
            self.assertTrue(json.loads(content)["canWrite"])
            for headers in ({"Host": "other.test"}, {"Origin": "http://other.test"}):
                with self.subTest(headers=headers):
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    try:
                        connection.request("POST", "/api/dispatch/tasks", "{}", {"Content-Type": "application/json", **headers})
                        response = connection.getresponse()
                        self.assertEqual(response.status, 401)
                        response.read()
                    finally:
                        connection.close()
