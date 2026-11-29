"""Verify FleetGuard v3.2 over local Kafka protocol and actual dashboard HTTP."""

import argparse
import json
import os
import signal
import sys
from collections import defaultdict, deque
from contextlib import ExitStack, closing, redirect_stdout
from http.client import HTTPConnection
from importlib.metadata import version
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from scripts.verify_optimization_stream import (
    _broker_address, _check_failures, _group_config, _http_json, _publish, _thread, _verify_offsets, _wait,
)


_RAW = "verify-simulation-raw"
_NORMALIZED = "verify-simulation-normalized"
_BUSINESS = "verify-simulation-business"
_RESULT = "verify-simulation-plans"
_WORKER = "verify-simulation-transform"
_SIMULATOR = "verify-simulation-driver"
_DASHBOARD = "verify-simulation-dashboard"
_RUN = "verify-local-v32"


class WireTrace:
    def __init__(self, reader):
        self.reader = reader
        self.observations = defaultdict(lambda: deque(maxlen=4096))

    def match(self, topic, predicate):
        self.poll()
        return next((item for item in self.observations[topic] if predicate(item[1])), None)

    def poll(self):
        for message in self.reader.consume(num_messages=256, timeout=0.10):
            if error := message.error():
                raise RuntimeError(f"Kafka trace read failed ({error.name()}).")
            value = json.loads(message.value())
            if not isinstance(value, dict):
                raise RuntimeError("The verification topic received a non-object payload.")
            self.observations[message.topic()].append((message, value))


def _authorized_simulation(port, token):
    with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as connection:
        connection.request("GET", "/api/simulation", headers={"Authorization": f"Bearer {token}"})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Dashboard simulation request failed ({response.status}).")
        return json.loads(response.read())


def _environment(scratch):
    return {
        "KAFKA_INPUT_TOPIC": _RAW, "KAFKA_SIMULATION_TELEMETRY_TOPIC": _RAW, "KAFKA_OUTPUT_TOPIC": _NORMALIZED,
        "KAFKA_OPTIMIZATION_EVENT_TOPIC": _BUSINESS, "KAFKA_OPTIMIZATION_RESULT_TOPIC": _RESULT,
        "KAFKA_GROUP_ID": _WORKER, "KAFKA_SIMULATION_GROUP_ID": _SIMULATOR, "KAFKA_OFFSET_RESET": "earliest",
        "KAFKA_EVENT_TOPIC": "", "KAFKA_QUALITY_TOPIC": "", "KAFKA_REJECTED_TOPIC": "",
        "FLEET_INTELLIGENCE_ENABLED": "1", "FLEET_INTELLIGENCE_CONFIG_JSON": "",
        "FLEET_OPTIMIZATION_MODE": "simulation", "FLEET_SIMULATION_RUN_ID": _RUN,
        "FLEET_SIMULATION_SPEED": "60", "FLEET_SIMULATION_STATE_DIR": scratch,
        "FLEET_OPTIMIZATION_STATE_PATH": str(Path(scratch) / "planner.json"),
        "FLEET_ROUTE_PROVIDER": "offline", "FLEET_OPTIMIZATION_SCENARIO_JSON": "",
        "FLEET_OPTIMIZATION_SCENARIO": "", "FLEET_SIMULATION_START": "2026-11-29T02:00:00Z",
    }


