import json
import tempfile
import unittest
from pathlib import Path

from fleetguard.demo import DemoSource
from fleetguard.log_source import LogSource
from fleetguard.telemetry import latest_vehicles, normalize_event, parse_timestamp


_SIMULATOR_EVENT = """[2026-01-01 12:00:01] Telemetry generated for DEMO_01: {
  schema_version: '1.0',
  event_type: 'fleet_telemetry',
  asset_id: 'DEMO_01',
  make_model: 'Demo 42',
  timestamp: '2026-01-01T12:00:01.123Z',
  speed_kmh: 12,
  heading_deg: 77,
  engine_rpm: 560,
  fuel_consumption_lph: 0.8,
  ignition_on: true,
  gps: { latitude: 11.88, longitude: 75.75, accuracy_m: 3 }
}
"""


class TelemetryTests(unittest.TestCase):
    def test_loads_simulator_text_and_jsonl_and_prefers_latest_duplicate(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        simulator = directory / "01-simulator.txt"
        stream = directory / "02-stream.jsonl"

        simulator.write_text(
            _SIMULATOR_EVENT + _SIMULATOR_EVENT.replace("speed_kmh: 12", "speed_kmh: 13"),
            encoding="utf-8",
        )
        record = {
            "asset_id": "DEMO_01",
            "timestamp": "2026-01-01T12:00:00.000Z",
            "ignition_on": False,
            "speed_kmh": 0,
            "gps": {"latitude": 11.88, "longitude": 75.74},
        }
        stream.write_text(json.dumps(record) + "\n{incomplete", encoding="utf-8")

        source = LogSource(directory, 0)
        snapshot = source.snapshot()
        self.assertEqual(snapshot["totalRecords"], 2)
        self.assertEqual(snapshot["duplicateRecords"], 1)
        self.assertEqual(snapshot["conflictingRecords"], 1)
        self.assertEqual(snapshot["rejectedRecords"], 1)
        self.assertEqual([point["status"] for point in snapshot["tracks"]["DEMO_01"]], ["parked", "moving"])
        latest, = latest_vehicles(snapshot["tracks"], parse_timestamp("2026-01-01T12:01:00Z"), 30_000)
        self.assertEqual(latest["speedKmh"], 13)
        self.assertEqual(latest["accuracyM"], 3)
        self.assertEqual(latest["engineRpm"], 560)
        self.assertEqual(latest["fuelConsumptionLph"], 0.8)
        self.assertTrue(latest["stale"])

        timestamp = "2026-01-01T12:01:01Z"
        idle = {**record, "timestamp": timestamp, "ignition_on": True}
        stream.write_text(f"{json.dumps(record)}\n{json.dumps(idle)}\n", encoding="utf-8")
        snapshot = source.snapshot()
        latest, = latest_vehicles(snapshot["tracks"], parse_timestamp(timestamp), 30_000)
        self.assertEqual(latest["status"], "idling")
        self.assertFalse(latest["stale"])
        self.assertEqual(snapshot["totalRecords"], 3)
        self.assertEqual(snapshot["rejectedRecords"], 0)

    def test_normalizes_zero_coordinates_and_rejects_invalid_timestamps(self):
        record = {
            "vehicleId": "DEMO_01",
            "timestamp": "2026-01-01T20:00:00+08:00",
            "latitude": 0,
            "longitude": 0,
            "speedKmh": 0,
            "ignition": False,
        }
        event = normalize_event(record)
        self.assertEqual(event["timestamp"], "2026-01-01T12:00:00.000Z")
        self.assertEqual(event["latitude"], 0)
        self.assertIs(event["ignition"], False)
        self.assertIsNone(normalize_event({**record, "latitude": 91}))
        self.assertIsNone(normalize_event({**record, "latitude": False}))
        self.assertIsNone(normalize_event({**record, "timestamp": "2026-02-30T12:00:00Z"}))
        self.assertIsNone(normalize_event({**record, "timestamp": "2026-02-28T12:00:00+00:99"}))

    def test_optional_sensor_fields_survive_canonical_round_trip(self):
        event = normalize_event({
            "schema_version": "1.0",
            "asset_id": "TRUCK_01",
            "device_id": "DEV_01",
            "timestamp": "2026-01-01T12:00:00.000Z",
            "gps": {"latitude": 1.2, "longitude": 3.4, "altitude_m": -5},
            "fuel_consumption_lph": 0,
            "odometer_km": 12.4,
            "engine_temp_c": 96.5,
            "fuel_level_pct": 105,
            "tyre_pressure_front_psi": False,
        })
        self.assertEqual(event["deviceId"], "DEV_01")
        self.assertEqual(event["altitudeM"], -5)
        self.assertEqual(event["fuelConsumptionLph"], 0)
        self.assertEqual(event["odometerKm"], 12.4)
        self.assertEqual(event["engineTempC"], 96.5)
        self.assertNotIn("fuelLevelPct", event)
        self.assertNotIn("tyrePressureFrontPsi", event)
        self.assertEqual(normalize_event(event), event)

    def test_demo_has_all_three_vehicle_states_a_stale_vehicle_and_replay_points(self):
        instant = parse_timestamp("2026-01-01T12:00:00Z")
        demo = DemoSource(clock=lambda: instant)
        tracks = demo.snapshot()["tracks"]
        vehicles = latest_vehicles(tracks, instant, 30_000)
        self.assertEqual(len(vehicles), 5)
        self.assertEqual({vehicle["status"] for vehicle in vehicles}, {"moving", "idling", "parked"})
        self.assertEqual(sum(vehicle["stale"] for vehicle in vehicles), 1)
        self.assertGreater(len(tracks["TRUCK_001"]), 20)
