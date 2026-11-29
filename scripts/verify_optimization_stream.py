"""Verify FleetGuard over loopback using librdkafka's embedded mock Kafka broker."""

import argparse
import json
import os
import signal
import sys
from collections import deque
from contextlib import ExitStack, closing, redirect_stdout
from http.client import HTTPConnection
from importlib.metadata import version as installed_version
from ipaddress import ip_address
from secrets import token_hex
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch


_RAW = "verify-raw-telemetry"
_NORMALIZED = "verify-normalized-telemetry"
_BUSINESS = "verify-business-events"
_RESULT = "verify-optimization-results"
_WORKER_GROUP = "verify-transform"
_DASHBOARD_GROUP = "verify-dashboard"


def _broker_address(producer):
    brokers = producer.list_topics(timeout=4).brokers
    broker, = brokers.values()
    address = ip_address(broker.host)
    if not address.is_loopback:
        raise RuntimeError("The embedded broker must listen on loopback.")
    return f"[{address}]:{broker.port}" if address.version == 6 else f"{address}:{broker.port}"


def _http_json(port, path):
    with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as connection:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Dashboard GET failed ({response.status}).")
        return json.loads(response.read())


def _thread(name, target, failures):
    def run():
        try:
            target()
        except Exception as error:
            failures.append((name, error))

    result = Thread(name=name, target=run, daemon=True)
    result.start()
    return result


def _check_failures(failures):
    if failures:
        role, error = failures[0]
        raise RuntimeError(f"{role} failed: {type(error).__name__}: {error}") from error


def _wait(predicate, label, deadline, failures):
    while monotonic() < deadline:
        _check_failures(failures)
        result = predicate()
        if result:
            return result
        sleep(0.08)
    _check_failures(failures)
    raise RuntimeError(f"Timed out waiting for {label}.")


def _publish(producer, topic, key, event):
    delivery = []
    producer.produce(
        topic, key=key, value=json.dumps(event, allow_nan=False).encode("utf-8"),
        on_delivery=lambda error, message: delivery.append((error, message)),
    )
    if producer.flush(6) or not delivery or delivery[0][0] is not None:
        raise RuntimeError(f"Embedded broker did not acknowledge {topic}.")
    return delivery[0][1]


def _group_config(address, group):
    return {
        "bootstrap.servers": address, "group.id": group, "security.protocol": "PLAINTEXT",
        "enable.auto.commit": False, "enable.auto.offset.store": False,
        "auto.offset.reset": "earliest", "allow.auto.create.topics": False, "log_level": 0,
    }


def _find_output(reader, topic, predicate):
    message = reader.poll(0.15)
    if message is None:
        return None
    if message.error() is not None:
        raise RuntimeError(f"Output read failed: {message.error().name()}.")
    if message.topic() == topic and predicate(json.loads(message.value())):
        return message
    return None


def _verify_offsets(Consumer, TopicPartition, address, expected, deadline, failures):
    with ExitStack() as stack:
        clients = {}
        for group in expected:
            client = Consumer(_group_config(address, group))
            clients[group] = client
            stack.callback(client.close)

        def confirmed():
            evidence = {}
            for group, values in expected.items():
                partitions = [TopicPartition(message.topic(), message.partition()) for message in values]
                offsets = {(row.topic, row.partition): row for row in clients[group].committed(partitions, timeout=2)}
                evidence[group] = {}
                for message in values:
                    topic, partition = message.topic(), message.partition()
                    saved = offsets.get((topic, partition))
                    if saved is None or saved.error is not None or saved.offset < message.offset() + 1:
                        return None
                    evidence[group][topic] = {"partition": partition, "nextOffset": saved.offset}
            return evidence

        return _wait(confirmed, "both consumers' broker-committed offsets", deadline, failures)


