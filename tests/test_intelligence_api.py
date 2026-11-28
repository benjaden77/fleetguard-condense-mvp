import json
import time
import unittest
from tempfile import TemporaryDirectory

from fleetguard.telemetry import iso_timestamp
from test_server import request, running_server


class IntelligenceAPITests(unittest.TestCase):
    def test_recent_map_and_replay_use_first_accepted_and_trusted_points(self):
        now = int(time.time())
        settings = {"zones": [{"id": "D", "name": "Depot", "latitude": 11.89, "longitude": 75.75, "radiusM": 40}]}
        token = "local-test-fixture-ingest-key"

        def point(seconds, *, latitude=11.89, speed=0, name="Test vehicle"):
            return {
                "vehicleId": "T1", "vehicleName": name, "deviceId": "internal-test-device",
                "timestamp": iso_timestamp(now + seconds), "latitude": latitude, "longitude": 75.75,
                "speedKmh": speed, "accuracyM": 3, "ignition": True,
            }

        with TemporaryDirectory() as logs, running_server(
            log_dir=logs, ingest_token=token, mode="live", refresh_ms=0, rule_config=json.dumps(settings),
        ) as port:
            initial = [point(-8), point(-6), point(-6, speed=180, name="conflict")]
            status, _ = request(port, "POST", "/api/telemetry", json.dumps(initial), token)
            self.assertEqual(status, 202)
            _, body = request(port, "GET", "/api/fleet")
            vehicle, = json.loads(body)["vehicles"]
            self.assertEqual(vehicle["speedKmh"], 0)
            self.assertEqual(vehicle["vehicleName"], "Test vehicle")
            self.assertNotIn("deviceId", vehicle)

            status, _ = request(port, "POST", "/api/telemetry", json.dumps([point(-4, latitude=45), point(-7)]), token)
            self.assertEqual(status, 202)
            _, body = request(port, "GET", "/api/fleet")
            fleet = json.loads(body)
            vehicle, = fleet["vehicles"]
            self.assertEqual(vehicle["positionTimestamp"], iso_timestamp(now - 6))
            self.assertEqual(vehicle["latitude"], 11.89)
            self.assertFalse(vehicle["quality"]["trusted"])
            self.assertNotIn("orderedEvents", fleet)

            response, body = request(port, "GET", "/api/vehicles/T1/track?trusted=1")
            self.assertEqual(response, 200)
            track = json.loads(body)["points"]
            self.assertEqual([point["timestamp"] for point in track], [iso_timestamp(now - 8), iso_timestamp(now - 6)])
            self.assertTrue(all("deviceId" not in point for point in track))
            _, body = request(port, "GET", "/api/vehicles/T1/track")
            self.assertEqual(len(json.loads(body)["points"]), 4)

            response, body = request(port, "GET", "/api/intelligence")
            self.assertEqual(response, 200)
            intelligence = json.loads(body)
            self.assertEqual(intelligence["quality"]["duplicate"], 1)
            self.assertEqual(intelligence["quality"]["outOfOrder"], 1)
            self.assertEqual(intelligence["quality"]["trusted"], 2)
            self.assertEqual(intelligence["geofences"]["occupancy"][0]["zoneId"], "D")
            self.assertEqual(intelligence["alerts"][0]["type"], "gps_quality")
            self.assertEqual(intelligence["risk"][0]["score"], 0)
            self.assertNotIn("internal-test-device", body.decode())

    def test_operations_asset_is_served(self):
        with running_server() as port:
            response, body = request(port, "GET", "/intelligence.js")
            self.assertEqual(response, 200)
            self.assertIn(b"createOperationsView", body)


if __name__ == "__main__":
    unittest.main()
