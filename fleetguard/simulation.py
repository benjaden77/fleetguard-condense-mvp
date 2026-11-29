"""Execute FleetGuard plans against a deterministic synthetic truck fleet."""

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from math import atan2, cos, degrees, exp, radians, sin
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from uuid import uuid4

from .quality import distance_m
from .telemetry import iso_timestamp, parse_timestamp


_DRIVING = {"inbound_reposition", "inbound", "reposition", "outbound"}
_PHASES = ("inbound_reposition", "inbound", "unload", "reposition", "load", "outbound")
_STAGES = {
    "inbound_reposition": ("inbound_reposition_departed", "inbound_reposition_arrived"),
    "inbound": ("inbound_departed", "inbound_arrived"),
    "unload": ("unload_started", "cargo_ready"),
    "reposition": ("reposition_departed", "reposition_arrived"),
    "load": ("load_started", None),
    "outbound": ("outbound_departed", "delivered"),
}
_EPSILON = 1e-6
_TRACE_SIZE = 180
_RECENT_EVENTS = 120


class SimulationError(ValueError):
    """Invalid input or a persisted state belonging to another simulator run."""


def _number(value, label, low=0, high=1e12):
    if type(value) not in (int, float) or not low <= value <= high:
        raise SimulationError(f"{label} must be a finite number between {low} and {high}.")
    return float(value)


def _time(value):
    try:
        return parse_timestamp(value) if isinstance(value, str) else _number(value, "time", high=253402300799)
    except ValueError:
        raise SimulationError("Use an ISO 8601 timestamp with a time zone or Unix seconds.") from None


