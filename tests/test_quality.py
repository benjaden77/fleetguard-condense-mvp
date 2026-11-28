"""Regression coverage for sequential telemetry quality and position retention."""

import unittest

from fleetguard.quality import QualityConfig, QualityEngine, distance_m
from fleetguard.telemetry import iso_timestamp, normalize_event


def observation(second, vehicle="truck-one", **changes):
    event = {
        "vehicleId": vehicle,
        "timestamp": iso_timestamp(1_790_000_000 + second),
        "latitude": 11.9,
        "longitude": 75.7,
        "accuracyM": 2,
        "speedKmh": 0,
        "ignition": True,
    }
    return normalize_event({**event, **changes})


class QualityEngineTests(unittest.TestCase):
    def test_duplicates_conflicts_and_late_events_do_not_replace_position(self):
        engine = QualityEngine()
        first = observation(0)
        latest = observation(2)
        engine.observe(first)
        engine.observe(latest)

        same = engine.observe(first)
        conflict = engine.observe({**latest, "speedKmh": 25})
        late = engine.observe(observation(1))
        for result in (same, conflict, late):
            self.assertFalse(result["accepted"])
            self.assertFalse(result["trusted"])
            self.assertEqual(result["lastTrusted"]["timestamp"], latest["timestamp"])
        self.assertEqual(same["reasons"], ["duplicate_timestamp"])
        self.assertIn("conflicting_duplicate", conflict["reasons"])
        self.assertEqual(late["reasons"], ["out_of_order"])
        self.assertTrue(engine.observe(observation(0, vehicle="truck-two"))["trusted"])

    def test_outliers_keep_last_trusted_point_and_later_sample_recovers(self):
        engine = QualityEngine()
        first = observation(0)
        engine.observe(first)
        jump = engine.observe(observation(1, latitude=12.0))
        inaccurate = engine.observe(observation(2, accuracyM=80))
        conflict = engine.observe(observation(3, latitude=11.9005))
        for result, expected in (
            (jump, "impossible_gps_jump"),
            (inaccurate, "low_gps_accuracy"),
            (conflict, "stationary_travel_conflict"),
        ):
            self.assertTrue(result["accepted"])
            self.assertFalse(result["trusted"])
            self.assertIn(expected, result["reasons"])
            self.assertLess(result["score"], 100)
            self.assertEqual(result["lastTrusted"]["timestamp"], first["timestamp"])
        recovered = engine.observe(observation(4, latitude=11.9001, speedKmh=18))
        self.assertTrue(recovered["trusted"])
        self.assertEqual(recovered["lastTrusted"]["latitude"], 11.9001)

    def test_freeze_and_odometer_checks_are_sequential(self):
        engine = QualityEngine(QualityConfig(frozen_seconds=3))
        self.assertTrue(engine.observe(observation(0, speedKmh=30, odometerKm=5))["trusted"])
        self.assertTrue(engine.observe(observation(2, speedKmh=30, odometerKm=5.02))["trusted"])
        frozen = engine.observe(observation(3, speedKmh=30, odometerKm=5.03))
        self.assertIn("frozen_gps_while_moving", frozen["reasons"])
        odometer = engine.observe(observation(4, latitude=11.9001, speedKmh=30, odometerKm=3))
        self.assertIn("odometer_discontinuity", odometer["reasons"])
        self.assertTrue(engine.observe(
            observation(5, latitude=11.9002, speedKmh=30, odometerKm=3.01)
        )["trusted"])

    def test_distance_handles_antimeridian_and_missing_accuracy_remains_compatible(self):
        first = observation(0, latitude=0, longitude=179.99995, accuracyM=None)
        second = observation(1, latitude=0, longitude=-179.99995, accuracyM=None)
        self.assertLess(distance_m(first, second), 12)
        engine = QualityEngine()
        self.assertTrue(engine.observe(first)["trusted"])
        self.assertTrue(engine.observe(second)["trusted"])

    def test_gps_must_agree_with_nonzero_reported_speed_when_accuracy_allows(self):
        engine = QualityEngine()
        first = observation(0, speedKmh=25)
        engine.observe(first)
        result = engine.observe(observation(2, latitude=11.90085, speedKmh=25))
        self.assertFalse(result["trusted"])
        self.assertEqual(result["reasons"], ["reported_speed_travel_conflict"])
        self.assertEqual(result["lastTrusted"]["timestamp"], first["timestamp"])