def verify(timeout=35):
    from confluent_kafka import Consumer, OFFSET_BEGINNING, Producer, TopicPartition, libversion

    from cloud import dashboard
    from condense import worker
    from fleetguard.planning import RemotePlanning
    from scripts.scenario_simulator import iter_events
    from server import FleetServer

    deadline = monotonic() + timeout
    failures = deque()
    producer = Producer({"test.mock.num.brokers": 1, "message.timeout.ms": 5000, "log_level": 0})
    address = _broker_address(producer)
    topics = {}
    for topic in (_RAW, _NORMALIZED, _BUSINESS, _RESULT):
        information = producer.list_topics(topic=topic, timeout=4).topics[topic]
        if information.error is not None or not information.partitions:
            raise RuntimeError(f"Embedded broker did not create {topic}.")
        topics[topic] = information

    sample = next(iter_events("low_fuel", stream="telemetry", samples=1))
    token = token_hex(32)
    with TemporaryDirectory(prefix="fleetguard-local-kafka-") as scratch, ExitStack() as stack:
        server = stack.enter_context(FleetServer(
            mode="live", log_dir=scratch, refresh_ms=200, ingest_token=token, planning=RemotePlanning(),
        ))
        server_thread = _thread("fleet-http", lambda: server.serve_forever(poll_interval=0.05), failures)
        stack.callback(server_thread.join, 5)
        stack.callback(server.shutdown)
        backend = f"http://127.0.0.1:{server.server_port}"

        env = {
            "KAFKA_INPUT_TOPIC": _RAW, "KAFKA_OUTPUT_TOPIC": _NORMALIZED,
            "KAFKA_OPTIMIZATION_EVENT_TOPIC": _BUSINESS, "KAFKA_OPTIMIZATION_RESULT_TOPIC": _RESULT,
            "KAFKA_GROUP_ID": _WORKER_GROUP, "KAFKA_OFFSET_RESET": "earliest",
            "KAFKA_EVENT_TOPIC": "", "KAFKA_QUALITY_TOPIC": "", "KAFKA_REJECTED_TOPIC": "",
            "FLEET_INTELLIGENCE_ENABLED": "1", "FLEET_INTELLIGENCE_CONFIG_JSON": "",
            "FLEET_INTELLIGENCE_CLOCK": "event", "FLEET_OPTIMIZATION_MODE": "demo",
            "FLEET_OPTIMIZATION_STATE_PATH": "", "FLEET_ROUTE_PROVIDER": "offline",
        }
        stack.enter_context(patch.dict(os.environ, env))
        stack.enter_context(patch.object(worker, "kafka_settings", return_value={
            "bootstrap.servers": address, "security.protocol": "PLAINTEXT",
            "allow.auto.create.topics": False, "log_level": 0,
        }))
        callbacks = {}
        stack.enter_context(patch.object(worker, "signal", SimpleNamespace(
            SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT, signal=callbacks.__setitem__,
        )))
        dashboard_stop = Event()
        stack.enter_context(patch.object(dashboard, "STOP", dashboard_stop))
        original_required = dashboard.required
        stack.enter_context(patch.object(dashboard, "required", side_effect=lambda name: (
            _NORMALIZED if name == "KAFKA_INPUT_TOPIC" else original_required(name)
        )))
        stack.enter_context(patch.object(dashboard, "INGEST_URL", backend + "/api/telemetry"))
        stack.enter_context(patch.object(dashboard, "OPTIMIZATION_INGEST_URL", backend + "/api/optimization/result"))

        output = Consumer(_group_config(address, "verify-output-inspector"))
        stack.callback(output.close)
        output.assign([
            TopicPartition(topic, partition, OFFSET_BEGINNING)
            for topic in (_NORMALIZED, _RESULT) for partition in topics[topic].partitions
        ])
        dashboard_client = Consumer(_group_config(address, _DASHBOARD_GROUP))

        def ingest_dashboard():
            try:
                dashboard.consume(dashboard_client, SimpleNamespace(
                    poll=lambda: None if server_thread.is_alive() else 1,
                ), token)
            finally:
                dashboard_client.close()

        worker_thread = _thread("transform", worker.run, failures)
        dashboard_thread = _thread("cloud-consumer", ingest_dashboard, failures)

        def stop_threads():
            dashboard_stop.set()
            if signal.SIGTERM in callbacks:
                callbacks[signal.SIGTERM](signal.SIGTERM, None)
            for handle in (worker_thread, dashboard_thread):
                handle.join(7)
                if handle.is_alive():
                    raise RuntimeError(f"Failed to stop {handle.name}.")
            _check_failures(failures)

        stack.callback(stop_threads)
        _wait(lambda: signal.SIGTERM in callbacks, "transform signal registration", deadline, failures)

        raw_delivery = _publish(producer, _RAW, sample["asset_id"], sample)
        normalized = _wait(lambda: _find_output(
            output, _NORMALIZED,
            lambda item: item.get("vehicleId") == sample["asset_id"] and item.get("timestamp") == sample["timestamp"],
        ), "normalized telemetry on Kafka", deadline, failures)
        _wait(lambda: any(
            row["vehicleId"] == sample["asset_id"] for row in _http_json(server.server_port, "/api/fleet")["vehicles"]
        ), "telemetry on dashboard HTTP", deadline, failures)
        def initial_plan():
            payload = _http_json(server.server_port, "/api/optimization")
            return payload if payload.get("plan", {}).get("plans") else None

        before = _wait(initial_plan, "optimization result from telemetry on dashboard HTTP", deadline, failures)
        business = next(iter_events("low_fuel", stream="business"))
        business["vehicleId"] = before["plan"]["plans"][0]["outboundVehicleId"]
        business_delivery = _publish(producer, _BUSINESS, business["eventId"], business)
        output_result = _wait(lambda: _find_output(
            output, _RESULT, lambda item: item.get("eventId") == business["eventId"],
        ), "business-event result on Kafka", deadline, failures)

        def dashboard_plan():
            payload = _http_json(server.server_port, "/api/optimization")
            found = any(event.get("eventId") == business["eventId"] for event in payload.get("eventHistory", ()))
            if not found:
                return None
            truck = next(row for row in payload["scenario"]["vehicles"] if row["id"] == business["vehicleId"])
            if truck["fuelPercent"] != business["fuelPercent"]:
                raise RuntimeError("Business event result did not update the target truck.")
            if payload["revision"] <= before["revision"]:
                raise RuntimeError("The assigned truck's low fuel did not change the plan revision.")
            return payload

        snapshot = _wait(dashboard_plan, "business-event plan on dashboard HTTP", deadline, failures)
        offsets = _verify_offsets(Consumer, TopicPartition, address, {
            _WORKER_GROUP: (raw_delivery, business_delivery),
            _DASHBOARD_GROUP: (normalized, output_result),
        }, deadline, failures)

        return {
            "passed": True,
            "scope": "Local real Kafka protocol via the embedded librdkafka mock broker and actual HTTP dashboard ingestion. No hosted Kafka, TLS/SASL or Condense service was used.",
            "confluentKafkaVersion": installed_version("confluent-kafka"),
            "librdkafkaVersion": libversion()[0],
            "telemetry": {"vehicleId": sample["asset_id"], "timestamp": sample["timestamp"]},
            "business": {"eventId": business["eventId"], "type": business["type"],
                         "vehicleId": business["vehicleId"], "fuelPercent": business["fuelPercent"]},
            "dashboard": {"mode": snapshot["mode"], "previousRevision": before["revision"],
                          "revision": snapshot["revision"], "planStatus": snapshot["plan"]["status"]},
            "committedOffsets": offsets,
            "elapsedSeconds": round(timeout - (deadline - monotonic()), 3),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=35, help="Overall verification timeout in seconds")
    options = parser.parse_args()
    if not 5 <= options.timeout <= 120:
        parser.error("timeout must be between 5 and 120 seconds")
    try:
        with redirect_stdout(sys.stderr):
            result = verify(options.timeout)
    except ImportError:
        print(json.dumps({"passed": False, "error": "Install the pinned dependency from condense/requirements.txt."}))
        return 1
    except RuntimeError as error:
        print(json.dumps({"passed": False, "error": str(error)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
