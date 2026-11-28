import http.client
import io
import json
import secrets
import threading
import time
import unittest
from contextlib import contextmanager
from tempfile import TemporaryDirectory

from fleetguard.telemetry import iso_timestamp, parse_timestamp
from scripts.stream_to_fleet import FleetReceiver, forward_stdin
from server import FleetServer


@contextmanager
def running_server(**options):
    with FleetServer(**options) as app:
        thread = threading.Thread(target=app.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield app.server_port
        finally:
            app.shutdown()
            thread.join()


def request(port, method, path, body=None, token=None, *, chunked=False):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request(method, path, body=body, headers=headers, encode_chunked=chunked)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


class FleetServerTest(unittest.TestCase):
    def test_live_ingest_and_history_survive_restart(self):
        token = secrets.token_hex(32)
        event = {
            "schema_version": "1.0", "event_type": "fleet_telemetry", "asset_id": "TRUCK_TEST",
            "timestamp": iso_timestamp(time.time() - 1), "speed_kmh": 18, "ignition_on": True,
            "gps": {"latitude": 11.889, "longitude": 75.75, "accuracy_m": 2.8},
        }
        later = {**event, "timestamp": iso_timestamp(time.time()), "speed_kmh": 0, "ignition_on": False}
        with TemporaryDirectory() as log_dir:
            options = {"log_dir": log_dir, "ingest_token": token, "mode": "live", "refresh_ms": 0}
            with running_server(**options) as port:
                def post(payload, auth=token):
                    return request(port, "POST", "/api/telemetry", json.dumps(payload), auth)[0]

                self.assertEqual(json.loads(request(port, "GET", "/api/fleet")[1])["vehicles"], [])
                self.assertEqual(post(event, "incorrect"), 401)
                self.assertEqual(post([event, {}]), 400)
                self.assertEqual(post(None), 400)
                self.assertEqual(post("x" * 270_000), 413)
                raw = json.dumps([later, event]).encode("utf-8")
                self.assertEqual(request(port, "POST", "/api/telemetry", [raw[:10], raw[10:]], token, chunked=True)[0], 202)

                status, body = request(port, "GET", "/api/fleet")
                self.assertEqual(status, 200)
                fleet = json.loads(body)
                self.assertEqual(fleet["mode"], "live")
                self.assertEqual(fleet["receivedEvents"], 2)
                self.assertGreaterEqual(parse_timestamp(fleet["lastReceivedAt"]), parse_timestamp(later["timestamp"]))
                self.assertEqual(fleet["vehicles"][0]["status"], "parked")
                self.assertFalse(fleet["vehicles"][0]["stale"])

            with running_server(**options) as port:
                status, body = request(port, "GET", "/api/vehicles/TRUCK_TEST/track")
                self.assertEqual(status, 200)
                self.assertEqual([point["status"] for point in json.loads(body)["points"]], ["moving", "parked"])
                self.assertEqual(request(port, "GET", "/api/vehicles/TRUCK_TEST/track?start=bad")[0], 400)
                _, body = request(port, "GET", "/api/fleet")
                reopened = json.loads(body)
                self.assertEqual(reopened["receivedEvents"], 0)
                self.assertIsNone(reopened["lastReceivedAt"])
                self.assertEqual(reopened["totalRecords"], 2)

    def test_stream_bridge_updates_fleet(self):
        token = secrets.token_hex(32)
        event = {"vehicleId": "TRUCK_DEMO", "timestamp": iso_timestamp(time.time()), "latitude": 11.89, "longitude": 75.75}
        with TemporaryDirectory() as log_dir, running_server(log_dir=log_dir, ingest_token=token, mode="live", refresh_ms=0) as port:
            receiver = FleetReceiver(f"http://127.0.0.1:{port}/api/telemetry", token)
            self.assertEqual(forward_stdin(receiver, io.StringIO(json.dumps(event) + "\n")), 0)
            status, body = request(port, "GET", "/api/fleet")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["vehicles"][0]["vehicleId"], "TRUCK_DEMO")


if __name__ == "__main__":
    unittest.main()
