"""Coordinate the same planning and execution contracts used by the Kafka services."""

import os
from pathlib import Path
import re
from threading import RLock
from time import monotonic, time

from .intelligence import FleetIntelligence
from .planning import PlanningError, PlanningSession
from .planning_scenario import DEMO_START, demo_scenario, load_scenario, scenario_from_json
from .road_cost import route_provider_from_env
from .route_cache import CachedRouteProvider
from .telemetry import index_events, iso_timestamp, normalize_event, parse_timestamp


SIMULATION_PATH = "/api/simulation"
_RUN_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")
SPEEDS = (1, 5, 10, 30, 60)
OPERATOR_EVENTS = frozenset({
    "shipment_created", "shipment_updated", "shipment_cancelled", "site_configured",
    "vehicle_updated", "route_updated", "dock_updated", "inbound_eta_updated", "plan_locked",
})


def simulation_run_id(value):
    if not isinstance(value, str) or not _RUN_ID.fullmatch(value) or value in {".", ".."}:
        raise ValueError("Set a simulation run ID with 1 to 64 letters, numbers, dots, dashes, or underscores.")
    return value


def simulation_scenario(env):
    if inline := env.get("FLEET_OPTIMIZATION_SCENARIO_JSON"):
        scenario = scenario_from_json(inline)
    elif path := env.get("FLEET_OPTIMIZATION_SCENARIO"):
        scenario = load_scenario(path)
    else:
        start = env.get("FLEET_SIMULATION_START")
        scenario = demo_scenario(parse_timestamp(start) if start else DEMO_START)
        for order in scenario["shipments"]:
            order.pop("inboundVehicleId", None)
            order.pop("outboundVehicleId", None)
    return scenario


def simulation_planner(scenario, env, state_path=None):
    provider = route_provider_from_env(env)
    if provider.mode == "ors":
        provider = CachedRouteProvider(provider, version=env.get("FLEET_ROAD_DATA_VERSION", "ors-hosted"),
                                       path=env.get("FLEET_ROUTE_CACHE_PATH"))
    return PlanningSession(scenario, mode="simulation", state_path=state_path, provider=provider)


def plan_result(view, event_id, run_id=None):
    result = {"event_type": "optimization_result", "eventId": event_id, "snapshot": view}
    if run_id is not None:
        result.update(runId=run_id, revision=view["revision"])
    return result


def simulation_command(payload):
    if not isinstance(payload, dict):
        raise PlanningError("Send a JSON simulation command.")
    return payload.get("action")


def physical_disruption(event):
    return (
        event["type"] in ("vehicle_updated", "dock_updated", "inbound_eta_updated")
        or event["type"] == "route_updated" and "available" in event
    )