def _index(rows):
    if not isinstance(rows, list):
        raise SimulationError("Scenario entries must be lists.")
    if any(not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"] for row in rows):
        raise SimulationError("Scenario entries require an ID.")
    indexed = {row["id"]: row for row in rows}
    if len(indexed) != len(rows):
        raise SimulationError("Scenario IDs must be unique.")
    return indexed


def _digest(value):
    data = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(data.encode("ascii")).hexdigest()


def _available(truck, clock):
    return truck["available"] and truck["availableAt"] <= clock


def _spendable_fuel(truck):
    return max(0, truck["fuelLiters"] - truck["reserveLiters"])


def _position(point):
    return {"latitude": point[0], "longitude": point[1]}


def _heading(start, end):
    lat, next_lat = radians(start[0]), radians(end[0])
    delta_lon = radians(end[1] - start[1])
    angle = atan2(sin(delta_lon) * cos(next_lat), cos(lat) * sin(next_lat) - sin(lat) * cos(next_lat) * cos(delta_lon))
    return degrees(angle) % 360


def _route_geometry(route):
    coords = route.get("coordinates")
    if not isinstance(coords, list) or len(coords) < 2:
        raise SimulationError("Driving requires route geometry with at least two positions.")
    points = []
    for pair in coords:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise SimulationError("Route geometry must contain latitude and longitude pairs.")
        point = [_number(pair[0], "latitude", -90, 90), _number(pair[1], "longitude", -180, 180)]
        if not points or point != points[-1]:
            points.append(point)
    if len(points) < 2:
        raise SimulationError("Driving route positions must differ.")
    return points, [
        distance_m(_position(start), _position(end)) for start, end in zip(points, points[1:])
    ]


def _road_point(operation, fraction):
    path = operation["coordinates"]
    remaining = operation["distanceM"] * min(1, max(0, fraction))
    segments = operation["segments"]
    for index, length in enumerate(segments):
        if remaining <= length or index == len(segments) - 1:
            first, second = path[index:index + 2]
            ratio = min(1, remaining / length) if length else 0
            lon_delta = (second[1] - first[1] + 180) % 360 - 180
            lon = (first[1] + ratio * lon_delta + 180) % 360 - 180
            return first[0] + ratio * (second[0] - first[0]), lon, _heading(first, second)
        remaining -= length


class SimulationEngine:
    """Consume versioned plans and advance synthetic physical execution on demand."""

    def __init__(self, scenario, run_id=None, state_path=None, *, queue_outputs=False):
        self._lock = RLock()
        self._path = Path(state_path) if state_path else None
        self._queue_outputs = queue_outputs
        if self._path and self._path.is_file():
            self._state = json.loads(self._path.read_text(encoding="utf-8"))
            if self._state.get("schema") != 1 or (run_id is not None and self._state.get("runId") != run_id):
                raise SimulationError("The saved state belongs to a different simulator run or schema.")
            self._state.setdefault("blockedDocks", [])
            self._state.setdefault("outbox", [])
            for spec in scenario["vehicles"]:
                if spec["id"] in self._state["vehicles"]:
                    self._state["vehicles"][spec["id"]].setdefault("payloadKg", spec["payloadKg"])
            return

        sites = _index(scenario["sites"])
        clock = _time(scenario["now"])
        fleet = {}
        for ordinal, (identifier, spec) in enumerate(_index(scenario["vehicles"]).items(), 1):
            site = sites[spec["siteId"]]
            capacity = _number(spec["tankLiters"], "tankLiters", 1)
            fuel_pct = _number(spec["fuelPercent"], "fuelPercent", 0, 100)
            fleet[identifier] = {
                "id": identifier, "vehicleType": spec.get("vehicleType") or "heavy_vehicle",
                "vehicleName": spec.get("name") or identifier, "siteId": site["id"],
                "latitude": site["latitude"], "longitude": site["longitude"], "headingDeg": 0,
                "fuelLiters": capacity * fuel_pct / 100, "tankLiters": capacity,
                "reserveLiters": _number(spec.get("reserveLiters", 0), "reserveLiters", 0, capacity),
                "payloadKg": _number(spec["payloadKg"], "payloadKg", 1),
                "odometerKm": 100_000 + ordinal * 7000, "available": spec.get("available", True) is True,
                "availableAt": _time(spec.get("availableAt", clock)), "engineTempC": 33 + ordinal,
                "shipmentId": None, "loadKg": 0,
            }
        self._state = {
            "schema": 1, "runId": run_id or uuid4().hex, "clock": clock, "revision": None,
            "lastPlanAt": None, "planDigest": None, "lastAck": None, "sequence": 0,
            "vehicles": fleet, "orders": {
                row["id"]: self._new_order(row, clock) for row in _index(scenario["shipments"]).values()
            },
            "activities": {}, "dockTimes": {
                f"{hub['id']}:{dock['id']}": _time(dock.get("availableAt", clock))
                for hub in scenario["hubs"] for dock in hub["docks"]
            },
            "blockedRoutes": [], "blockedDocks": [], "receipts": {}, "events": [], "outbox": [],
            "tracks": {key: [] for key in fleet},
            "idleFuelLph": _number(scenario.get("policy", {}).get("idleFuelLph", 0.8), "idleFuelLph"),
        }
        self._save()

    @staticmethod
    def _new_order(order, clock):
        return {
            "id": order["id"], "shipmentId": order["id"], "stage": "awaiting_dispatch",
            "cargoKg": _number(order["cargoKg"], "cargoKg", 1),
            "originId": order["originId"], "hubId": order.get("hubId"), "destinationId": order["destinationId"],
            "vehicleId": None, "routeId": None, "updatedAt": iso_timestamp(clock),
            "cargoReadyAt": None, "deliveredAt": None,
        }

    def _save(self):
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self._path.parent, delete=False) as stream:
                temp = Path(stream.name)
                json.dump(self._state, stream, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(self._path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    @contextmanager
    def _transaction(self):
        with self._lock:
            previous = deepcopy(self._state)
            try:
                yield
                self._save()
            except Exception:
                self._state = previous
                raise

    def _id(self, *parts):
        return "sim." + _digest([self._state["runId"], *parts])[:32]

    def _ack(self, revision, status, reason, protected=()):
        stamp = iso_timestamp(self._state["clock"])
        ack = {
            "type": "plan_ack", "eventId": self._id("ack", revision, status, reason), "runId": self._state["runId"],
            "revision": revision, "at": stamp, "accepted": status in {"accepted", "duplicate"}, "status": status,
            "reason": reason, "protectedShipmentIds": sorted(protected),
        }
        self._state["lastAck"] = ack
        self._enqueue({"telemetry": [], "events": [ack]})
        return ack.copy()

    def _enqueue(self, output):
        if self._queue_outputs and (output["telemetry"] or output["events"]):
            self._state["outbox"].append(deepcopy(output))

    def pending_outputs(self):
        with self._lock:
            return deepcopy(self._state["outbox"])

    def clear_outputs(self):
        with self._transaction():
            self._state["outbox"].clear()

    @staticmethod
    def _activities(plan, order, routes, vehicles):
        result = {}
        phase_specs = (
            ("inbound_reposition", "inboundVehicleId", "inboundRepositionRouteId", "inboundRepositionDepartAt", "inboundOriginArriveAt"),
            ("inbound", "inboundVehicleId", "inboundRouteId", "inboundDepartAt", "hubArriveAt"),
            ("unload", "inboundVehicleId", "unloadDockId", "unloadStartAt", "cargoReadyAt"),
            ("reposition", "outboundVehicleId", "repositionRouteId", "repositionDepartAt", "outboundHubArriveAt"),
            ("load", "outboundVehicleId", "loadDockId", "loadStartAt", "loadEndAt"),
            ("outbound", "outboundVehicleId", "outboundRouteId", "outboundDepartAt", "arrivalAt"),
        )
        for phase, vehicle_key, resource_key, start_key, end_key in phase_specs:
            resource = plan.get(resource_key)
            if resource is None:
                if phase in {"load", "outbound"}:
                    raise SimulationError("A complete plan requires a loading dock and outbound route.")
                continue
            start, end = _time(plan.get(start_key)), _time(plan.get(end_key))
            if end <= start:
                raise SimulationError("An execution activity must end after it starts.")
            vehicle = plan.get(vehicle_key)
            if vehicle not in vehicles:
                raise SimulationError("The plan references a vehicle outside this simulation run.")
            operation_id = f"{order['id']}:{phase}"
            item = {
                "id": operation_id, "shipmentId": order["id"], "vehicleId": vehicle, "phase": phase,
                "startAt": start, "duration": end - start, "worked": 0, "startedAt": None, "endedAt": None,
                "pauseUntil": None,
            }
            if phase in _DRIVING:
                route = routes.get(resource)
                if route is None or route.get("hgvAllowed") is not True:
                    raise SimulationError("The plan requires an identified HGV route.")
                expected = {
                    "inbound_reposition": (None, order["originId"]),
                    "inbound": (order["originId"], order["hubId"]),
                    "reposition": (None, order["hubId"]),
                    "outbound": (order["hubId"], order["destinationId"]),
                }[phase]
                if any(site is not None and route[key] != site for key, site in zip(("fromId", "toId"), expected)):
                    raise SimulationError("The route endpoints conflict with the shipment's sites.")
                geometry, segments = _route_geometry(route)
                distance = sum(segments)
                speed_fraction = min(1, 3.6 * distance / (end - start) / 80)
                cargo = order["cargoKg"] if phase in {"inbound", "outbound"} else 0
                load_fraction = min(1, cargo / vehicles[vehicle]["payloadKg"])
                # Keep the planning estimate conservative. Speed and cargo determine the synthetic rate below that bound.
                fuel_factor = 0.8 + 0.1 * speed_fraction ** 2 + 0.1 * load_fraction
                item.update({
                    "routeId": resource, "fromId": route["fromId"], "toId": route["toId"],
                    "coordinates": geometry, "segments": segments, "distanceM": distance,
                    "fuelLiters": _number(route.get("fuelLiters"), "route fuelLiters") * fuel_factor,
                })
            else:
                if not any(
                    reservation.get("dockId") == resource and reservation.get("hubId") == order["hubId"]
                    and reservation.get("activity") == phase and _time(reservation.get("startAt")) == start
                    and _time(reservation.get("endAt")) == end
                    for reservation in plan.get("dockReservations", ())
                ):
                    raise SimulationError("A loading or unloading activity requires its dock reservation.")
                item.update({"dockId": resource, "fromId": order["hubId"], "toId": order["hubId"], "fuelLiters": 0})
            if not any(
                reservation.get("vehicleId") == vehicle and _time(reservation.get("startAt")) <= start
                and _time(reservation.get("endAt")) >= end
                for reservation in plan.get("vehicleReservations", ())
            ):
                raise SimulationError("An execution activity must be covered by a vehicle reservation.")
            result[operation_id] = item
        return result

    def accept_plan(self, envelope):
        if not isinstance(envelope, dict) or envelope.get("event_type") != "optimization_result":
            raise SimulationError("An optimization result envelope is required.")
        with self._transaction():
            state = self._state
            revision = envelope.get("revision")
            if envelope.get("runId") != state["runId"]:
                return self._ack(revision, "wrong_run", "The plan belongs to another simulation run.")
            if type(revision) is not int or revision < 0:
                raise SimulationError("Plan revision must be a nonnegative integer.")
            if state["revision"] is not None and revision < state["revision"]:
                return self._ack(revision, "stale", "A newer plan revision is already active.")

            snapshot = envelope.get("snapshot")
            if not isinstance(snapshot, dict) or snapshot.get("revision", revision) != revision:
                return self._ack(revision, "invalid", "The envelope and snapshot revisions must agree.")
            try:
                scenario, plan = snapshot["scenario"], snapshot["plan"]
                if type(plan["feasible"]) is not bool:
                    raise SimulationError("Plan feasibility must be a Boolean.")
                clock = _time(scenario["now"])
                orders, routes = _index(scenario["shipments"]), _index(scenario["routes"])
                proposal = {}
                planned_orders = {}
                for row in plan["plans"] if plan["feasible"] else ():
                    order = orders[row["shipmentId"]]
                    if order["id"] in planned_orders:
                        raise SimulationError("A shipment can have only one executable plan.")
                    order = {**order, **{field: row[field] for field in ("originId", "hubId", "destinationId") if row.get(field)}}
                    planned_orders[order["id"]] = order
                    proposal.update(self._activities(row, order, routes, state["vehicles"]))
                signature = _digest([
                    plan["feasible"], sorted((
                        key, item["vehicleId"], item.get("routeId"), item.get("dockId"), item["startAt"], item["duration"],
                        item.get("coordinates"), orders[item["shipmentId"]]["cargoKg"],
                    ) for key, item in proposal.items()),
                ])
            except (KeyError, SimulationError, TypeError) as error:
                reason = str(error) if isinstance(error, SimulationError) else "The plan is missing valid scenario or execution fields."
                return self._ack(revision, "invalid", reason)
            if revision == state["revision"]:
                if signature == state["planDigest"]:
                    return self._ack(revision, "duplicate", "This executable plan revision is already active.")
                return self._ack(revision, "conflict", "This revision was already used for a different executable plan.")
            if state["lastPlanAt"] is not None and clock < state["lastPlanAt"]:
                return self._ack(revision, "stale", "The plan clock precedes the active plan clock.")

            previous = state["activities"]
            outbound_committed = {
                action["shipmentId"] for action in previous.values()
                if action["phase"] in {"load", "outbound"} and action["startedAt"] is not None
                and state["orders"][action["shipmentId"]]["deliveredAt"] is None
            }
            protected = set(outbound_committed)
            for key, action in previous.items():
                shipment, phase = action["shipmentId"], action["phase"]
                physical_handoff = phase == "unload" and (
                    inbound := previous.get(f"{shipment}:inbound")
                ) is not None and inbound["startedAt"] is not None and (
                    key not in proposal or proposal[key]["fromId"] != inbound["toId"]
                )
                if action["startedAt"] is not None or physical_handoff or (
                    shipment in outbound_committed and phase in {"load", "outbound"}
                ):
                    proposal[key] = action
                    if action["endedAt"] is None:
                        protected.add(shipment)

            for identifier, configured in orders.items():
                source = planned_orders.get(identifier, configured)
                order = state["orders"].setdefault(source["id"], self._new_order(source, state["clock"]))
                if order["stage"] == "awaiting_dispatch":
                    order.update(cargoKg=_number(source["cargoKg"], "cargoKg", 1), originId=source["originId"],
                                 hubId=source.get("hubId"), destinationId=source["destinationId"])
                    if source.get("status") == "cancelled":
                        order["stage"] = "cancelled"
                if order["stage"] == "awaiting_dispatch" and source.get("cargoReadyAt") is not None:
                    ready = _time(source["cargoReadyAt"])
                    if ready <= state["clock"]:
                        order.update(stage="cargo_ready", cargoReadyAt=iso_timestamp(ready))
            state["activities"] = {
                key: action for key, action in proposal.items()
                if action["startedAt"] is not None or state["orders"][action["shipmentId"]]["stage"] not in {"delivered", "cancelled"}
            }
            state.update(revision=revision, planDigest=signature, lastPlanAt=clock)
            return self._ack(revision, "accepted", "The execution plan was accepted.", protected)

    def _active(self):
        return {
            action["vehicleId"]: action for action in self._state["activities"].values()
            if action["startedAt"] is not None and action["endedAt"] is None
        }

    def _emit(self, action, start):
        phase = action["phase"]
        stage = _STAGES[phase][0 if start else 1]
        if stage is None:
            return None
        state = self._state
        truck = state["vehicles"][action["vehicleId"]]
        event = {
            "type": "execution_progress", "eventId": self._id(action["id"], stage),
            "runId": state["runId"], "revision": state["revision"], "stage": stage,
            "at": iso_timestamp(state["clock"]), "shipmentId": action["shipmentId"], "vehicleId": truck["id"],
            "siteId": action["fromId" if start else "toId"], "loaded": truck["shipmentId"] is not None,
            "fuelPercent": round(100 * truck["fuelLiters"] / truck["tankLiters"], 6),
            "odometerKm": round(truck["odometerKm"], 6),
        }
        for key in ("routeId", "dockId"):
            if key in action:
                event[key] = action[key]
        self._record(event)
        return event

    def _record(self, event):
        self._state["events"].append(event)
        self._state["events"] = self._state["events"][-_RECENT_EVENTS:]

    def _can_start(self, action, busy):
        state = self._state
        truck = state["vehicles"][action["vehicleId"]]
        order = state["orders"][action["shipmentId"]]
        now = state["clock"]
        phase = action["phase"]
        if (
            action["startedAt"] is not None or action["startAt"] > now + _EPSILON
            or truck["id"] in busy or truck["siteId"] != action["fromId"]
            or order["deliveredAt"] is not None
        ):
            return False
        loaded = truck["shipmentId"] == order["id"]
        if not _available(truck, now) or (truck["shipmentId"] is not None and not loaded):
            return False
        if phase in _DRIVING:
            if action["routeId"] in state["blockedRoutes"]:
                return False
            if _spendable_fuel(truck) + _EPSILON < action["fuelLiters"]:
                return False
        if phase == "inbound":
            return order["stage"] == "awaiting_dispatch"
        if phase == "unload":
            if not loaded or order["stage"] != "waiting_unload":
                return False
        if phase == "load" and (order["stage"] != "cargo_ready" or truck["shipmentId"] is not None):
            return False
        if phase in {"load", "unload", "outbound"} and order["hubId"] != action["fromId"]:
            return False
        if phase == "outbound":
            return loaded and order["stage"] == "loaded"
        if (dock := action.get("dockId")) is not None:
            dock_key = f"{action['fromId']}:{dock}"
            return dock_key not in state["blockedDocks"] and now >= state["dockTimes"].get(dock_key, now) and not any(
                other.get("dockId") == dock and other["fromId"] == action["fromId"] for other in busy.values()
            )
        return phase not in {"inbound_reposition", "reposition"} or truck["shipmentId"] is None

    def _stage(self, order, truck, stage, action):
        order.update(
            stage=stage, vehicleId=truck["id"], updatedAt=iso_timestamp(self._state["clock"]),
            routeId=action.get("routeId") or order["routeId"],
        )

    def _start(self, action):
        state = self._state
        truck = state["vehicles"][action["vehicleId"]]
        order = state["orders"][action["shipmentId"]]
        phase = action["phase"]
        action["startedAt"] = state["clock"]
        if phase in _DRIVING:
            current = [truck["latitude"], truck["longitude"]]
            connection = distance_m(_position(current), _position(action["coordinates"][0]))
            if connection > _EPSILON:
                action["coordinates"].insert(0, current)
                action["segments"].insert(0, connection)
                action["distanceM"] += connection
            truck["siteId"] = None
        if phase == "inbound":
            truck.update(shipmentId=order["id"], loadKg=order["cargoKg"])
        stage = {"inbound": "inbound_moving", "unload": "unloading", "load": "loading", "outbound": "outbound_moving"}.get(phase)
        if stage is not None:
            self._stage(order, truck, stage, action)
        return self._emit(action, True)

    def _finish(self, action):
        state = self._state
        truck = state["vehicles"][action["vehicleId"]]
        order = state["orders"][action["shipmentId"]]
        phase = action["phase"]
        action["endedAt"] = state["clock"]
        truck["siteId"] = action["toId"]
        if phase in {"unload", "outbound"}:
            truck.update(shipmentId=None, loadKg=0)
        if phase == "load":
            truck.update(shipmentId=order["id"], loadKg=order["cargoKg"])
        stage = {"inbound": "waiting_unload", "unload": "cargo_ready", "load": "loaded", "outbound": "delivered"}.get(phase)
        if stage is not None:
            self._stage(order, truck, stage, action)
        if phase == "unload":
            order["cargoReadyAt"] = iso_timestamp(state["clock"])
        if phase == "outbound":
            order["deliveredAt"] = iso_timestamp(state["clock"])
        return self._emit(action, False)

    def _settle(self, events):
        busy = self._active()
        for action in sorted(busy.values(), key=lambda row: (_PHASES.index(row["phase"]), row["id"])):
            if action["duration"] - action["worked"] <= _EPSILON:
                event = self._finish(action)
                del busy[action["vehicleId"]]
                if event is not None:
                    events.append(event)
        for action in sorted(self._state["activities"].values(), key=lambda row: (row["startAt"], _PHASES.index(row["phase"]), row["id"])):
            if self._can_start(action, busy):
                event = self._start(action)
                busy[action["vehicleId"]] = action
                if event is not None:
                    events.append(event)

    def _advance_interval(self, seconds):
        state = self._state
        busy = self._active()
        for vehicle_id, truck in state["vehicles"].items():
            action = busy.get(vehicle_id)
            moving = False
            available = _available(truck, state["clock"])
            paused = action is not None and action["pauseUntil"] is not None and state["clock"] < action["pauseUntil"]
            idling = False
            if action is None or paused:
                if truck["shipmentId"] is not None and available:
                    idle_used = min(_spendable_fuel(truck), seconds * state["idleFuelLph"] / 3600)
                    truck["fuelLiters"] -= idle_used
                    idling = idle_used > 0
            elif action["phase"] not in _DRIVING or available:
                work = min(seconds, action["duration"] - action["worked"])
                if action["phase"] in _DRIVING:
                    rate = action["fuelLiters"] / action["duration"]
                    work = min(work, _spendable_fuel(truck) / rate) if rate > 0 else work
                    truck["fuelLiters"] = max(0, truck["fuelLiters"] - rate * work)
                    truck["odometerKm"] += action["distanceM"] * work / action["duration"] / 1000
                    moving = work > 0
                    lat, lon, heading = _road_point(action, (action["worked"] + work) / action["duration"])
                    truck.update(latitude=lat, longitude=lon, headingDeg=heading)
                action["worked"] += work
            target_temp = 88 if moving else 61 if idling else 34
            fraction = 1 - exp(-seconds / 900)
            truck["engineTempC"] += (target_temp - truck["engineTempC"]) * fraction

    def _next_clock(self, stop):
        state = self._state
        now = state["clock"]
        candidates = [stop]
        candidates.extend(
            value for value in [*state["dockTimes"].values(), *(truck["availableAt"] for truck in state["vehicles"].values())]
            if now < value < stop
        )
        for action in state["activities"].values():
            if action["endedAt"] is not None:
                continue
            if action["startedAt"] is None:
                if now < action["startAt"] < stop:
                    candidates.append(action["startAt"])
                continue
            if action["pauseUntil"] is not None and action["pauseUntil"] > now:
                candidates.append(action["pauseUntil"])
                continue
            remaining = action["duration"] - action["worked"]
            if remaining > _EPSILON:
                truck = state["vehicles"][action["vehicleId"]]
                if action["phase"] in _DRIVING and not _available(truck, now):
                    continue
                rate = action["fuelLiters"] / action["duration"]
                spendable = _spendable_fuel(truck)
                if not rate or spendable + _EPSILON >= rate * remaining:
                    candidates.append(now + remaining)
                elif spendable > _EPSILON:
                    reserve_at = now + spendable / rate
                    if reserve_at > now:
                        candidates.append(reserve_at)
        return min(candidates)

    def advance(self, seconds):
        """Advance execution and return a final telemetry batch plus exact-time milestones."""
        amount = _number(seconds, "seconds", 0, 43200)
        if 0 < amount < 0.001:
            raise SimulationError("Advance by at least one millisecond or use zero.")
        with self._transaction():
            state = self._state
            events = []
            end = state["clock"] + amount
            self._settle(events)
            while state["clock"] < end:
                next_clock = self._next_clock(end)
                self._advance_interval(next_clock - state["clock"])
                state["clock"] = next_clock
                self._settle(events)
            if amount:
                state["sequence"] += 1
            self._record_tracks()
            output = {"telemetry": self.samples(), "events": deepcopy(events)}
            self._enqueue(output)
            return output

    def inject(self, event):
        """Persist a disruption. Its telemetry is emitted on the next timed tick."""
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(kind, str) or kind not in {
            "vehicle_updated", "dock_updated", "inbound_eta_updated", "route_updated",
        }:
            raise SimulationError("Unknown simulation disruption.")
        with self._transaction():
            state = self._state
            if event.get("runId", state["runId"]) != state["runId"]:
                raise SimulationError("The disruption belongs to another simulation run.")
            identifier = event.get("eventId")
            if identifier is not None and (not isinstance(identifier, str) or not identifier):
                raise SimulationError("A disruption event ID must be nonempty text.")
            try:
                digest = _digest(event)
            except (TypeError, ValueError, RecursionError):
                raise SimulationError("The disruption payload must contain valid JSON values.") from None
            identifier = identifier or self._id("injection", digest, state["clock"])
            if identifier in state["receipts"]:
                if state["receipts"][identifier] != digest:
                    raise SimulationError("This disruption ID was already used with a different payload.")
                return {"telemetry": [], "events": []}
            output = {**event, "eventId": identifier, "runId": state["runId"], "at": iso_timestamp(state["clock"])}
            if kind == "vehicle_updated":
                vehicle_id = event.get("vehicleId")
                truck = state["vehicles"].get(vehicle_id) if isinstance(vehicle_id, str) else None
                if truck is None:
                    raise SimulationError("Vehicle not found in this simulation.")
                if not {"available", "availableAt", "fuelPercent"} & event.keys():
                    raise SimulationError("Provide at least one vehicle update.")
                if "fuelPercent" in event:
                    truck["fuelLiters"] = truck["tankLiters"] * _number(event["fuelPercent"], "fuelPercent", 0, 100) / 100
                if "available" in event:
                    if type(event["available"]) is not bool:
                        raise SimulationError("available must be a Boolean.")
                    truck["available"] = event["available"]
                if "availableAt" in event:
                    truck["availableAt"] = _time(event["availableAt"])
            elif kind == "dock_updated":
                hub, dock = event.get("hubId"), event.get("dockId")
                if not isinstance(hub, str) or not isinstance(dock, str) or not {"available", "availableAt"} & event.keys():
                    raise SimulationError("Dock disruption requires hubId, dockId, and an availability update.")
                key = f"{hub}:{dock}"
                if "available" in event:
                    if type(event["available"]) is not bool:
                        raise SimulationError("available must be a Boolean.")
                    blocked = set(state["blockedDocks"])
                    blocked.discard(key) if event["available"] else blocked.add(key)
                    state["blockedDocks"] = sorted(blocked)
                if "availableAt" in event:
                    state["dockTimes"][key] = _time(event["availableAt"])
            elif kind == "inbound_eta_updated":
                shipment = event.get("shipmentId")
                if not isinstance(shipment, str) or shipment not in state["orders"]:
                    raise SimulationError("Shipment not found in this simulation.")
                delay = _number(event.get("delayMinutes"), "delayMinutes", 0, 360) * 60
                inbound = state["activities"].get(f"{shipment}:inbound")
                if inbound and inbound["endedAt"] is None:
                    inbound["pauseUntil"] = state["clock"] + delay
            elif kind == "route_updated":
                route = event.get("routeId")
                if not isinstance(route, str) or type(event.get("available")) is not bool:
                    raise SimulationError("Route disruption requires routeId and Boolean available.")
                blocked = set(state["blockedRoutes"])
                blocked.discard(route) if event["available"] else blocked.add(route)
                state["blockedRoutes"] = sorted(blocked)
            state["receipts"][identifier] = digest
            self._record(output)
            return {"telemetry": [], "events": [deepcopy(output)]}

    def _vehicle_view(self):
        rows = []
        state = self._state
        busy = self._active()
        for truck in state["vehicles"].values():
            action = busy.get(truck["id"])
            phase = action["phase"] if action else None
            traveling = phase in _DRIVING
            paused = action is not None and action["pauseUntil"] is not None and state["clock"] < action["pauseUntil"]
            available = _available(truck, state["clock"])
            moving = traveling and available and not paused and (_spendable_fuel(truck) > _EPSILON or not action["fuelLiters"])
            if traveling and not available:
                status = "unavailable"
            elif traveling and not moving:
                if paused:
                    status = "waiting_loaded" if truck["shipmentId"] else "paused"
                else:
                    status = "fuel_reserve" if truck["fuelLiters"] > _EPSILON else "out_of_fuel"
            elif phase:
                status = {"load": "loading", "unload": "unloading"}.get(phase, phase)
            else:
                status = "unavailable" if not available else "waiting_loaded" if truck["shipmentId"] else "parked"
            row = {**truck, "vehicleId": truck["id"], "status": status}
            row["fuelPercent"] = 100 * truck["fuelLiters"] / truck["tankLiters"]
            row["speedKmh"] = 3.6 * action["distanceM"] / action["duration"] if moving else 0
            row["fuelConsumptionLph"] = (
                3600 * action["fuelLiters"] / action["duration"] if moving
                else state["idleFuelLph"] if status == "waiting_loaded" and _spendable_fuel(truck) > 0 else 0
            )
            row["routeId"] = action.get("routeId") if action else None
            row["routeProgress"] = action["worked"] / action["duration"] if traveling else None
            row["currentOrder"] = action["shipmentId"] if action else truck["shipmentId"]
            rows.append(row)
        return rows

    def _record_tracks(self):
        state = self._state
        timestamp = iso_timestamp(state["clock"])
        for row in self._vehicle_view():
            track = state["tracks"][row["id"]]
            point = {"timestamp": timestamp, "shipmentId": row["currentOrder"], **{key: row[key] for key in (
                "latitude", "longitude", "routeId", "status",
            )}}
            if track and track[-1]["timestamp"] == timestamp:
                track[-1] = point
            else:
                track.append(point)
                del track[:-_TRACE_SIZE]

    def samples(self):
        with self._lock:
            state = self._state
            stamp = iso_timestamp(state["clock"])
            rows = []
            for row in self._vehicle_view():
                powered = row["speedKmh"] > 0 or row["fuelConsumptionLph"] > 0
                rows.append({
                    "event_type": "fleet_telemetry", "schema_version": "1.0", "asset_id": row["id"],
                    "asset_type": row["vehicleType"], "make_model": row["vehicleName"],
                    "timestamp": stamp, "simulationTime": stamp, "runId": state["runId"],
                    "eventId": self._id("telemetry", row["id"], state["sequence"]), "sequence": state["sequence"],
                    "revision": state["revision"], "plan_revision": state["revision"],
                    "gps": {"latitude": row["latitude"], "longitude": row["longitude"], "accuracy_m": 3},
                    "speed_kmh": round(row["speedKmh"], 5), "heading_deg": round(row["headingDeg"], 3),
                    "ignition_on": powered, "odometer_km": round(row["odometerKm"], 6),
                    "fuel_level_pct": round(row["fuelPercent"], 6),
                    "fuel_consumption_lph": round(row["fuelConsumptionLph"], 6),
                    "engine_rpm": round(750 + 17 * row["speedKmh"]) if powered else 0,
                    "engine_temp_c": round(row["engineTempC"], 2), "coolant_temp_c": round(row["engineTempC"] - 3, 2),
                    "battery_voltage": 27.1 if powered else 25.2,
                    "tyre_pressure_front_psi": 101.0, "tyre_pressure_rear_psi": 102.0,
                    "current_order": row["currentOrder"], "load_kg": row["loadKg"], "sim_state": row["status"],
                    "route_id": row["routeId"], "current_site_id": row["siteId"] if row["routeId"] is None else None,
                    "route_progress_pct": 100 * row["routeProgress"] if row["routeProgress"] is not None else None,
                    "data_source": "simulation",
                })
            return rows

    def snapshot(self):
        with self._lock:
            state = self._state
            return deepcopy({
                "runId": state["runId"], "revision": state["revision"], "clock": state["clock"],
                "simulatedAt": iso_timestamp(state["clock"]), "vehicles": self._vehicle_view(),
                "orders": list(state["orders"].values()), "lastAck": state["lastAck"],
                "events": state["events"], "tracks": state["tracks"],
            })
