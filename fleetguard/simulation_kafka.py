"""Publish authenticated, run-scoped simulation commands through Kafka."""

import json
import re

from .kafka_security import kafka_connection_settings
from .planning import PlanningError
from .simulation_runtime import OPERATOR_EVENTS, simulation_run_id


class SimulationPublisher:
    def __init__(self, env, run_id):
        from confluent_kafka import Producer

        self.run_id = simulation_run_id(run_id)
        self.topic = env.get("KAFKA_OPTIMIZATION_EVENT_TOPIC", "")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,249}", self.topic) or self.topic in (".", ".."):
            raise ValueError("Configure the simulation business event topic.")

        def required(name):
            value = env.get(name)
            if not value or not value.strip():
                raise ValueError(f"Missing {name}.")
            return value

        self.producer = Producer({
            **kafka_connection_settings(env, required),
            "enable.idempotence": True, "acks": "all", "message.timeout.ms": 5000,
        })

    def submit(self, event, simulated_at):
        if not isinstance(event, dict) or not isinstance(event.get("type"), str) or event["type"] not in OPERATOR_EVENTS:
            raise PlanningError("Send a supported simulation operator event.")
        event_id = event.get("eventId")
        if not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", event_id):
            raise PlanningError("Provide an event ID of up to 100 letters, numbers, or ._:-.")
        payload = json.dumps({**event, "runId": self.run_id, "submittedAtSimulation": simulated_at},
                             allow_nan=False, separators=(",", ":")).encode("utf-8")
        deliveries = []
        try:
            self.producer.produce(self.topic, key=self.run_id.encode(), value=payload,
                                  on_delivery=lambda error, _: deliveries.append(error))
            pending = self.producer.flush(6)
        except (RuntimeError, BufferError):
            raise PlanningError("Kafka did not confirm the business event.", 503) from None
        if pending or deliveries != [None]:
            raise PlanningError("Kafka did not confirm the business event.", 503)
        return {"accepted": True, "eventId": event_id}
