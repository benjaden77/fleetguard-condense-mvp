import unittest

from fleetguard.geofence import GeofenceEngine
from fleetguard.telemetry import iso_timestamp


TRUSTED = {"accepted": True, "trusted": True}


def event(seconds, latitude, longitude=0, vehicle="TRUCK_001"):
    return {
        "vehicleId": vehicle, "timestamp": iso_timestamp(seconds),
        "latitude": latitude, "longitude": longitude,
    }


class GeofenceTests(unittest.TestCase):
    def test_circle_and_polygon_entry_exit_dwell_and_deduplication(self):
        zones = [
            {"id": "yard", "latitude": 0, "longitude": 0, "radiusM": 110},
            {"id": "lot", "points": [[-0.001, -0.001], [-0.001, 0.001], [0.001, 0.001], [0.001, -0.001]]},
        ]
        engine = GeofenceEngine(zones)
        self.assertEqual(engine.observe(event(0, 0.002), TRUSTED), [])
        self.assertEqual(engine.observe(event(5, 0), {"accepted": True, "trusted": False}), [])
        entered = engine.observe(event(10, 0), TRUSTED)
        self.assertEqual([alert["type"] for alert in entered], ["geofence_enter", "geofence_enter"])
        self.assertEqual(len({alert["id"] for alert in entered}), 2)
        self.assertEqual(engine.observe(event(10, 0), TRUSTED), [])
        engine.observe(event(20, 0), TRUSTED)
        self.assertEqual([entry["dwellSeconds"] for entry in engine.snapshot()["occupancy"]], [10, 10])
        exited = engine.observe(event(30, 0.002), TRUSTED)
        self.assertEqual([alert["details"]["dwellSeconds"] for alert in exited], [20, 20])
        self.assertEqual(engine.snapshot()["occupancy"], [])

    def test_occupancy_restarts_after_gap_and_route_alert_recovers(self):
        zones = [{"id": "hub", "latitude": 0, "longitude": 179.999, "radiusM": 125}]
        routes = [{"id": "lane", "points": [[0, 179.999], [0, -179.997]], "corridorM": 100, "vehicleIds": ["TRUCK_001"]}]
        engine = GeofenceEngine(zones, routes, max_gap_seconds=20)
        self.assertEqual(engine.observe(event(0, 0, 179.999), TRUSTED), [])
        self.assertEqual(engine.observe(event(10, 0.002, -179.999, vehicle="TRUCK_002"), TRUSTED), [])
        started, = engine.observe(event(30, 0.002, -179.999), TRUSTED)
        self.assertEqual((started["type"], started["phase"]), ("route_deviation", "started"))
        self.assertGreater(started["details"]["distanceM"], 200)
        self.assertEqual(engine.observe(event(35, 0.002, -179.999), TRUSTED), [])
        resolved, = engine.observe(event(40, 0, -179.999), TRUSTED)
        self.assertEqual(resolved["phase"], "resolved")

    def test_planned_stop_and_restricted_incident_require_trusted_evidence(self):
        zones = [
            {"id": "dock", "latitude": 0, "longitude": 0, "radiusM": 100, "category": "stop"},
            {"id": "construction", "latitude": 0, "longitude": 0, "radiusM": 100, "category": "restricted"},
        ]
        engine = GeofenceEngine(zones, max_gap_seconds=20)
        self.assertFalse(engine.is_planned_stop("TRUCK_001"))
        alert, = engine.observe(event(0, 0), TRUSTED)
        self.assertEqual((alert["type"], alert["phase"], alert["severity"]), ("restricted_zone", "started", "warning"))
        self.assertTrue(engine.is_planned_stop("TRUCK_001", 10))
        self.assertFalse(engine.is_planned_stop("TRUCK_001", 25))
        self.assertEqual(engine.observe(event(25, 1), {"accepted": True, "trusted": False}), [])
        resolved, = engine.observe(event(30, 1), TRUSTED)
        self.assertEqual(resolved["phase"], "resolved")
        self.assertEqual(resolved["details"]["incidentId"], alert["id"])
        self.assertFalse(engine.is_planned_stop("TRUCK_001"))

    def test_rejects_invalid_zone_configuration(self):
        with self.assertRaises(ValueError):
            GeofenceEngine([{"id": "X", "latitude": 91, "longitude": 0, "radiusM": 100}])
        with self.assertRaises(ValueError):
            GeofenceEngine([{"id": "X", "points": [[0, 0], [1, 1], [1, 1]]}])
