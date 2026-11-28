"""Normalize sandbox Kafka telemetry and publish it for FleetGuard consumers."""

import base64
import json
import os
import re
import signal
import sys

from confluent_kafka import Consumer, KafkaError, KafkaException, Producer

from fleetguard.intelligence import FleetIntelligence
from fleetguard.telemetry import normalize_event


class WorkerError(Exception):
    """An error with a message that is safe to print in the runtime logs."""


def required(name):
    value = os.environ.get(name)
    if not value or not value.strip():
        raise WorkerError(f"Missing environment variable {name}.")
    return value


def kafka_topic(name):
    topic = required(name).strip()
    if topic in {".", ".."} or not re.fullmatch(r"[a-zA-Z0-9._-]{1,249}", topic):
        raise WorkerError(f"Invalid Kafka topic in {name}.")
    return topic


def kafka_settings():
    brokers = [broker.strip() for broker in required("KAFKA_BROKERS").split(",")]
    if not all(brokers):
        raise WorkerError("KAFKA_BROKERS must contain a comma-separated list of broker addresses.")
    mechanism = required("KAFKA_SASL_MECHANISM").strip().upper()
    if mechanism not in {"PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512"}:
        raise WorkerError("KAFKA_SASL_MECHANISM must be PLAIN, SCRAM-SHA-256, or SCRAM-SHA-512.")

    settings = {
        "bootstrap.servers": ",".join(brokers),
        "client.id": "fleetguard-telemetry",
        "security.protocol": "SASL_SSL",
        "enable.ssl.certificate.verification": True,
        "ssl.endpoint.identification.algorithm": "https",
        "sasl.mechanism": mechanism,
        "sasl.username": required("KAFKA_USERNAME"),
        "sasl.password": required("KAFKA_PASSWORD"),
        "allow.auto.create.topics": False,
        "socket.timeout.ms": 10000,
        "log_level": 0,
    }
    ca = os.environ.get("KAFKA_CA_BASE64")
    if ca:
        try:
            settings["ssl.ca.pem"] = base64.b64decode(ca.strip(), validate=True).decode("ascii")
        except ValueError:
            raise WorkerError("KAFKA_CA_BASE64 must contain a Base64-encoded PEM certificate.") from None
    return settings


def telemetry_from(payload):
    if payload is None:
        return None
    try:
        record = json.loads(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(record, dict) or record.get("event_type") != "fleet_telemetry":
        return None
    return normalize_event(record)


def publish_event(producer, topic, key, event):
    replies = []

    def acknowledge(error, _message):
        replies.append(error)

    producer.produce(
        topic,
        key=key,
        value=json.dumps(event, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii"),
        on_delivery=acknowledge,
    )
    if producer.flush(12) or not replies:
        raise WorkerError("Kafka did not acknowledge the output message before the delivery deadline.")
    if replies[0] is not None:
        raise KafkaException(replies[0])


def run():
    source = kafka_topic("KAFKA_INPUT_TOPIC")
    destination = kafka_topic("KAFKA_OUTPUT_TOPIC")
    if source == destination:
        raise WorkerError("Kafka input and output topics must be different.")
    offset_reset = os.environ.get("KAFKA_OFFSET_RESET", "latest").strip().lower()
    if offset_reset not in {"earliest", "latest"}:
        raise WorkerError("KAFKA_OFFSET_RESET must be earliest or latest.")

    intelligence_flag = os.environ.get("FLEET_INTELLIGENCE_ENABLED", "0").strip()
    if intelligence_flag not in {"0", "1"}:
        raise WorkerError("FLEET_INTELLIGENCE_ENABLED must be 0 or 1.")
    intelligence = FleetIntelligence() if intelligence_flag == "1" else None

    settings = kafka_settings()
    consumer = Consumer({
        **settings,
        "group.id": required("KAFKA_GROUP_ID").strip(),
        "enable.auto.commit": False,
        "enable.auto.offset.store": False,
        "auto.offset.reset": offset_reset,
    })
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    try:
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        producer = Producer({
            **settings,
            "enable.idempotence": True,
            "acks": "all",
            "message.timeout.ms": 10000,
        })
        consumer.subscribe([source])
        print("FleetGuard transform subscribed; waiting for telemetry.", flush=True)

        routed = 0
        skipped = 0
        while not stopping:
            message = consumer.poll(1.0)
            if message is None or stopping:
                continue
            if message.error() is not None:
                raise KafkaException(message.error())

            event = telemetry_from(message.value())
            if event is not None:
                try:
                    key = event["vehicleId"].encode("utf-8")
                except UnicodeEncodeError:
                    event = None
                else:
                    if intelligence is not None:
                        quality, events = intelligence.observe(event)
                        event["intelligence"] = {"quality": quality, "events": events}
                    publish_event(producer, destination, key, event)

            # Invalid events are deliberately discarded. A valid event advances
            # its offset only after the destination broker acknowledges it.
            committed = consumer.commit(message=message, asynchronous=False)
            if not committed:
                raise WorkerError("Kafka returned no acknowledgement for the input offset.")
            for partition in committed:
                if partition.error is not None:
                    raise KafkaException(partition.error)

            if event is None:
                skipped += 1
                if skipped == 1 or skipped % 100 == 0:
                    print(f"Skipped telemetry events: {skipped}", flush=True)
            else:
                routed += 1
                if routed == 1 or routed % 100 == 0:
                    print(f"Routed telemetry events: {routed}", flush=True)

        print(f"FleetGuard transform stopped. Routed: {routed}. Skipped: {skipped}.", flush=True)
    finally:
        consumer.close()


def main():
    try:
        run()
    except WorkerError as error:
        print(str(error), file=sys.stderr)
        return 1
    except KafkaException as error:
        detail = error.args[0] if error.args else None
        code = detail.name() if isinstance(detail, KafkaError) else "unknown"
        print(f"Kafka operation failed ({code}). Check broker connectivity and topic permissions.", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"FleetGuard transform stopped ({type(error).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
