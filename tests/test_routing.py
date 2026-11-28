import importlib.util
import json
import os
import signal
import unittest
from unittest.mock import patch

from condense.routing import Destinations, invalid_route, telemetry_routes, timer_route
from fleetguard.intelligence import FleetIntelligence
from fleetguard.settings import intelligence_options
from fleetguard.telemetry import normalize_event


SOURCE = {
    "schema_version": "1.0", "event_type": "fleet_telemetry", "asset_id": "T-7",
    "timestamp": "2026-01-01T00:00:00Z", "speed_kmh": 25, "ignition_on": True,
    "gps": {"latitude": 11.9, "longitude": 75.75, "accuracy_m": 3},
}
TOPICS = Destinations("out", "events", "quality", "rejected")


class RoutingTests(unittest.TestCase):
    def test_routes_preserve_base_contract_and_create_keyed_enrichment(self):
        telemetry = normalize_event(SOURCE)
        self.assertEqual(list(telemetry_routes(telemetry, TOPICS)), [("out", b"T-7", telemetry)])
        engine = FleetIntelligence()
        rows = list(telemetry_routes(telemetry, TOPICS, engine))
        self.assertEqual([(topic, key) for topic, key, _ in rows], [
            ("out", b"T-7"), ("quality", b"T-7"), ("events", b"T-7"),
        ])
        self.assertTrue(rows[0][2]["intelligence"]["quality"]["trusted"])
        self.assertEqual(rows[1][2]["type"], "telemetry_quality")
        self.assertEqual(rows[2][2]["type"], "trip_started")
        self.assertEqual(normalize_event(rows[0][2]), telemetry)

        rows = list(telemetry_routes(telemetry, TOPICS, engine))
        self.assertEqual(len(rows), 2)
        self.assertFalse(rows[0][2]["intelligence"]["quality"]["accepted"])

    def test_timer_and_rejected_routes_are_optional_and_sanitize_payloads(self):
        self.assertEqual(list(invalid_route(TOPICS, "source", 3, 10)), [("rejected", b"3:10", {
            "type": "rejected_telemetry", "reason": "invalid_telemetry",
            "source": {"topic": "source", "partition": 3, "offset": 10},
        })])
        self.assertEqual(list(invalid_route(Destinations("only"), "source", 3, 10)), [])
        engine = FleetIntelligence()
        engine.observe(normalize_event(SOURCE))
        alerts = engine.tick(1_767_225_630)
        self.assertEqual(alerts[0]["type"], "offline")
        self.assertEqual(list(timer_route(alerts[0], TOPICS)), [("events", b"T-7", alerts[0])])

    def test_shared_settings_validates_shape_and_integer_limits(self):
        options = intelligence_options('{"state":{"overspeed_kmh":80},"trip":{"max_points_per_trip":10}}')
        self.assertEqual(options["state_config"].overspeed_kmh, 80)
        self.assertEqual(options["trip_options"]["max_points_per_trip"], 10)
        for raw in ('{"quality":[]}', '{"trip":{"max_points_per_trip":1.1}}', '{"state":{"overspeed_kmh":1e999}}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                intelligence_options(raw)


@unittest.skipUnless(importlib.util.find_spec("confluent_kafka"), "Install condense/requirements.txt for worker tests")
class WorkerDeliveryTests(unittest.TestCase):
    def run_delivery(self, failed_topic=None):
        from condense import worker

        order = []
        hooks = {}

        class Message:
            def value(self):
                return json.dumps(SOURCE).encode()

            def error(self):
                return None

        class Partition:
            error = None

        class Consumer:
            def __init__(self, _settings):
                self.message = Message()

            def subscribe(self, topics):
                order.append(("subscribe", topics[0]))

            def poll(self, _timeout):
                if self.message:
                    message, self.message = self.message, None
                    return message
                hooks[signal.SIGTERM](None, None)

            def commit(self, **_options):
                order.append(("commit", None))
                return [Partition()]

            def close(self):
                order.append(("close", None))

        class Producer:
            def __init__(self, _settings):
                self.pending = None

            def produce(self, topic, **options):
                self.pending = topic, options["on_delivery"]

            def flush(self, _timeout):
                topic, callback = self.pending
                order.append(("flush", topic))
                if topic == failed_topic:
                    return 1
                callback(None, None)
                return 0

        env = {
            "KAFKA_INPUT_TOPIC": "source", "KAFKA_OUTPUT_TOPIC": "out", "KAFKA_QUALITY_TOPIC": "quality",
            "KAFKA_EVENT_TOPIC": "events", "KAFKA_BROKERS": "test.invalid:9093", "KAFKA_SASL_MECHANISM": "PLAIN",
            "KAFKA_USERNAME": "test-user", "KAFKA_PASSWORD": "test-password", "KAFKA_GROUP_ID": "test-group",
            "FLEET_INTELLIGENCE_ENABLED": "1", "FLEET_INTELLIGENCE_CLOCK": "event",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(worker, "Consumer", Consumer), \
                patch.object(worker, "Producer", Producer), patch.object(worker.signal, "signal", hooks.__setitem__):
            if failed_topic:
                with self.assertRaises(worker.WorkerError):
                    worker.run()
            else:
                worker.run()
        return order

    def test_worker_acknowledges_every_destination_before_committing(self):
        self.assertEqual(self.run_delivery(), [
            ("subscribe", "source"), ("flush", "out"), ("flush", "quality"),
            ("flush", "events"), ("commit", None), ("close", None),
        ])

    def test_delivery_failure_leaves_offset_uncommitted(self):
        self.assertEqual(self.run_delivery("quality"), [
            ("subscribe", "source"), ("flush", "out"), ("flush", "quality"), ("close", None),
        ])


if __name__ == "__main__":
    unittest.main()
