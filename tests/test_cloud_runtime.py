"""Regression checks for mounted dashboard assets and shared Kafka settings."""

import base64
import json
import os
import unittest
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

import cloud_view
from fleetguard.kafka_security import kafka_connection_settings
from fleetguard.public_mount import mounted_target, public_asset, public_base_path
from server import FleetServer

try:
    from cloud import dashboard
    from condense import worker
except ImportError:
    dashboard = worker = None


@contextmanager
def _serve(server):
    with server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(2)


def _request(port, method, path, body=None, headers=None):
    with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as client:
        client.request(method, path, body, headers or {})
        response = client.getresponse()
        return response.status, dict(response.getheaders()), response.read()


class MountedDashboardTests(unittest.TestCase):
    def test_mounted_prefix_requires_literal_safe_url_segments(self):
        self.assertEqual(public_base_path("/"), "")
        self.assertEqual(public_base_path("/apps/demo-1/"), "/apps/demo-1")
        for value in ("fleet", "//fleet", "/fleet//stage", "/fleet/..", "/fleet/%2e", "/fleet?secret=x"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                public_base_path(value)
        target, redirect = mounted_target("/apps/demo-1/api/fleet?refresh=1", "/apps/demo-1")
        self.assertEqual((target.path, target.query, redirect), ("/api/fleet", "refresh=1", None))
        with self.assertRaises(ValueError):
            mounted_target("https://example.test/app.js", "/apps/demo-1")

    def test_public_assets_cannot_escape_the_dashboard_directory(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "public"
            root.mkdir()
            (root.parent / "private.txt").write_text("private", encoding="utf-8")
            with self.assertRaises(PermissionError):
                public_asset(root, "/%2e%2e/private.txt", "/preview")
            self.assertIsNone(public_asset(root, "/invalid.css", "/preview"))

    def test_local_viewer_serves_mounted_and_stripped_asset_paths(self):
        gateway = ThreadingHTTPServer(("127.0.0.1", 0), cloud_view.FleetGuardHandler)
        gateway.public_base_path = "/apps/demo-1"
        with _serve(gateway) as port:
            status, headers, _ = _request(port, "GET", "/apps/demo-1?open=1")
            self.assertEqual((status, headers["Location"]), (308, "/apps/demo-1/?open=1"))
            for path in ("/apps/demo-1/", "/apps/demo-1/index.html", "/"):
                status, headers, body = _request(port, "GET", path)
                self.assertEqual(status, 200)
                self.assertIn(b'<base href="/apps/demo-1/">', body)
                self.assertIn("text/html", headers["Content-Type"])
            self.assertEqual(_request(port, "GET", "/apps/demo-1/styles.css")[1]["Content-Type"], "text/css; charset=utf-8")
            status, headers, body = _request(port, "HEAD", "/apps/demo-1/app.js")
            self.assertEqual((status, headers["Content-Type"], body), (200, "application/javascript; charset=utf-8", b""))
            blocked = _request(port, "POST", "/apps/demo-1/api/telemetry", body="{}")
            self.assertEqual(blocked[0], 405)

    @unittest.skipUnless(dashboard is not None, "requires the pinned confluent-kafka dependency")
    def test_cloud_gateway_mount_keeps_dispatch_private_and_passes_public_reads(self):
        token = "test-mount-secret-0123456789"
        with TemporaryDirectory() as directory:
            backend = FleetServer(dispatch_path=Path(directory) / "dispatch.sqlite", dispatch_token=token)
            gateway = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.GatewayHandler)
            gateway.public_base_path = "/condense/fleet"
            with _serve(backend) as private_port, patch.object(
                dashboard, "BACKEND", f"http://127.0.0.1:{private_port}",
            ), _serve(gateway) as port:
                public = _request(port, "GET", "/condense/fleet/api/fleet")
                self.assertEqual(public[0], 200)
                self.assertTrue(json.loads(public[2])["vehicles"])

                guest = _request(port, "GET", "/condense/fleet/api/dispatch")
                self.assertEqual(guest[0], 200)
                self.assertTrue(json.loads(guest[2])["locked"])
                operator = _request(port, "GET", "/condense/fleet/api/dispatch", headers={"Authorization": f"Bearer {token}"})
                self.assertEqual(operator[0], 200)
                self.assertFalse(json.loads(operator[2])["locked"])

                worker_result = _request(port, "POST", "/condense/fleet/api/optimization/result", body="{}")
                telemetry = _request(port, "POST", "/condense/fleet/api/telemetry", body="{}")
                self.assertEqual((worker_result[0], telemetry[0]), (405, 405))
                self.assertIn(b'<base href="/condense/fleet/">', _request(port, "GET", "/")[2])


class KafkaConnectionTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            "KAFKA_BROKERS": "broker-one:9092, broker-two:9092",
            "KAFKA_USERNAME": "fixture-user",
            "KAFKA_PASSWORD": "fixture-password",
            "KAFKA_GROUP_ID": "fixture-group",
            "KAFKA_SASL_MECHANISM": "PLAIN",
        }

    def test_tls_is_default_and_remains_verified(self):
        self.env["KAFKA_CA_BASE64"] = base64.b64encode(b"fixture CA").decode("ascii")
        settings = kafka_connection_settings(self.env, self.env.__getitem__)
        self.assertEqual(settings["security.protocol"], "SASL_SSL")
        self.assertEqual(settings["bootstrap.servers"], "broker-one:9092,broker-two:9092")
        self.assertTrue(settings["enable.ssl.certificate.verification"])
        self.assertEqual(settings["ssl.endpoint.identification.algorithm"], "https")
        self.assertEqual(settings["ssl.ca.pem"], "fixture CA")

    def test_plain_auth_requires_tls_and_scram_remains_available(self):
        self.env["KAFKA_SECURITY_PROTOCOL"] = "sasl_plaintext"
        with self.assertRaisesRegex(ValueError, "requires TLS"):
            kafka_connection_settings(self.env, self.env.__getitem__)
        for mechanism in ("scram-sha-256", "scram-sha-512"):
            self.env["KAFKA_SASL_MECHANISM"] = mechanism
            settings = kafka_connection_settings(self.env, self.env.__getitem__)
            self.assertEqual(settings["security.protocol"], "SASL_PLAINTEXT")
            self.assertEqual(settings["sasl.mechanism"], mechanism.upper())
            self.assertNotIn("ssl.endpoint.identification.algorithm", settings)
        self.env["KAFKA_SECURITY_PROTOCOL"] = "PLAINTEXT"
        with self.assertRaisesRegex(ValueError, "KAFKA_SECURITY_PROTOCOL"):
            kafka_connection_settings(self.env, self.env.__getitem__)

    @unittest.skipUnless(worker is not None, "requires the pinned confluent-kafka dependency")
    def test_transform_and_dashboard_use_the_same_protocol_and_keep_manual_commits(self):
        self.env.update({"KAFKA_SECURITY_PROTOCOL": "sasl_plaintext", "KAFKA_SASL_MECHANISM": "scram-sha-512"})
        with patch.dict(os.environ, self.env, clear=True), patch.object(dashboard, "Consumer") as consumer:
            settings = worker.kafka_settings()
            dashboard.make_consumer()
        config = consumer.call_args.args[0]
        for key in ("bootstrap.servers", "security.protocol", "sasl.mechanism"):
            self.assertEqual(config[key], settings[key])
        self.assertFalse(config["enable.auto.commit"])
        self.assertFalse(config["enable.auto.offset.store"])
