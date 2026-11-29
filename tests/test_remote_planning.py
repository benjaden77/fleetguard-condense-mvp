import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fleetguard.planning import RemotePlanning, planning_from_env
from server import FleetServer, RequestError


T0 = "2026-11-29T02:00:00.000Z"
T1 = "2026-11-29T02:20:00.000Z"
T2 = "2026-11-29T03:30:00.000Z"
T3 = "2026-11-29T04:45:00.000Z"
TOKEN = "remote-simulation-test-token"


def packet(run_id, revision, stamp=T0, *, stage="loading"):
    return {
        "event_type": "optimization_result", "runId": run_id, "revision": revision,
        "snapshot": {
            "generatedAt": stamp, "revision": revision, "plan": {"feasible": True, "plans": []},
            "scenario": {"routes": []}, "execution": {"ORDER": {"stage": stage}},
        },
    }


def sample(run_id, stamp, sequence):
    return {
        "vehicleId": "TRUCK_001", "timestamp": stamp, "runId": run_id, "simulationTime": stamp,
        "eventId": f"{run_id}-{sequence}", "sequence": sequence,
        "latitude": 11.9, "longitude": 75.5, "speedKmh": 0, "ignition": False,
    }


class RemotePlanningTests(unittest.TestCase):
    def test_scoped_snapshot_restores_and_accepts_ordered_feedback_at_same_revision(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "latest.json"
            env = {"FLEET_OPTIMIZATION_MODE": "remote", "FLEET_SIMULATION_RUN_ID": "run-1",
                   "FLEET_REMOTE_PLAN_STATE_PATH": str(path)}
            first = planning_from_env(env)
            self.assertTrue(first.view()["waiting"])
            self.assertTrue(first.accept(packet("run-1", 4, T1)))
            self.assertTrue(first.accept(packet("run-1", 4, T0, stage="outbound")))
            expected = first.view()
            self.assertEqual(expected["execution"]["ORDER"]["stage"], "outbound")
            self.assertFalse(first.accept(packet("run-1", 3, T3, stage="stale")))
            self.assertFalse(first.accept(packet("run-2", 20, T3, stage="different")))
            mismatched = packet("run-1", 20)
            mismatched["snapshot"]["runId"] = "run-2"
            self.assertFalse(first.accept(mismatched))
            self.assertEqual(first.view(), expected)
            self.assertEqual(planning_from_env(env).view(), expected)
            second = RemotePlanning(run_id="run-2", state_path=path)
            self.assertTrue(second.view()["waiting"])
            self.assertTrue(second.accept(packet("run-2", 1)))
            self.assertEqual({item.name for item in Path(folder).glob("*.json")}, {"latest.run-1.json", "latest.run-2.json"})
            self.assertEqual(planning_from_env(env).view(), expected)

    def test_legacy_unscoped_payload_does_not_need_a_run_or_revision(self):
        remote = RemotePlanning()
        snapshot = {"scenario": {}, "plan": {}}
        self.assertTrue(remote.accept({"event_type": "optimization_result", "snapshot": snapshot}))
        self.assertEqual(remote.view()["plan"], {})
        self.assertNotIn("runId", remote.view())

    def test_hosted_view_and_event_submission_use_latest_run_time_and_plan_fallback(self):
        class Publisher:
            def submit(self, event, simulated_at):
                return {"event": event, "submittedAtSimulation": simulated_at}

        payload = {"action": "event", "event": {"type": "vehicle_updated", "eventId": "event-1"}}
        remote = RemotePlanning(run_id="run-1")
        with TemporaryDirectory() as folder:
            with FleetServer(mode="logs", log_dir=folder, refresh_ms=0, planning=remote, planning_token=TOKEN,
                             simulation_run="run-1", simulation_publish=Publisher()) as app:
                self.assertIsNone(app.simulation_response(True)["simulationTime"])
                self.assertTrue(remote.accept(packet("run-1", 1, T0)))
                self.assertEqual(app.simulation_response(True)["simulationTime"], T0)
                path = Path(folder) / "run-1" / "fixture.ndjson"
                path.write_text("\n".join(json.dumps(item) for item in (
                    sample("run-1", T1, 1), sample("run-2", T1, 2), sample("run-2", T3, 3),
                )) + "\n", encoding="utf-8")
                self.assertEqual(app.simulation_response(True)["simulationTime"], T1)
                status, submitted = app.simulation_operation(payload)
                self.assertEqual(status, 202)
                self.assertEqual(submitted["submittedAtSimulation"], T1)
                self.assertTrue(remote.accept(packet("run-1", 2, T2)))
                self.assertEqual(app.simulation_response(True)["simulationTime"], T2)
                self.assertEqual(app.simulation_operation(payload)[1]["submittedAtSimulation"], T2)

    def test_hosted_ingestion_and_reader_share_run_directory(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with FleetServer(mode="live", log_dir=root, ingest_token=TOKEN, simulation_run="run-1") as server:
                self.assertEqual(server.ingest.directory, root / "run-1")
                status, _ = server.ingest.receive(sample("run-1", T1, 1))
                self.assertEqual(status, 202)
                self.assertEqual(server.source.snapshot()["tracks"]["TRUCK_001"][-1]["runId"], "run-1")
            with FleetServer(mode="live", log_dir=root, ingest_token=TOKEN) as server:
                self.assertEqual(server.ingest.directory, root)
                self.assertEqual(server.source.snapshot()["tracks"], {})
            for invalid in (".", "..", "run/2", "run\\2"):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    FleetServer(log_dir=root, simulation_run=invalid)

    def test_hosted_missing_timestamps_do_not_substitute_wall_clock(self):
        remote = RemotePlanning(run_id="run-1")
        result = packet("run-1", 1)
        del result["snapshot"]["generatedAt"]
        remote.accept(result)
        with TemporaryDirectory() as folder:
            with FleetServer(mode="logs", log_dir=folder, planning=remote, planning_token=TOKEN,
                             simulation_run="run-1", simulation_publish=object()) as app:
                self.assertIsNone(app.simulation_response(True)["simulationTime"])
                with self.assertRaises(RequestError) as error:
                    app.simulation_operation({"action": "event", "event": {}})
                self.assertEqual(error.exception.status, 409)
