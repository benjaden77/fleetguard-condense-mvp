import unittest

from fleetguard.telemetry import iso_timestamp
from fleetguard.trip_engine import TripEngine


TRUSTED = {"accepted": True, "trusted": True}


def point(seconds, speed, *, ignition=True, longitude=0, fuel=None):
    return {
        "vehicleId": "TRUCK_001", "timestamp": iso_timestamp(seconds),
        "latitude": 0, "longitude": longitude, "speedKmh": speed,
        "ignition": ignition, "fuelConsumptionLph": fuel,
    }


class TripEngineTests(unittest.TestCase):
    def test_journey_tracks_trusted_mileage_speed_stops_and_supported_fuel(self):
        engine = TripEngine()
        started, = engine.observe(point(0, 30, fuel=3.6), TRUSTED)
        engine.observe(point(5, 30, longitude=36), {"accepted": True, "trusted": False})
        engine.observe(point(10, 0.5, longitude=0.0008, fuel=3.6), TRUSTED)
        engine.observe(point(20, 0, longitude=0.0008, fuel=3.6), TRUSTED)
        engine.observe(point(30, 30, longitude=0.0008, fuel=3.6), TRUSTED)
        ended, = engine.observe(point(40, 0, ignition=False, longitude=0.0016), TRUSTED)
        engine.observe(point(50, 0, ignition=False, longitude=0.0016), TRUSTED)
        snapshot = engine.snapshot()
        trip, = snapshot["completed"]
        totals, = snapshot["totals"]
        self.assertEqual((started["type"], ended["type"]), ("trip_started", "trip_ended"))
        self.assertEqual(started["details"]["tripId"], ended["details"]["tripId"])
        self.assertEqual(trip["endReason"], "ignition_off")
        self.assertEqual(trip["pointCount"], 5)
        self.assertEqual([item["speedKmh"] for item in trip["points"]], [30, 0.5, 0, 30, 0])
        self.assertEqual((trip["movingSeconds"], trip["idleSeconds"], totals["stoppedSeconds"]), (20, 20, 10))
        self.assertAlmostEqual(trip["distanceKm"], 0.178, places=3)
        self.assertEqual(trip["stops"][0]["durationSeconds"], 20)
        self.assertEqual(trip["fuelLiters"], 0.03)
        self.assertEqual(trip["idleFuelLiters"], 0.01)
        self.assertEqual((trip["fuelCoverageSeconds"], trip["idleFuelCoverageSeconds"]), (30, 10))

    def test_daily_distance_durations_and_gap_respect_utc_boundary_and_retention(self):
        engine = TripEngine(max_gap_seconds=20, daily_retention_days=2)
        engine.observe(point(86_395, 30, fuel=3.6), TRUSTED)
        engine.observe(point(86_405, 30, longitude=0.0008, fuel=3.6), TRUSTED)
        first, second = engine.snapshot()["daily"]
        self.assertEqual((first["date"], second["date"]), ("1970-01-01", "1970-01-02"))
        self.assertEqual((first["movingSeconds"], second["movingSeconds"]), (5, 5))
        self.assertAlmostEqual(first["distanceKm"], second["distanceKm"], places=4)
        self.assertEqual((first["fuelLiters"], second["fuelLiters"]), (0.005, 0.005))
        engine.observe(point(5 * 86_400 + 5, 30, longitude=0.001), TRUSTED)
        daily = engine.snapshot()["daily"]
        self.assertEqual([row["date"] for row in daily], ["1970-01-05", "1970-01-06"])
        self.assertEqual([row["gapSeconds"] for row in daily], [86_400, 5])

    def test_gap_ends_trip_without_inventing_travel_or_fuel(self):
        engine = TripEngine(max_gap_seconds=20)
        engine.observe(point(0, 30), TRUSTED)
        engine.observe(point(10, 30, longitude=0.001), TRUSTED)
        ended, = engine.tick(31)
        self.assertEqual(ended["details"]["endReason"], "telemetry_gap")
        self.assertEqual(ended["timestamp"], iso_timestamp(10))
        self.assertEqual(engine.tick(32), [])
        started, = engine.observe(point(50, 30, longitude=0.004), TRUSTED)
        self.assertEqual(started["type"], "trip_started")
        self.assertEqual(engine.snapshot()["totals"][0]["gapSeconds"], 40)
        trip, = engine.snapshot()["active"]
        self.assertEqual(trip["distanceKm"], 0)
        self.assertIsNone(trip["fuelLiters"])
