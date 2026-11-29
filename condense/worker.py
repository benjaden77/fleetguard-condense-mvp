"""Normalize sandbox Kafka telemetry and publish it for FleetGuard consumers."""

import json
import os
import re
import signal
import sys
from time import monotonic, time

from confluent_kafka import Consumer, KafkaError, KafkaException, Producer

from condense.planning_stream import PlanningStream
from condense.routing import Destinations, invalid_route, telemetry_routes, timer_route
from fleetguard.intelligence import FleetIntelligence
from fleetguard.kafka_security import kafka_connection_settings
from fleetguard.planning import PlanningError, RemotePlanning, planning_from_env
from fleetguard.settings import intelligence_options
from fleetguard.simulation_runtime import simulation_planner, simulation_run_id, simulation_scenario
from fleetguard.telemetry import iso_timestamp, normalize_event


class WorkerError(Exception):
    """An error with a message that is safe to print in the runtime logs."""


def required(name):
    value = os.environ.get(name)
    if not value or not value.strip():
        raise WorkerError(f"Missing environment variable {name}.")
    return value


def kafka_topic(name, *, optional=False):
    if optional and not os.environ.get(name, "").strip():
        return None
    topic = required(name).strip()
    if topic in {".", ".."} or not re.fullmatch(r"[a-zA-Z0-9._-]{1,249}", topic):
        raise WorkerError(f"Invalid Kafka topic in {name}.")
    return topic


def kafka_settings():
    try:
        settings = kafka_connection_settings(os.environ, required)
    except ValueError as error:
        raise WorkerError(str(error)) from None
    return {
        **settings,
        "client.id": "fleetguard-telemetry",
        "allow.auto.create.topics": False,
        "socket.timeout.ms": 10000,
        "log_level": 0,
    }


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
    destinations = Destinations(
        telemetry=kafka_topic("KAFKA_OUTPUT_TOPIC"),
        events=kafka_topic("KAFKA_EVENT_TOPIC", optional=True),
        quality=kafka_topic("KAFKA_QUALITY_TOPIC", optional=True),
        rejected=kafka_topic("KAFKA_REJECTED_TOPIC", optional=True),
    )
    business_topic = kafka_topic("KAFKA_OPTIMIZATION_EVENT_TOPIC", optional=True)
    optimization_topic = kafka_topic("KAFKA_OPTIMIZATION_RESULT_TOPIC", optional=True)
    if bool(business_topic) != bool(optimization_topic):
        raise WorkerError("Set both optimization input and result topics.")
    stream = None
    simulation_mode = os.environ.get("FLEET_OPTIMIZATION_MODE", "").strip() == "simulation"
    run_id = None
    if simulation_mode and not business_topic:
        raise WorkerError("Simulation requires both optimization Kafka topics.")
    if business_topic:
        try:
            if simulation_mode:
                run_id = simulation_run_id(required("FLEET_SIMULATION_RUN_ID").strip())
                planner = simulation_planner(simulation_scenario(os.environ), os.environ,
                                             os.environ.get("FLEET_OPTIMIZATION_STATE_PATH"))
            else:
                planner = planning_from_env()
            if planner is None or isinstance(planner, RemotePlanning):
                raise PlanningError("Worker optimization mode must be demo or live.")
            stream = PlanningStream(planner, optimization_topic, run_id=run_id)
        except (PlanningError, OSError, ValueError) as error:
            raise WorkerError(str(error)) from None

    topics = [topic for topic in (source, destinations.telemetry, destinations.events,
                                  destinations.quality, destinations.rejected, business_topic, optimization_topic)
              if topic is not None]
    if len(topics) != len(set(topics)):
        raise WorkerError("Kafka input and each output topic must be distinct.")
    offset_reset = os.environ.get("KAFKA_OFFSET_RESET", "latest").strip().lower()
    if offset_reset not in {"earliest", "latest"}:
        raise WorkerError("KAFKA_OFFSET_RESET must be earliest or latest.")

    intelligence_flag = os.environ.get("FLEET_INTELLIGENCE_ENABLED", "0").strip()
    if intelligence_flag not in {"0", "1"}:
        raise WorkerError("FLEET_INTELLIGENCE_ENABLED must be 0 or 1.")
    intelligence = None
    if intelligence_flag == "1" or stream is not None:
        try:
            intelligence = FleetIntelligence(**intelligence_options(os.environ.get("FLEET_INTELLIGENCE_CONFIG_JSON")))
        except ValueError as error:
            raise WorkerError(str(error)) from None
    elif destinations.events is not None or destinations.quality is not None:
        raise WorkerError("Kafka events and quality topics require FLEET_INTELLIGENCE_ENABLED=1.")
    clock = "event" if run_id else os.environ.get("FLEET_INTELLIGENCE_CLOCK", "wall").strip().lower()
    if clock not in {"wall", "event"}:
        raise WorkerError("FLEET_INTELLIGENCE_CLOCK must be wall or event.")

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
        consumer.subscribe([source, business_topic] if business_topic else [source])
        print("FleetGuard transform subscribed; waiting for telemetry.", flush=True)

        routed = 0
        skipped = 0
        last_tick = monotonic()
        while not stopping:
            message = consumer.poll(1.0)
            if stopping:
                break
            tick_at = monotonic()
            if intelligence is not None and clock == "wall" and tick_at - last_tick >= 1:
                last_tick = tick_at
                for event in intelligence.tick(time()):
                    for route in timer_route(event, destinations):
                        publish_event(producer, *route)
            if message is None:
                continue
            if message.error() is not None:
                raise KafkaException(message.error())

            if business_topic and message.topic() == business_topic:
                try:
                    routes = (stream.business(message.value()),)
                    event = True
                except PlanningError:
                    routes = invalid_route(destinations, message.topic(), message.partition(), message.offset())
                    event = None
            else:
                event = telemetry_from(message.value())
                if event is None or (run_id and event.get("runId") != run_id):
                    event = None
                    routes = invalid_route(destinations, message.topic(), message.partition(), message.offset())
                else:
                    if run_id:
                        event["receivedAt"] = iso_timestamp(time())
                    def observe(telemetry, quality):
                        return stream.observe(telemetry, quality, tick_at)
                    routes = telemetry_routes(event, destinations, intelligence, observe=observe if stream else None)
            for route in routes:
                publish_event(producer, *route)

            # Every configured destination must acknowledge delivery before offset commit.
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
