import unittest

from fleetguard.analytics import operational_summary
from fleetguard.telemetry import iso_timestamp
from fleetguard.trip_engine import TripEngine


class OperationsAnalyticsTests(unittest.TestCase):
    def test_today_summary_and_average_moving_speed(self):
        engine = TripEngine()
        quality = {"accepted": True, "trusted": True}
        for second, longitude in ((86_395, 0), (86_405, 0.001)):
            engine.observe({
                "vehicleId": "A", "timestamp": iso_timestamp(second), "latitude": 0, "longitude": longitude,
                "speedKmh": 40, "ignition": True,
            }, quality)
        summary = operational_summary(engine.snapshot(), now_seconds=86_410)
        self.assertEqual(summary["timeZone"], "UTC")
        self.assertEqual(summary["today"]["date"], "1970-01-02")
        self.assertEqual(summary["today"]["fleet"]["movingSeconds"], 5)
        self.assertEqual([day["date"] for day in summary["daily"]], ["1970-01-02", "1970-01-01"])
        self.assertAlmostEqual(summary["fleet"]["averageSpeedKmh"], 40, delta=0.15)

    def test_utilization_excludes_missing_time_and_fuel_is_coverage_qualified(self):
        engine = TripEngine(max_gap_seconds=20)
        quality = {"accepted": True, "trusted": True}
        for vehicle, second, speed, ignition, rate in (
            ("A", 0, 30, True, None),
            ("A", 10, 0, None, None),
            ("A", 20, 0, True, None),
            ("A", 30, 0, True, None),
            ("A", 80, 0, True, None),
            ("B", 0, 0, True, 3.6),
            ("B", 10, 0, True, 3.6),
        ):
            engine.observe({
                "vehicleId": vehicle, "timestamp": iso_timestamp(second), "latitude": 0, "longitude": 0,
                "speedKmh": speed, "ignition": ignition, "fuelConsumptionLph": rate,
            }, quality)

        summary = operational_summary(engine.snapshot())
        fleet = summary["fleet"]
        self.assertEqual((fleet["observedSeconds"], fleet["classifiedSeconds"], fleet["gapSeconds"]), (40, 30, 50))
        self.assertEqual(fleet["utilizationPct"], 33.33)
        self.assertEqual(fleet["fuelLiters"], 0.01)
        self.assertEqual(fleet["fuelCoveragePct"], 25)
        self.assertEqual(fleet["idleFuelCoveragePct"], 50)
        self.assertIsNone(summary["vehicles"][0]["fuelLiters"])
        self.assertIsNone(operational_summary({"totals": []})["fleet"]["utilizationPct"])