class SimulationLoop:
    """A local in-process loop for development and reproducible experiments."""

    def __init__(self, scenario, run_id, *, env=None, state_dir=None):
        from .simulation import SimulationEngine

        self.run_id = simulation_run_id(run_id)
        self._lock = RLock()
        self._intelligence = FleetIntelligence()
        self._events = []
        self._last_tick = monotonic()
        self._tick_credit = 0
        self.speed = 1
        self.paused = True
        directory = Path(state_dir) / run_id if state_dir else None
        self.planner = simulation_planner(scenario, env or {}, directory / "planner.json" if directory else None)
        execution_scenario = self.planner.view()["scenario"]
        self.engine = SimulationEngine(execution_scenario, run_id=run_id,
                                       state_path=directory / "execution.json" if directory else None)
        self._ack = None
        self._last_offered = None
        self._snapshot = None
        self._ingest(self.engine.samples())
        self._offer()

    @property
    def clock(self):
        state = self.engine.snapshot()
        value = state.get("clock", state.get("simulatedAt"))
        return parse_timestamp(value) if isinstance(value, str) else value

    def _ingest(self, samples):
        new = []
        changed = False
        for raw in samples:
            event = normalize_event({**raw, "receivedAt": iso_timestamp(time())})
            if event is None:
                raise ValueError("The simulator emitted invalid telemetry.")
            quality, _ = self._intelligence.observe(event)
            if quality["accepted"]:
                new.append(event)
            changed = self.planner.observe(event, quality) or changed
        if new:
            self._events.extend(new)
            self._snapshot = None
        if len(self._events) > 10_000:
            self._events = self._events[-8_000:]
        return changed

    def _offer(self, view=None):
        view = view if view is not None else self.planner.view()
        revision = view["revision"]
        if revision != self._last_offered:
            self._ack = self.engine.accept_plan(plan_result(view, f"{self.run_id}.plan.{revision}", self.run_id))
            self._last_offered = revision
            self.planner.apply(self._ack)

    def _step(self, seconds):
        outputs = self.engine.advance(seconds)
        view = None
        for event in sorted(outputs["events"], key=lambda row: (row["at"], row.get("sequence", 0))):
            view = self.planner.apply(event)
        changed = self._ingest(outputs["telemetry"])
        if self.planner.tick(self.clock) or changed:
            self._offer()
        elif view is not None:
            self._offer(view)

    def _advance(self, seconds):
        # Keep genuine sequential GPS samples even when the wall clock is accelerated.
        while seconds > 0:
            step = min(seconds, 10)
            self._step(step)
            seconds -= step

    def pump(self):
        with self._lock:
            now = monotonic()
            if not self.paused:
                self._tick_credit += min(2, now - self._last_tick) * self.speed
                elapsed = int(self._tick_credit)
                if elapsed >= 5:
                    elapsed = min(elapsed, 120)
                    self._advance(elapsed)
                    self._tick_credit -= elapsed
            self._last_tick = now

    def sync_event(self, event):
        if not isinstance(event, dict) or not isinstance(event.get("type"), str) or event["type"] not in OPERATOR_EVENTS:
            raise PlanningError("Send a supported simulation operator event.")
        with self._lock:
            journal = {**event, "runId": self.run_id}
            result = self.planner.apply(journal, observed_at=self.clock)
            if physical_disruption(journal):
                output = self.engine.inject(journal)
                if self._ingest(output["telemetry"]):
                    result = self.planner.view()
            self._offer(result)
            return result

    def command(self, payload):
        action = simulation_command(payload)
        with self._lock:
            if action == "event":
                self.sync_event(payload.get("event"))
            elif action == "advance":
                seconds = payload.get("seconds")
                if type(seconds) is not int or not 1 <= seconds <= 900:
                    raise PlanningError("Advance must be an integer from 1 to 900 seconds.")
                self._advance(seconds)
            elif action == "configure":
                speed = payload.get("speed", self.speed)
                paused = payload.get("paused", self.paused)
                if type(speed) is not int or speed not in SPEEDS or type(paused) is not bool:
                    raise PlanningError("Choose a supported speed and a Boolean pause status.")
                self.speed, self.paused = speed, paused
                self._last_tick, self._tick_credit = monotonic(), 0
            else:
                raise PlanningError("Unknown simulation action.")
            return self.view()

    def view(self):
        with self._lock:
            execution = self.engine.snapshot()
            return {
                **execution, "enabled": True, "canWrite": True, "canControlTime": True, "runId": self.run_id,
                "simulationTime": iso_timestamp(self.clock), "wallTime": iso_timestamp(time()),
                "speed": self.speed, "paused": self.paused, "planning": self.planner.view(),
                "execution": execution, "planAcknowledgement": self._ack,
            }

    def snapshot(self):
        """Implement the dashboard telemetry-source contract."""
        with self._lock:
            if self._snapshot is None:
                self._snapshot = {**index_events(self._events), "orderedEvents": tuple(self._events),
                                  "simulationTime": iso_timestamp(self.clock)}
            return self._snapshot


def simulation_from_env(env=None):
    env = os.environ if env is None else env
    if env.get("FLEET_SIMULATION", "").strip() != "1":
        return None
    return SimulationLoop(simulation_scenario(env), env.get("FLEET_SIMULATION_RUN_ID", "local-v32"),
                          env=env, state_dir=env.get("FLEET_SIMULATION_STATE_DIR"))
