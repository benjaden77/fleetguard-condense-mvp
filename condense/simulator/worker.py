"""Execute FleetGuard plans from Kafka and publish simulated fleet observations."""

import json
import os
from pathlib import Path
import signal
from time import monotonic, time

from confluent_kafka import Consumer, KafkaException, Producer

from condense.worker import kafka_settings, kafka_topic, required
from fleetguard.simulation import SimulationEngine, SimulationError
from fleetguard.simulation_runtime import SPEEDS, physical_disruption, simulation_run_id, simulation_scenario
from fleetguard.telemetry import iso_timestamp


def run():
    env = os.environ
    run_id = simulation_run_id(required("FLEET_SIMULATION_RUN_ID"))
    telemetry_topic = kafka_topic("KAFKA_SIMULATION_TELEMETRY_TOPIC")
    business_topic = kafka_topic("KAFKA_OPTIMIZATION_EVENT_TOPIC")
    results_topic = kafka_topic("KAFKA_OPTIMIZATION_RESULT_TOPIC")
    if len({telemetry_topic, business_topic, results_topic}) != 3:
        raise ValueError("Simulator topics must be distinct.")
    speed = int(env.get("FLEET_SIMULATION_SPEED", "1"))
    if speed not in SPEEDS:
        raise ValueError("Choose a simulation speed of 1, 5, 10, 30, or 60.")
    path = Path(env["FLEET_SIMULATION_STATE_DIR"]) / run_id / "execution.json" if env.get("FLEET_SIMULATION_STATE_DIR") else None
    engine = SimulationEngine(simulation_scenario(env), run_id=run_id, state_path=path, queue_outputs=True)
    settings = {**kafka_settings(), "client.id": "fleetguard-simulator"}
    producer = Producer({**settings, "enable.idempotence": True, "acks": "all", "message.timeout.ms": 10000})
    group = env.get("KAFKA_SIMULATION_GROUP_ID") or required("KAFKA_GROUP_ID")
    consumer = Consumer({**settings, "group.id": group, "enable.auto.commit": False,
                         "enable.auto.offset.store": False, "auto.offset.reset": "earliest"})
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def send(batch):
        # Feedback retains event time. Every published observation also carries the wall clock.
        records = [(business_topic, run_id, event) for event in batch.get("events", [])]
        records += [(telemetry_topic, raw["asset_id"], {**raw, "emittedAt": iso_timestamp(time())})
                    for raw in batch.get("telemetry", [])]
        deliveries = []
        for topic, key, row in records:
            payload = json.dumps(row, allow_nan=False, separators=(",", ":")).encode("utf-8")
            producer.produce(topic, key=key.encode(), value=payload, on_delivery=lambda error, _: deliveries.append(error))
        if producer.flush(12) or len(deliveries) != len(records) or any(deliveries):
            raise RuntimeError("Kafka did not acknowledge the simulator output batch.")

    def drain_outputs():
        pending = engine.pending_outputs()
        for batch in pending:
            send(batch)
        if pending:
            engine.clear_outputs()

    try:
        consumer.subscribe([results_topic, business_topic])
        print("FleetGuard simulator subscribed to planning results and business events.", flush=True)
        drain_outputs()
        next_initial = 0
        last_tick = monotonic()
        offered = engine.snapshot().get("revision")
        offered = offered if type(offered) is int else -1
        credit = 0
        while not stopping:
            message = consumer.poll(0.2)
            if message is not None:
                if message.error():
                    raise KafkaException(message.error())
                try:
                    packet = json.loads(message.value() or b"null")
                except (ValueError, TypeError, RecursionError):
                    packet = None
                if isinstance(packet, dict) and packet.get("runId") == run_id:
                    if message.topic() == results_topic and packet.get("event_type") == "optimization_result":
                        revision = packet.get("revision")
                        if type(revision) is int and revision > offered:
                            acknowledgment = engine.accept_plan(packet)
                            if acknowledgment["accepted"]:
                                offered = revision
                            drain_outputs()
                    elif message.topic() == business_topic and isinstance(packet.get("type"), str) and physical_disruption(packet):
                        packet.pop("submittedAtSimulation", None)
                        try:
                            engine.inject(packet)
                        except SimulationError:
                            print("Skipped an invalid simulator disruption.", flush=True)
                        # The next tick carries the durable change with its own simulation timestamp.
                committed = consumer.commit(message=message, asynchronous=False)
                if not committed or any(partition.error for partition in committed):
                    raise RuntimeError("Simulator could not commit the processed input offset.")
            now = monotonic()
            if offered < 0:
                if now >= next_initial:
                    send({"telemetry": engine.samples()})
                    next_initial = now + 5
            else:
                credit = min(120, credit + min(2, now - last_tick) * speed)
                for _ in range(min(3, int(credit // 5))):
                    if stopping:
                        break
                    engine.advance(5)
                    drain_outputs()
                    credit -= 5
            last_tick = now
    finally:
        consumer.close()


if __name__ == "__main__":
    run()