def verify(timeout=45):
    from confluent_kafka import Consumer, OFFSET_BEGINNING, Producer, TopicPartition, libversion

    from cloud import dashboard
    from condense import worker
    from condense.simulator import worker as simulator
    from fleetguard.planning import RemotePlanning
    from server import FleetServer

    start = monotonic()
    deadline = start + timeout
    failures = deque()
    producer = Producer({"test.mock.num.brokers": 1, "message.timeout.ms": 5000, "log_level": 0})
    address = _broker_address(producer)
    topics = {}
    for topic in (_RAW, _NORMALIZED, _BUSINESS, _RESULT):
        info = producer.list_topics(topic=topic, timeout=4).topics.get(topic)
        if info is None or info.error is not None or not info.partitions:
            raise RuntimeError(f"The embedded broker did not create {topic}.")
        topics[topic] = info

    ingest_token = token_hex(32)
    planning_token = token_hex(32)
    with TemporaryDirectory(prefix="fleetguard-wire-v32-") as scratch, ExitStack() as stack:
        server = stack.enter_context(FleetServer(
            mode="live", log_dir=Path(scratch) / "logs", refresh_ms=200,
            ingest_token=ingest_token, planning=RemotePlanning(run_id=_RUN, state_path=Path(scratch) / "projection.json"),
            planning_token=planning_token, simulation_run=_RUN,
        ))
        http = _thread("fleet-http", lambda: server.serve_forever(poll_interval=0.05), failures)
        stack.callback(http.join, 4)
        stack.callback(server.shutdown)
        backend = f"http://127.0.0.1:{server.server_port}"
        stack.enter_context(patch.dict(os.environ, _environment(scratch)))
        kafka_settings = {
            "bootstrap.servers": address, "security.protocol": "PLAINTEXT",
            "allow.auto.create.topics": False, "log_level": 0,
        }
        callbacks = {}
        for role, module in (("transform", worker), ("simulator", simulator)):
            hooks = callbacks.setdefault(role, {})
            stack.enter_context(patch.object(module, "kafka_settings", return_value=kafka_settings))
            stack.enter_context(patch.object(module, "signal", SimpleNamespace(
                SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT, signal=hooks.__setitem__,
            )))
        dashboard_stop = Event()
        stack.enter_context(patch.object(dashboard, "STOP", dashboard_stop))
        dashboard_required = dashboard.required
        stack.enter_context(patch.object(dashboard, "required", side_effect=lambda name: (
            _NORMALIZED if name == "KAFKA_INPUT_TOPIC" else dashboard_required(name)
        )))
        stack.enter_context(patch.object(dashboard, "INGEST_URL", backend + "/api/telemetry"))
        stack.enter_context(patch.object(dashboard, "OPTIMIZATION_INGEST_URL", backend + "/api/optimization/result"))

        reader = Consumer(_group_config(address, "verify-v32-inspector"))
        stack.callback(reader.close)
        reader.assign([
            TopicPartition(topic, partition, OFFSET_BEGINNING)
            for topic, info in topics.items() for partition in info.partitions
        ])
        trace = WireTrace(reader)
        client = Consumer(_group_config(address, _DASHBOARD))

        def serve_cloud():
            try:
                dashboard.consume(client, SimpleNamespace(poll=lambda: None if http.is_alive() else 1), ingest_token)
            finally:
                client.close()

        services = [
            _thread("transform", worker.run, failures),
            _thread("dashboard", serve_cloud, failures),
            _thread("simulator", simulator.run, failures),
        ]

        def stop_threads():
            dashboard_stop.set()
            for hooks in callbacks.values():
                if signal.SIGTERM in hooks:
                    hooks[signal.SIGTERM](signal.SIGTERM, None)
            for handle in services:
                handle.join(7)
                if handle.is_alive():
                    raise RuntimeError(f"Could not stop {handle.name}.")
            _check_failures(failures)

        stack.callback(stop_threads)

        def expect(topic, match, label):
            return _wait(lambda: trace.match(topic, match), label, deadline, failures)

        plan_message, plan = expect(
            _RESULT, lambda row: row.get("runId") == _RUN and row.get("snapshot", {}).get("plan", {}).get("feasible"),
            "initial executable plan",
        )
        revision = plan["revision"]
        assignment = min(plan["snapshot"]["plan"]["plans"], key=lambda row: row["inboundDepartAt"])
        inbound = assignment["inboundVehicleId"]
        shipment = assignment["shipmentId"]
        raw_message, raw = expect(
            _RAW, lambda row: row.get("runId") == _RUN and row.get("asset_id") == inbound and row.get("sequence") == 0,
            "parked bootstrap telemetry",
        )
        _, normalized = expect(
            _NORMALIZED, lambda row: row.get("eventId") == raw["eventId"],
            "normalization of the exact simulator event",
        )
        if (normalized["runId"], normalized["simulationTime"], normalized["vehicleId"]) != (_RUN, raw["timestamp"], inbound):
            raise RuntimeError("Normalization changed a simulator event identity or clock.")

        _, ack = expect(
            _BUSINESS,
            lambda row: row.get("type") == "plan_ack" and row.get("runId") == _RUN and row.get("revision") == revision
            and row.get("accepted") is True,
            "simulator acknowledgement",
        )
        milestone_message, milestone = expect(
            _BUSINESS,
            lambda row: row.get("type") == "execution_progress" and row.get("shipmentId") == shipment
            and row.get("stage") == "inbound_departed",
            "verified physical progress",
        )
        moving_message, moving = expect(
            _NORMALIZED, lambda row: row.get("vehicleId") == inbound and row.get("acceptedPlanRevision") == revision
            and (row.get("speedKmh") or 0) > 0 and row.get("currentOrder") == shipment
            and row.get("routeId") == assignment["inboundRouteId"] and row.get("routeProgressPct", 0) > 0,
            "moving vehicle with its accepted plan and actual cargo",
        )
        if moving["odometerKm"] <= normalized["odometerKm"] or moving["fuelLevelPct"] >= normalized["fuelLevelPct"]:
            raise RuntimeError("The truck did not burn fuel and advance its odometer after accepting the plan.")

        def visible_initial():
            view = _authorized_simulation(server.server_port, planning_token)
            planning = view.get("planning", {})
            recorded = any(row["eventId"] == ack["eventId"] for row in planning.get("planAcknowledgements", ()))
            execution = planning.get("execution", {}).get(shipment, {}).get("milestones", {})
            vehicle = next((row for row in view.get("vehicles", ()) if row["vehicleId"] == inbound and row["speedKmh"] > 0), None)
            trace = [row for row in view.get("tracks", {}).get(inbound, ())
                     if row.get("currentOrder") == shipment and row.get("routeId") == assignment["inboundRouteId"]]
            return view if recorded and "inbound_departed" in execution and vehicle and len(trace) >= 2 else None

        before = _wait(visible_initial, "the accepted plan, milestone, and moving telemetry on dashboard HTTP", deadline, failures)
        outbound = assignment["outboundVehicleId"]
        if outbound == inbound or any(
            row["vehicleId"] == outbound and row.get("currentOrder") for row in before["vehicles"]
        ):
            raise RuntimeError("The low-fuel fixture requires a distinct and uncommitted outbound truck.")
        business = {
            "type": "vehicle_updated", "eventId": "verify.v32.low-fuel", "runId": _RUN,
            "vehicleId": outbound, "fuelPercent": 2, "submittedAtSimulation": before["simulationTime"],
        }
        _publish(producer, _BUSINESS, _RUN, {**business, "eventId": "verify.v32.invalid-shape", "vehicleId": []})
        _publish(producer, _BUSINESS, _RUN, business)
        _, revised = expect(
            _RESULT, lambda row: row.get("eventId") == business["eventId"] and row.get("revision", 0) > revision,
            "revised plan after low fuel",
        )
        revised_ack_message, revised_ack = expect(
            _BUSINESS, lambda row: row.get("type") == "plan_ack" and row.get("revision") == revised["revision"]
            and row.get("accepted") is True,
            "simulator acknowledgement of revised plan",
        )
        revised_result_message, _ = expect(
            _RESULT, lambda row: row.get("eventId") == revised_ack["eventId"],
            "planner publishes the revised acknowledgement",
        )

        def visible_revision():
            view = _authorized_simulation(server.server_port, planning_token)
            result = view.get("planning", {})
            vehicle = next((row for row in result.get("scenario", {}).get("vehicles", ())
                            if row["id"] == outbound), {})
            confirmed = any(row["eventId"] == revised_ack["eventId"] for row in result.get("planAcknowledgements", ()))
            return view if result.get("revision", 0) >= revised["revision"] and confirmed and vehicle.get("fuelPercent") == 2 else None

        view = _wait(visible_revision, "low fuel and revised-plan acknowledgement on dashboard HTTP", deadline, failures)
        _, fuel_observation = expect(
            _RAW, lambda row: row.get("asset_id") == outbound and row.get("fuel_level_pct") == 2 and row.get("sequence", 0) > 0,
            "durably applied low fuel on the next scheduled simulator observation",
        )
        conflicting_replay = _publish(producer, _BUSINESS, _RUN, {**business, "fuelPercent": 60})
        fleet = _http_json(server.server_port, "/api/fleet")
        if len(fleet["vehicles"]) != 5 or fleet.get("simulationTime") is None:
            raise RuntimeError("Dashboard HTTP did not expose the complete five-truck simulation fleet.")

        offsets = _verify_offsets(Consumer, TopicPartition, address, {
            _WORKER: (raw_message, milestone_message, revised_ack_message, conflicting_replay),
            _SIMULATOR: (plan_message, conflicting_replay),
            _DASHBOARD: (moving_message, revised_result_message),
        }, deadline, failures)
        return {
            "passed": True,
            "scope": "Local Kafka wire protocol with librdkafka's embedded mock broker and actual HTTP ingestion.",
            "confluentKafkaVersion": version("confluent-kafka"), "librdkafkaVersion": libversion()[0],
            "runId": _RUN, "fleetCount": len(fleet["vehicles"]),
            "firstPlan": {"revision": revision, "ackEventId": ack["eventId"], "status": plan["snapshot"]["plan"]["status"]},
            "execution": {"shipmentId": shipment, "vehicleId": inbound, "stage": milestone["stage"], "at": milestone["at"],
                          "movingSequence": moving["sequence"], "movingSpeedKmh": moving["speedKmh"]},
            "replanning": {"eventId": business["eventId"], "affectedTruckId": outbound, "fuelPercent": 2,
                           "revision": revised["revision"], "ackEventId": revised_ack["eventId"],
                           "status": view["planning"]["plan"]["status"],
                           "observedFuelSequence": fuel_observation["sequence"]},
            "invalidDisruptions": 2,
            "committedOffsets": offsets,
            "elapsedSeconds": round(monotonic() - start, 3),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=45, help="Overall verification deadline in seconds")
    options = parser.parse_args()
    if not 8 <= options.timeout <= 120:
        parser.error("timeout must be between 8 and 120 seconds")
    try:
        with redirect_stdout(sys.stderr):
            report = verify(options.timeout)
    except ImportError:
        print(json.dumps({"passed": False, "error": "Install the pinned dependency from condense/requirements.txt."}))
        return 1
    except (OSError, RuntimeError, ValueError) as error:
        print(json.dumps({"passed": False, "error": str(error)}))
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
