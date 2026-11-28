"""Regression coverage for event-time operating, offline and health rules."""

import unittest

from fleetguard.state_engine import StateConfig, StateEngine
from fleetguard.telemetry import iso_timestamp


_START = 1_790_000_000
_TRUSTED = {"accepted": True, "trusted": True}


def event(second, speed=0, vehicle="truck-one", **changes):
    return {
        "vehicleId": vehicle, "timestamp": iso_timestamp(_START + second),
        "speedKmh": speed, "ignition": True, **changes,
    }


def events_of(events, kind):
    return [item for item in events if item["type"] == kind]


class StateEngineTests(unittest.TestCase):
    def test_overspeed_requires_sustained_evidence_and_resolves_once(self):
        engine = StateEngine(StateConfig(overspeed_seconds=3))
        self.assertFalse(events_of(engine.observe(event(0, 100), _TRUSTED), "overspeed"))
        self.assertFalse(events_of(engine.observe(event(2, 85), _TRUSTED), "overspeed"))
        self.assertFalse(events_of(engine.observe(event(3, 100), _TRUSTED), "overspeed"))
        started, = events_of(engine.observe(event(6, 100), _TRUSTED), "overspeed")
        self.assertEqual(started["phase"], "started")
        self.assertFalse(events_of(engine.observe(event(7, 105), _TRUSTED), "overspeed"))
        self.assertEqual(engine.observe(event(7, 110), {"accepted": False, "trusted": False}), [])
        resolved, = events_of(engine.observe(event(8, 85), _TRUSTED), "overspeed")
        self.assertEqual(resolved["phase"], "resolved")
        self.assertEqual(resolved["details"]["incidentId"], started["id"])
        self.assertFalse(events_of(engine.observe(event(9, 85), _TRUSTED), "overspeed"))

    def test_idle_stop_and_acceleration_use_contiguous_samples(self):
        engine = StateEngine(StateConfig(prolonged_idle_seconds=2, unexpected_stop_seconds=2))
        engine.observe(event(0), _TRUSTED)
        acceleration, = events_of(engine.observe(event(1, 25), _TRUSTED), "harsh_acceleration")
        self.assertEqual(acceleration["phase"], "occurred")
        braking, = events_of(engine.observe(event(2), _TRUSTED), "harsh_braking")
        self.assertLess(braking["details"]["accelerationMps2"], 0)
        started = engine.observe(event(4), _TRUSTED)
        self.assertEqual(
            {item["type"] for item in started}, {"unexpected_stop", "prolonged_idle"},
        )
        resolved = engine.observe(event(5, 25), _TRUSTED)
        self.assertEqual(
            {item["type"] for item in resolved if item["phase"] == "resolved"},
            {"unexpected_stop", "prolonged_idle"},
        )
        self.assertFalse(events_of(engine.observe(event(25), _TRUSTED), "harsh_braking"))

    def test_offline_isolates_vehicles_and_replays_same_incident(self):
        config = StateConfig(offline_seconds=8)
        engine = StateEngine(config)
        engine.observe(event(0, 30), _TRUSTED)
        engine.observe(event(5, 20, vehicle="truck-two"), _TRUSTED)
        self.assertEqual(engine.tick(_START + 7), [])
        started, = engine.tick(_START + 8)
        self.assertEqual(started["phase"], "started")
        self.assertEqual(started["vehicleId"], "truck-one")
        self.assertEqual(engine.status("truck-one"), "offline")
        self.assertEqual(engine.status("truck-two"), "moving")
        self.assertEqual(engine.tick(_START + 9), [])

        resolved, = events_of(engine.observe(event(10, 30), _TRUSTED), "offline")
        self.assertEqual(resolved["details"]["incidentId"], started["id"])
        self.assertEqual(engine.status("truck-one"), "moving")
        replay = StateEngine(config)
        replay.observe(event(0, 30), _TRUSTED)
        replayed = events_of(replay.observe(event(10, 30), _TRUSTED), "offline")
        self.assertEqual(replayed, [started, resolved])

    def test_health_uses_independent_sensors_even_if_gps_is_untrusted(self):
        engine = StateEngine(StateConfig(
            temp_baseline_min_samples=3, temp_above_baseline_c=10, health_sustain_seconds=2,
        ))
        for second in range(3):
            self.assertEqual(engine.observe(event(second, engineTempC=82), _TRUSTED), [])
        engine.observe(event(3, engineTempC=96, tyrePressureFrontPsi=20), _TRUSTED)
        bad_gps = {"accepted": True, "trusted": False, "reasons": ["low_gps_accuracy"]}
        self.assertEqual(engine.observe(event(4), bad_gps), [])
        self.assertEqual(engine.observe(event(5, engineTempC=96, tyrePressureFrontPsi=20), bad_gps), [])
        started = engine.observe(event(7, engineTempC=96, tyrePressureFrontPsi=20), bad_gps)
        self.assertEqual(
            {item["type"] for item in started}, {"engine_overtemperature", "front_tyre_low_pressure"},
        )
        self.assertEqual(engine.observe(event(8), _TRUSTED), [])
        resolved = engine.observe(event(9, engineTempC=85, tyrePressureFrontPsi=32), _TRUSTED)
        self.assertTrue(all(item["phase"] == "resolved" for item in resolved))
        self.assertEqual(len(resolved), 2)

    def test_creeping_does_not_start_prolonged_idle(self):
        engine = StateEngine(StateConfig(prolonged_idle_seconds=1))
        engine.observe(event(0, speed=1), _TRUSTED)
        self.assertEqual(engine.observe(event(1, speed=1), _TRUSTED), [])
        self.assertEqual(engine.status("truck-one"), "idling")
        engine.observe(event(2, speed=0.5), _TRUSTED)
        result, = engine.observe(event(3, speed=0.5), _TRUSTED)
        self.assertEqual(result["type"], "prolonged_idle")

    def test_parking_reported_from_first_sample_can_start_and_resolve(self):
        engine = StateEngine(StateConfig(prolonged_parking_seconds=3))
        engine.observe(event(0, ignition=False), _TRUSTED)
        self.assertEqual(engine.observe(event(2, ignition=False), _TRUSTED), [])
        started, = engine.observe(event(3, ignition=False), _TRUSTED)
        self.assertEqual(started["type"], "prolonged_parking")
        resolved, = engine.observe(event(4, ignition=True), _TRUSTED)
        self.assertEqual(resolved["phase"], "resolved")
        self.assertEqual(resolved["details"]["incidentId"], started["id"])
