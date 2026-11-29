"""Planning session shared by the dashboard, replay and Condense worker."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock

from .geofence import _segment_distance
from .optimizer import compare_strategies
from .planning_english import localize_legacy_planning_view
from .planning_scenario import demo_scenario, load_scenario, public_scenario, scenario_from_json
from .quality import distance_m
from .road_cost import RoadCostModel, RoadPositionMatcher, RouteProvider, RouteProviderError, route_provider_from_env
from .telemetry import _vehicle_status, iso_timestamp, parse_timestamp


_ID = re.compile(r"[A-Za-z0-9_.:-]{1,100}")
_DETAILS = {
    "site_configured": "A site was added to the planning network.",
    "shipment_created": "Shipment added. Replanning vehicle and dock assignments.",
    "shipment_updated": "Shipment constraints updated.",
    "shipment_cancelled": "Shipment cancelled before its cargo moved.",
    "execution_progress": "A verified execution milestone changed the remaining plan.",
    "route_updated": "Road availability or estimates changed.",
    "plan_ack": "The simulator acknowledged a plan.",
    "planning_clock": "The planning clock reached a shipment deadline.",
    "inbound_eta_updated": "Inbound ETA changed. Replanning the transfer.",
    "inbound_started": "The inbound truck departed. Its route is fixed.",
    "vehicle_updated": "Vehicle availability or fuel level changed.",
    "dock_updated": "Dock availability changed. Rescheduling loading and unloading.",
    "cargo_ready": "Cargo readiness reported. Planning from the observed ready time.",
    "plan_locked": "The dispatcher locked the plan and its vehicle and dock reservations.",
    "advance_clock": "The demo clock advanced. Rechecking the remaining time.",
}


class PlanningError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _number(value, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise PlanningError("The value is outside the planning range.")
    return value


def _instant(value):
    if isinstance(value, str):
        try:
            value = parse_timestamp(value)
        except ValueError:
            raise PlanningError("Use an ISO 8601 timestamp with a time zone or Unix seconds.") from None
    return _number(value, 0, 253402300799)


def _lookup(items, identifier):
    for item in items:
        if item["id"] == identifier:
            return item
    raise PlanningError("Shipment, site, dock, or vehicle not found.", 404)


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise PlanningError("IDs must contain 1 to 100 ASCII letters, digits, or the characters ._:-.")
    return value


def _canonical_event(event):
    try:
        return json.dumps(event, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    except (ValueError, TypeError, RecursionError):
        raise PlanningError("The business event must be valid JSON.") from None


def _needed_routes(scenario):
    shipments = [row for row in scenario["shipments"] if row.get("status") not in ("cancelled", "delivered")]
    truck_sites = {vehicle["siteId"] for vehicle in scenario["vehicles"]}
    truck_sites.update(vehicle["position"]["siteId"] for vehicle in scenario["vehicles"]
                       if vehicle.get("position", {}).get("siteId"))
    truck_sites.update(order["destinationId"] for order in shipments)
    hubs = {hub["id"] for hub in scenario["hubs"]}
    pairs = set()
    for shipment in shipments:
        origin, destination = shipment["originId"], shipment["destinationId"]
        for hub in [shipment["hubId"]] if shipment.get("hubId") else sorted(hubs - {origin, destination}):
            pairs.update({(origin, hub), (hub, destination)})
            pairs.update((site, hub) for site in truck_sites if site != hub)
        if not shipment.get("inboundVehicleId"):
            pairs.update((site, origin) for site in truck_sites | hubs if site != origin)
    return pairs


def prepare_routes(scenario, provider, *, demo=False, refresh=False):
    if provider.mode == "offline":
        return
    profile = scenario.get("vehicleProfile", {})
    sites = {site["id"]: site for site in scenario["sites"]}
    present = {(route["fromId"], route["toId"]) for route in scenario["routes"] if route.get("hgvAllowed") is True}
    pairs = _needed_routes(scenario)
    if refresh:
        pairs |= present
    else:
        pairs -= present
    pairs = sorted(pair for pair in pairs if all(site in sites for site in pair))
    if not pairs:
        return

    def fetch(pair):
        origin, destination = map(sites.__getitem__, pair)
        try:
            candidates = provider.candidates(origin, destination, vehicle=profile)
        except RouteProviderError:
            return []
        usable = []
        for route in candidates:
            if demo and route["estimateSource"] == "demo_straight_line":
                route = {**route, "hgvAllowed": True, "restrictionEvidence": "demo_assumption"}
            if route["hgvAllowed"] is True and route.get("fuelLiters", 0) and route["distanceKm"] > 0:
                usable.append(route)
        return usable

    if provider.mode == "ors":
        with ThreadPoolExecutor(max_workers=6) as pool:
            by_pair = dict(zip(pairs, pool.map(fetch, pairs)))
    else:
        by_pair = {pair: fetch(pair) for pair in pairs}
    replaced = {pair for pair, routes in by_pair.items() if routes}
    existing = [route for route in scenario["routes"] if (route["fromId"], route["toId"]) not in replaced]
    new = [route for pair in pairs for route in by_pair[pair]]
    if len(existing) + len(new) > 240:
        raise PlanningError("The route catalog exceeds 240 candidates.")
    scenario["routes"] = [*existing, *new]
    scenario["routeProvider"] = {
        "mode": provider.mode,
        "failedPairs": len(by_pair) - len(replaced),
        "verifiedPairs": len({(route["fromId"], route["toId"]) for route in scenario["routes"]
                              if route.get("estimateSource") == "openrouteservice_hgv"}),
    }


def planning_from_env(environ=None, *, default_mode="off"):
    env = os.environ if environ is None else environ
    mode = env.get("FLEET_OPTIMIZATION_MODE", default_mode).strip().lower()
    if mode == "off":
        return None
    if mode not in {"demo", "live", "remote"}:
        raise PlanningError("FLEET_OPTIMIZATION_MODE must be off, demo, live or remote")
    if mode == "remote":
        return RemotePlanning(
            run_id=env.get("FLEET_SIMULATION_RUN_ID", "").strip() or None,
            state_path=env.get("FLEET_REMOTE_PLAN_STATE_PATH") or None,
        )
    if mode == "demo":
        scenario = demo_scenario()
    elif inline := env.get("FLEET_OPTIMIZATION_SCENARIO_JSON"):
        scenario = scenario_from_json(inline)
    elif path := env.get("FLEET_OPTIMIZATION_SCENARIO"):
        scenario = load_scenario(path)
    else:
        raise PlanningError("Live optimization requires a configured scenario")
    provider = route_provider_from_env(env)
    return PlanningSession(scenario, mode=mode, state_path=env.get("FLEET_OPTIMIZATION_STATE_PATH"), provider=provider)


def _fuel_left(vehicle):
    fuel = vehicle.get("fuelPercent")
    return round(vehicle["tankLiters"] * fuel / 100, 4) if fuel is not None else None


def _active_plan(comparison):
    return comparison["strategies"]["joint"]


def _plan_signature(plan):
    executable_fields = (
        "shipmentId", "hubId", "inboundVehicleId", "outboundVehicleId", "inboundRepositionRouteId",
        "inboundRouteId", "repositionRouteId", "outboundRouteId", "inboundRepositionDepartAt", "inboundOriginArriveAt",
        "inboundDepartAt", "hubArriveAt", "unloadDockId", "unloadStartAt", "cargoReadyAt",
        "repositionDepartAt", "outboundHubArriveAt", "loadDockId", "loadStartAt", "loadEndAt",
        "outboundDepartAt", "arrivalAt", "locked",
    )
    return (
        plan["feasible"], tuple(tuple(row.get(field) for field in executable_fields) for row in plan["plans"]),
        tuple((row["code"], row.get("shipmentId")) for row in plan["diagnostics"]),
    )


def _replace_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump(value, file, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class PlanningSession:
    def __init__(self, scenario, *, mode="demo", state_path=None, provider=None):
        self.mode = mode
        self._lock = RLock()
        self._learner = RoadCostModel()
        self._telemetry = {}
        self._fuel_samples = {}
        self._provider = provider or RouteProvider()
        self._new_route_provider = (
            RouteProvider("demo") if mode in ("demo", "simulation") and self._provider.mode == "offline" else self._provider
        )
        self._road_matching = RoadPositionMatcher()
        self._last_telemetry_plan = float("-inf")
        self._pending_fuel = {}
        self._pending_eta = {}
        self._pending_positions = {}
        self._last_road_check = float("-inf")
        self._path = Path(state_path) if state_path else None
        if self._path and self._path.is_file():
            self._state = json.loads(self._path.read_text(encoding="utf-8"))
            if mode == "demo" and "vehicleProfile" in scenario:
                self._state["scenario"].setdefault("vehicleProfile", deepcopy(scenario["vehicleProfile"]))
        else:
            scenario = deepcopy(scenario)
            if self._provider.mode == "ors":
                prepare_routes(scenario, self._provider, demo=mode in ("demo", "simulation"), refresh=True)
            elif mode == "simulation":
                prepare_routes(scenario, self._new_route_provider, demo=True)
            baseline = compare_strategies(scenario)
            self._state = {
                "scenario": scenario, "baseline": baseline, "locked": {}, "history": [], "receipts": {},
                "revision": 1, "previousPlan": None, "reason": baseline["recommendationReason"],
                "execution": {}, "executedPlans": {}, "planAcknowledgements": [],
            }
            self._save(self._state)
        self._state.setdefault("execution", {})
        self._state.setdefault("executedPlans", {})
        self._state.setdefault("planAcknowledgements", [])
        self._state.setdefault("issuedPlans", {
            str(self._state["revision"]): _active_plan(self._state["baseline"])["plans"],
        })
        self._initial_routes = deepcopy(self._state["scenario"]["routes"])

    def _save(self, state):
        if self._path:
            _replace_json(self._path, state)
        self._state = state

    @staticmethod
    def _configure_site(scenario, source):
        if not isinstance(source, dict):
            raise PlanningError("Provide a site object.")
        identifier = _identifier(source.get("id"))
        if any(item["id"] == identifier for item in scenario["sites"]):
            raise PlanningError("This site ID already exists.", 409)
        name = source.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise PlanningError("Enter a site name of 1 to 80 characters.")
        kind = source.get("kind")
        if kind not in ("warehouse", "hub", "customer", "staging") or len(scenario["sites"]) >= 40:
            raise PlanningError("Choose a supported site type. The catalog holds up to 40 sites.")
        site = {"id": identifier, "name": name.strip(), "kind": kind,
                "latitude": _number(source.get("latitude"), -90, 90),
                "longitude": _number(source.get("longitude"), -180, 180)}
        if kind == "hub":
            docks = source.get("docks")
            if len(scenario["hubs"]) >= 10 or not isinstance(docks, list) or not 1 <= len(docks) <= 8:
                raise PlanningError("A new hub needs 1 to 8 docks. Configure up to 10 hubs.")
            new_docks = []
            for dock in docks:
                if not isinstance(dock, dict):
                    raise PlanningError("Each dock must be an object.")
                dock_id = _identifier(dock.get("id"))
                role = dock.get("role", "both")
                if role not in ("load", "unload", "both") or any(d["id"] == dock_id for d in new_docks):
                    raise PlanningError("Provide unique dock IDs and a valid dock role.")
                row = {"id": dock_id, "role": role, "availableAt": _instant(dock.get("availableAt", scenario["now"]))}
                if "handlingMinutes" in dock:
                    row["handlingMinutes"] = _number(dock["handlingMinutes"], 1, 240)
                new_docks.append(row)
            scenario["hubs"].append({
                "id": identifier, "docks": new_docks,
                "unloadMinutes": _number(source.get("unloadMinutes", 15), 1, 240),
                "loadMinutes": _number(source.get("loadMinutes", 10), 1, 240),
            })
        scenario["sites"].append(site)

    @staticmethod
    def _shipment_fields(scenario, source):
        if not isinstance(source, dict):
            raise PlanningError("Shipment details are required.")
        shipment = {key: _identifier(source.get(key)) for key in ("id", "originId", "destinationId")}
        for key, rows in (("hubId", scenario["hubs"]), ("inboundVehicleId", scenario["vehicles"]),
                          ("outboundVehicleId", scenario["vehicles"])):
            value = source.get(key)
            if value is not None:
                shipment[key] = _lookup(rows, _identifier(value))["id"]
        if shipment["originId"] == shipment["destinationId"] or shipment.get("hubId") in (
            shipment["originId"], shipment["destinationId"],
        ):
            raise PlanningError("Choose distinct origin, transfer hub, and destination sites.")
        for key in ("originId", "destinationId"):
            _lookup(scenario["sites"], shipment[key])
        shipment["cargoKg"] = _number(source.get("cargoKg"), 1, 50000)
        shipment["priority"] = _number(source.get("priority", 1), 1, 10)
        transfer = source.get("requiresTransfer", False)
        if type(transfer) is not bool:
            raise PlanningError("requiresTransfer must be a Boolean.")
        shipment["requiresTransfer"] = transfer
        shipment["releaseAt"] = _instant(source.get("releaseAt"))
        shipment["deadlineAt"] = _instant(source.get("deadlineAt"))
        if shipment["deadlineAt"] <= shipment["releaseAt"]:
            raise PlanningError("The delivery deadline must be later than release time.")
        return shipment

    def _shipments(self, state, event):
        rows = state["scenario"]["shipments"]
        kind = event["type"]
        if kind == "shipment_created":
            if sum(row.get("status") not in ("cancelled", "delivered") for row in rows) >= 4 or len(rows) >= 200:
                raise PlanningError("This planner supports four active shipments and 200 stored shipments.", 409)
            shipment = self._shipment_fields(state["scenario"], event.get("shipment"))
            if any(row["id"] == shipment["id"] for row in rows):
                raise PlanningError("The shipment ID already exists.", 409)
            now = state["scenario"]["now"]
            shipment.update(status="pending", createdAt=now, updatedAt=now)
            rows.append(shipment)
            return
        shipment = _lookup(rows, event.get("shipmentId"))
        if shipment.get("status") in ("cancelled", "delivered") or shipment["id"] in state["locked"]:
            raise PlanningError("This shipment is closed or its plan is locked.", 409)
        started = bool(state["execution"].get(shipment["id"], {}).get("milestones")) or (
            "inboundStartedAt" in shipment or "cargoReadyAt" in shipment
        )
        if kind == "shipment_cancelled":
            if started:
                raise PlanningError("An executing shipment requires an operational exception procedure.", 409)
            reason = event.get("reason")
            if reason is not None and (not isinstance(reason, str) or len(reason) > 240):
                raise PlanningError("Use a cancellation reason of up to 240 characters.")
            now = state["scenario"]["now"]
            shipment.update(status="cancelled", cancelledAt=now, updatedAt=now)
            if reason:
                shipment["cancellationReason"] = reason
            return
        changes = event.get("changes")
        editable = {"originId", "hubId", "destinationId", "inboundVehicleId", "outboundVehicleId",
                    "cargoKg", "releaseAt", "deadlineAt", "priority", "requiresTransfer"}
        if not isinstance(changes, dict) or not changes or changes.keys() - editable:
            raise PlanningError("Provide supported shipment changes.")
        if started and changes.keys() - {"deadlineAt", "priority"}:
            raise PlanningError("Only deadline and priority can change after execution starts.", 409)
        result = self._shipment_fields(state["scenario"], {**shipment, **changes})
        for field in ("hubId", "inboundVehicleId", "outboundVehicleId"):
            if field in changes and changes[field] is None:
                shipment.pop(field, None)
        shipment.update(result, updatedAt=state["scenario"]["now"])

    @staticmethod
    def _record_ack(state, event):
        revision = event.get("revision")
        if type(revision) is not int or not 1 <= revision <= state["revision"]:
            raise PlanningError("The plan acknowledgement references an unknown revision.", 409)
        accepted = event.get("accepted", True)
        if type(accepted) is not bool:
            raise PlanningError("accepted must be a Boolean.")
        row = {
            "eventId": event["eventId"], "revision": revision, "accepted": accepted,
            "at": _instant(event.get("at", state["scenario"]["now"])),
        }
        if event.get("runId") is not None:
            row["runId"] = _identifier(event["runId"])
        if isinstance(event.get("status"), str):
            row["status"] = event["status"][:40]
        if isinstance(event.get("reason"), str):
            row["reason"] = event["reason"][:240]
        state["planAcknowledgements"] = [*state["planAcknowledgements"][-39:], row]

    @staticmethod
    def _record_execution(state, event):
        scenario = state["scenario"]
        shipment = _lookup(scenario["shipments"], event.get("shipmentId"))
        stage = event.get("stage")
        inbound = {
            "inbound_reposition_departed": (),
            "inbound_reposition_arrived": ("inbound_reposition_departed",),
            "inbound_departed": (),
            "inbound_arrived": ("inbound_departed",),
            "unload_started": ("inbound_arrived",),
            "cargo_ready": ("unload_started",),
        }
        outbound = {
            "reposition_departed": (),
            "reposition_arrived": ("reposition_departed",),
            "load_started": ("cargo_ready",),
            "outbound_departed": ("load_started",),
            "delivered": ("outbound_departed",),
        }
        if not isinstance(stage, str) or stage not in inbound.keys() | outbound.keys():
            raise PlanningError("The execution stage is unknown.")
        if shipment.get("status") == "cancelled":
            raise PlanningError("A cancelled shipment cannot accept execution events.", 409)
        at = _instant(event.get("at"))
        identifier = shipment["id"]
        truck = _lookup(scenario["vehicles"], event.get("vehicleId"))
        vehicle_id = truck["id"]
        role = "inbound" if stage in inbound else "outbound"
        previous = state["execution"].get(identifier, {"milestones": {}})
        milestones = previous["milestones"]
        milestone = {"stage": stage, "vehicleId": vehicle_id, "at": at}
        for key in ("routeId", "siteId", "dockId"):
            if event.get(key) is not None:
                milestone[key] = _identifier(event[key])
        if event.get("fuelPercent") is not None:
            milestone["fuelPercent"] = _number(event["fuelPercent"], 0, 100)
        if event.get("odometerKm") is not None:
            milestone["odometerKm"] = _number(event["odometerKm"], 0, 100000000)
        if "loaded" in event:
            if type(event["loaded"]) is not bool:
                raise PlanningError("loaded must be a Boolean.")
            milestone["loaded"] = event["loaded"]
        if stage in milestones:
            if all(milestones[stage].get(key) == value for key, value in milestone.items()):
                return
            raise PlanningError("This execution milestone has already been recorded.", 409)
        if shipment.get("status") == "delivered":
            raise PlanningError("This shipment has already been delivered.", 409)
        required = (inbound if role == "inbound" else outbound)[stage]
        if stage == "inbound_departed" and "inbound_reposition_departed" in milestones:
            required = ("inbound_reposition_arrived",)
        if stage == "load_started" and "reposition_departed" in milestones:
            reposition = milestones["reposition_departed"]
            if reposition["vehicleId"] == vehicle_id:
                required += ("reposition_arrived",)
        if any(key not in milestones or milestones[key]["at"] > at for key in required):
            raise PlanningError("The required earlier execution milestone is missing.", 409)
        if stage == "inbound_departed" and at < shipment["releaseAt"]:
            raise PlanningError("Cargo cannot depart before its release time.", 409)

        revision = event.get("revision")
        source = state["issuedPlans"].get(str(revision), _active_plan(state["baseline"])["plans"])
        old_plan = next((row for row in source if row["shipmentId"] == identifier), None)
        plan = old_plan or previous.get("acceptedPlan")
        if plan is None:
            raise PlanningError("No accepted plan is available for this execution milestone.", 409)
        if truck.get("currentShipmentId") not in (None, identifier):
            raise PlanningError("The vehicle is committed to another shipment.", 409)
        fixed = milestones.get("inbound_departed" if role == "inbound" else "load_started")
        if fixed is None and role == "inbound":
            fixed = milestones.get("inbound_reposition_departed")
        expected = fixed["vehicleId"] if fixed else plan.get(f"{role}VehicleId")
        if stage == "reposition_arrived":
            expected = milestones["reposition_departed"]["vehicleId"]
        if expected != vehicle_id:
            raise PlanningError("The milestone vehicle differs from the accepted assignment.", 409)

        origin, hub, destination = (plan.get(field) or shipment.get(field) for field in ("originId", "hubId", "destinationId"))
        expected_sites = {
            "inbound_reposition_arrived": origin, "inbound_departed": origin, "inbound_arrived": hub,
            "unload_started": hub, "cargo_ready": hub, "reposition_arrived": hub, "load_started": hub,
            "outbound_departed": hub, "delivered": destination,
        }
        if site := expected_sites.get(stage):
            if milestone.get("siteId") not in (None, site):
                raise PlanningError("The milestone site differs from the accepted plan.", 409)
            milestone["siteId"] = site
        elif milestone.get("siteId"):
            _lookup(scenario["sites"], milestone["siteId"])
        route_keys = {
            "inbound_reposition_departed": "inboundRepositionRouteId", "inbound_reposition_arrived": "inboundRepositionRouteId",
            "inbound_departed": "inboundRouteId", "inbound_arrived": "inboundRouteId",
            "reposition_departed": "repositionRouteId", "reposition_arrived": "repositionRouteId",
            "outbound_departed": "outboundRouteId", "delivered": "outboundRouteId",
        }
        if route_key := route_keys.get(stage):
            starts = {
                "inbound_reposition_arrived": "inbound_reposition_departed", "inbound_arrived": "inbound_departed",
                "reposition_arrived": "reposition_departed", "delivered": "outbound_departed",
            }
            route = milestones.get(starts.get(stage), {}).get("routeId") or plan.get(route_key)
            if milestone.get("routeId") not in (None, route):
                raise PlanningError("The executed route differs from the assigned route.", 409)
            if route:
                milestone["routeId"] = route
        dock_key = {"unload_started": "unloadDockId", "load_started": "loadDockId"}.get(stage)
        if dock_key:
            if milestone.get("dockId") not in (None, plan[dock_key]):
                raise PlanningError("The execution dock differs from its reservation.", 409)
            milestone["dockId"] = plan[dock_key]

        if stage in ("inbound_reposition_arrived", "inbound_arrived", "reposition_arrived", "delivered"):
            site = _lookup(scenario["sites"], milestone["siteId"])
            truck.update(siteId=site["id"], position={"siteId": site["id"], "observedAt": at,
                                                     "latitude": site["latitude"], "longitude": site["longitude"]})
        if "fuelPercent" in milestone:
            truck["fuelPercent"] = milestone["fuelPercent"]
        if "odometerKm" in milestone:
            truck["odometerKm"] = milestone["odometerKm"]
        released_pickup = stage == "reposition_arrived" and old_plan is not None and old_plan.get("outboundVehicleId") != vehicle_id
        truck["currentShipmentId"] = None if stage in ("cargo_ready", "delivered") or released_pickup else identifier
        truck["updatedAt"] = max(at, truck.get("updatedAt", at))
        if stage in inbound and stage not in ("cargo_ready", "unload_started"):
            shipment["inboundVehicleId"] = vehicle_id
        if stage == "inbound_departed":
            shipment.update(inboundStartedAt=at, inboundRouteId=milestone["routeId"], hubId=hub)
        if stage == "cargo_ready":
            shipment.update(cargoReadyAt=at, hubId=hub, inboundVehicleId=vehicle_id)
        execution = {
            **previous, "milestones": {**milestones, stage: milestone},
            "updatedAt": max(at, previous.get("updatedAt", at)),
            "stage": stage if at >= previous.get("updatedAt", at) else previous["stage"],
            "status": "delivered" if stage == "delivered" else "in_progress",
            role + "VehicleId": vehicle_id, "acceptedPlan": plan,
        }
        state["execution"][identifier] = execution
        shipment.update(_execution=execution["milestones"], updatedAt=execution["updatedAt"], status="in_progress")
        if stage == "delivered":
            shipment.update(status="delivered", deliveredAt=at)
            state["locked"].pop(identifier, None)
            state["executedPlans"][identifier] = {
                "shipmentId": identifier, "deliveryAt": at, "deadlineAt": shipment["deadlineAt"],
                "onTime": at <= shipment["deadlineAt"], "inboundVehicleId": execution.get("inboundVehicleId"),
                "outboundVehicleId": vehicle_id, "hubId": hub,
            }

    def tick(self, now_seconds):
        """Replan on deadline crossings. Telemetry and business events drive other changes."""
        now = _instant(now_seconds)
        with self._lock:
            previous = self._state["scenario"]["now"]
            if not any(previous <= shipment["deadlineAt"] < now for shipment in self._state["scenario"]["shipments"]
                       if shipment.get("status") not in ("cancelled", "delivered")):
                return False
            state = deepcopy(self._state)
            state["scenario"]["now"] = now
            changed = self._plan(state, _DETAILS["planning_clock"], kind="planning_clock", at=now)
            self._save(state)
            return changed

    def _refresh_routes(self, scenario):
        prepare_routes(scenario, self._new_route_provider, demo=self.mode in ("demo", "simulation"))

    def _update_event(self, state, event):
        kind = event["type"]
        scenario = state["scenario"]
        if kind == "site_configured":
            self._configure_site(scenario, event.get("site"))
        elif kind in {"shipment_created", "shipment_updated", "shipment_cancelled"}:
            self._shipments(state, event)
            if kind != "shipment_cancelled":
                self._refresh_routes(scenario)
        elif kind == "vehicle_updated":
            row = _lookup(scenario["vehicles"], event.get("vehicleId"))
            if "available" in event:
                if type(event["available"]) is not bool:
                    raise PlanningError("available must be a Boolean.")
                row["available"] = event["available"]
            if "fuelPercent" in event:
                row["fuelPercent"] = _number(event["fuelPercent"], 0, 100)
            if "availableAt" in event:
                row["availableAt"] = _instant(event["availableAt"])
            if "siteId" in event:
                row["siteId"] = _lookup(scenario["sites"], event["siteId"])["id"]
                row.pop("position", None)
                self._refresh_routes(scenario)
            if not {"available", "fuelPercent", "availableAt", "siteId"} & event.keys():
                raise PlanningError("Provide at least one vehicle update.")
            row["updatedAt"] = scenario["now"]
        elif kind == "dock_updated":
            hub = _lookup(scenario["hubs"], event.get("hubId"))
            dock = _lookup(hub["docks"], event.get("dockId"))
            if "availableAt" in event:
                dock["availableAt"] = _instant(event["availableAt"])
            if "available" in event:
                if type(event["available"]) is not bool:
                    raise PlanningError("available must be a Boolean.")
                dock["available"] = event["available"]
            if not {"available", "availableAt"} & event.keys():
                raise PlanningError("Provide dock availability or an availability time.")
            dock["updatedAt"] = scenario["now"]
        elif kind == "route_updated":
            route = _lookup(scenario["routes"], event.get("routeId"))
            changes = {"durationMinutes": (0.1, 10000), "fuelLiters": (0.001, 100000), "uncertaintyMinutes": (0, 1000)}
            if not (changes.keys() | {"available"}) & event.keys():
                raise PlanningError("Provide road availability or a changed estimate.")
            for key, (low, high) in changes.items():
                if key in event:
                    route[key] = _number(event[key], low, high)
            if "available" in event:
                if type(event["available"]) is not bool:
                    raise PlanningError("available must be a Boolean.")
                route["available"] = event["available"]
            route["updatedAt"] = scenario["now"]
        elif kind == "execution_progress":
            self._record_execution(state, event)
        elif kind == "plan_ack":
            self._record_ack(state, event)
        elif kind == "advance_clock":
            if self.mode != "demo":
                raise PlanningError("The clock control is available in demo mode.", 409)
            scenario["now"] += _number(event.get("minutes"), 0.1, 180) * 60
        else:
            shipment_id = event.get("shipmentId")
            shipment = _lookup(scenario["shipments"], shipment_id)
            if kind == "plan_locked":
                if "expectedRevision" in event and event["expectedRevision"] != state["revision"]:
                    raise PlanningError("The plan has changed. Review it before locking.", 409)
                plan = next((item for item in _active_plan(state["baseline"])["plans"] if item["shipmentId"] == shipment_id), None)
                if not plan:
                    raise PlanningError("There is no feasible plan to lock for this shipment.", 409)
                state["locked"][shipment_id] = deepcopy(plan)
            elif kind == "inbound_eta_updated":
                shipment["inboundDelayMinutes"] = _number(event.get("delayMinutes"), 0, 360)
            elif kind == "inbound_started":
                assigned = next((row for row in _active_plan(state["baseline"])["plans"] if row["shipmentId"] == shipment_id), {})
                if not shipment.get("inboundVehicleId") and assigned.get("inboundVehicleId"):
                    shipment["inboundVehicleId"] = assigned["inboundVehicleId"]
                if not shipment.get("hubId") and assigned.get("hubId"):
                    shipment["hubId"] = assigned["hubId"]
                route_id = _identifier(event.get("routeId"))
                route = _lookup(scenario["routes"], route_id)
                if (route["fromId"], route["toId"]) != (shipment["originId"], shipment.get("hubId")):
                    raise PlanningError("The inbound route must connect the origin and transfer hub.")
                shipment["inboundStartedAt"] = _instant(event.get("at", scenario["now"]))
                shipment["inboundRouteId"] = route_id
            elif kind == "cargo_ready":
                assigned = next((row for row in _active_plan(state["baseline"])["plans"] if row["shipmentId"] == shipment_id), {})
                if not shipment.get("hubId"):
                    if not assigned.get("hubId"):
                        raise PlanningError("Choose the observed cargo hub before reporting readiness.", 409)
                    shipment["hubId"] = assigned["hubId"]
                shipment["cargoReadyAt"] = _instant(event.get("at", scenario["now"]))

    def _plan(self, state, reason, *, kind, at, event_id=None):
        prior = _active_plan(state["baseline"])
        result = compare_strategies(state["scenario"], locked=tuple(state["locked"].values()), previous=prior["plans"])
        current = _active_plan(result)
        changed = _plan_signature(prior) != _plan_signature(current)
        if changed:
            state["previousPlan"] = prior
            state["revision"] += 1
            state["issuedPlans"][str(state["revision"])] = deepcopy(current["plans"])
            if len(state["issuedPlans"]) > 40:
                earliest = str(min(map(int, state["issuedPlans"])))
                del state["issuedPlans"][earliest]
        state["baseline"] = result
        state["reason"] = reason
        state["history"].append({"type": kind, "reason": reason, "at": at, "revision": state["revision"],
                                 "changed": changed, "eventId": event_id})
        state["history"] = state["history"][-80:]
        return changed

    def apply(self, event, *, observed_at=None):
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(kind, str) or kind not in _DETAILS or kind == "planning_clock":
            raise PlanningError("The business event type is unknown.")
        event_id = _identifier(event.get("eventId"))
        fingerprint = sha256(_canonical_event(event).encode("ascii")).hexdigest()
        with self._lock:
            if previous := self._state["receipts"].get(event_id):
                if previous != fingerprint:
                    raise PlanningError("This event ID was already used with a different payload.", 409)
                return self.view()
            state = deepcopy(self._state)
            if "at" not in event and observed_at is not None:
                event = {**event, "at": _instant(observed_at)}
            if kind != "plan_ack" and "at" in event and (self.mode in ("live", "simulation") or kind == "execution_progress"):
                state["scenario"]["now"] = max(state["scenario"]["now"], _instant(event["at"]))
            self._update_event(state, event)
            if kind != "plan_ack":
                self._plan(state, _DETAILS[kind], kind=kind, at=state["scenario"]["now"], event_id=event_id)
            state["receipts"][event_id] = fingerprint
            self._save(state)
            known = {route["id"] for route in self._initial_routes}
            self._initial_routes.extend(deepcopy(route) for route in state["scenario"]["routes"] if route["id"] not in known)
            if kind == "vehicle_updated" and "fuelPercent" in event:
                self._pending_fuel.pop(event["vehicleId"], None)
            if kind == "execution_progress" and event.get("vehicleId"):
                self._pending_positions.pop(event["vehicleId"], None)
            if kind == "vehicle_updated" and "siteId" in event:
                self._pending_positions.pop(event["vehicleId"], None)
            if kind in {"inbound_eta_updated", "cargo_ready"}:
                self._pending_eta.pop(event["shipmentId"], None)
            return self.view()

    def _update_telemetry(self, event, seconds, vehicle):
        vehicle_id = event["vehicleId"]
        row = self._telemetry.setdefault(vehicle_id, {"observedFuelLiters": 0.0, "fuelCoverageSeconds": 0.0})
        if seconds <= row.get("observedAt", float("-inf")):
            return None
        previous = self._fuel_samples.get(vehicle_id)
        rate = event.get("fuelConsumptionLph")
        odometer = event.get("odometerKm")
        if previous and rate is not None and previous[1] is not None:
            elapsed = seconds - previous[0]
            reset = odometer is not None and previous[2] is not None and odometer < previous[2]
            if 0 < elapsed <= 30 and not reset:
                row["observedFuelLiters"] += (rate + previous[1]) / 2 * elapsed / 3600
                row["fuelCoverageSeconds"] += elapsed
        self._fuel_samples[vehicle_id] = (seconds, rate, odometer)
        fuel_percent = event.get("fuelLevelPct")
        row.update({
            "vehicleId": vehicle_id, "observedAt": seconds, "latitude": event["latitude"], "longitude": event["longitude"], "trusted": True,
            "status": _vehicle_status(event),
            "speedKmh": event.get("speedKmh"), "fuelPercent": fuel_percent, "odometerKm": odometer,
            "remainingFuelLiters": round(vehicle["tankLiters"] * fuel_percent / 100, 4) if fuel_percent is not None else None,
        })
        return row

    def _eta(self, shipment, route, event, now):
        points = route.get("coordinates", ())
        segments = [(a, b, distance_m({"latitude": a[0], "longitude": a[1]}, {"latitude": b[0], "longitude": b[1]}))
                    for a, b in zip(points, points[1:])]
        if not segments or not (length := sum(segment[2] for segment in segments)):
            return None
        index = min(range(len(segments)), key=lambda i: _segment_distance(event, *segments[i][:2]))
        first, last, segment_length = segments[index]
        if _segment_distance(event, first, last) > 2000:
            return None
        first_distance = distance_m(event, {"latitude": first[0], "longitude": first[1]})
        last_distance = distance_m(event, {"latitude": last[0], "longitude": last[1]})
        progress = first_distance / (first_distance + last_distance) if first_distance + last_distance else 0
        travelled = sum(segment[2] for segment in segments[:index]) + segment_length * progress
        base_minutes = route["durationMinutes"]
        eta = now + base_minutes * 60 * (1 - travelled / length)
        return max(0.0, (eta - shipment["inboundStartedAt"]) / 60 - base_minutes)

    def _learned_routes(self, scenario, now):
        types = {vehicle.get("vehicleType") for vehicle in scenario["vehicles"]}
        if len(types) != 1:
            return None
        kind, = types
        current = {route["id"]: route for route in scenario["routes"]}
        threshold = scenario.get("policy", {}).get("improvementThreshold", 0.5)
        rows = []
        changed = False
        for baseline in self._initial_routes:
            estimate = self._learner.estimate(baseline, vehicle_type=kind, departure_at=now, now_seconds=now)
            old = current.get(baseline["id"], baseline)
            # Keep conservative input whenever no comparable numeric estimate is available.
            pairs = [(estimate.get(key), old.get(key)) for key in ("fuelLiters", "durationMinutes")]
            material = any(left is not None and right is not None and abs(left - right) >= threshold
                           for left, right in pairs)
            material |= any(left is not None and right is None for left, right in pairs)
            evidence = estimate.get("roadEvidence", {})
            if material and (evidence.get("sampleCount") or old.get("roadEvidence")):
                rows.append({**estimate, **({"available": old["available"]} if "available" in old else {})})
                changed = True
            else:
                rows.append(old)
        return rows if changed else None

    @staticmethod
    def _position(scenario, location, at):
        radius = scenario.get("policy", {}).get("positionSiteRadiusM", 350)
        nearby = min(
            ((distance_m(location, site), site["id"]) for site in scenario["sites"]), default=(float("inf"), None),
        )
        return {
            "latitude": location["latitude"], "longitude": location["longitude"], "observedAt": at,
            "siteId": nearby[1] if nearby[0] <= radius else None,
        }

    def observe(self, event, quality):
        """Use only trusted samples and debounce small changes between planning runs."""
        with self._lock:
            scenario = self._state["scenario"]
            vehicle_id = event["vehicleId"]
            if quality["accepted"] and not quality["trusted"]:
                self._fuel_samples.pop(vehicle_id, None)
            if not quality["trusted"] or not quality["accepted"]:
                return False
            vehicle = next((row for row in scenario["vehicles"] if row["id"] == vehicle_id), None)
            if vehicle is None:
                return False
            seconds = parse_timestamp(event["timestamp"])
            previous_observed_fuel = self._telemetry.get(vehicle_id, {}).get("fuelPercent")
            observed = self._update_telemetry(event, seconds, vehicle)
            if observed is None:
                return False
            self._learner.observe(event, quality, vehicle_type=vehicle.get("vehicleType") or event.get("assetType"))
            if self.mode not in ("live", "simulation"):
                return False

            policy = scenario.get("policy", {})
            minimum = policy.get("minReplanSeconds", 45)
            if not vehicle.get("currentShipmentId") and seconds >= scenario["now"] - policy.get("telemetryFreshSeconds", 60):
                position = self._position(scenario, event, seconds)
                observed.update(siteId=position["siteId"], trusted=True)
                known = vehicle.get("position", {}).get("siteId", vehicle["siteId"])
                if known != position["siteId"]:
                    self._pending_positions[vehicle_id] = position
                else:
                    self._pending_positions.pop(vehicle_id, None)
            plan = _active_plan(self._state["baseline"])
            uses = (leg for row in plan["plans"] for leg in row.get("vehicleReservations", ())
                    if leg.get("vehicleId") == vehicle_id and leg["endAt"] > seconds)
            used = sum(leg["fuelLiters"] * min(1, (leg["endAt"] - seconds) / max(1, leg["endAt"] - leg["startAt"]))
                       if self.mode == "simulation" else leg["fuelLiters"] for leg in uses)
            fuel = observed["fuelPercent"]
            available = observed["remainingFuelLiters"]
            previous = _fuel_left(vehicle)
            floor = vehicle["reserveLiters"] + used
            critical = available is not None and (
                previous is None or (available < floor <= previous) or (previous < floor <= available)
            )
            reference_fuel = previous_observed_fuel if self.mode == "simulation" else vehicle.get("fuelPercent")
            changed_fuel = reference_fuel is not None and fuel is not None and abs(fuel - reference_fuel) >= 2
            if fuel is not None and (critical or changed_fuel):
                self._pending_fuel[vehicle_id] = fuel
            elif fuel is not None:
                self._pending_fuel.pop(vehicle_id, None)

            for shipment in scenario["shipments"]:
                if shipment.get("inboundVehicleId") != vehicle_id or "inboundStartedAt" not in shipment or "cargoReadyAt" in shipment:
                    continue
                route = next((row for row in scenario["routes"] if row["id"] == shipment.get("inboundRouteId")), None)
                if route and (delay := self._eta(shipment, route, event, seconds)) is not None:
                    if abs(delay - shipment.get("inboundDelayMinutes", 0)) >= policy.get("etaChangeMinutes", 2):
                        self._pending_eta[shipment["id"]] = delay
                    else:
                        self._pending_eta.pop(shipment["id"], None)

            if not critical and seconds - self._last_telemetry_plan < minimum:
                return False
            learned = None
            # Samples replay the route model in simulation. They can be shown as observations,
            # while replacing the same run's route priors would feed uncertainty back into itself.
            if self.mode == "live" and seconds - self._last_road_check >= max(minimum, 60):
                learned = self._learned_routes(scenario, seconds)
                self._last_road_check = seconds
            if not (self._pending_fuel or self._pending_eta or self._pending_positions or learned):
                return False
            state = deepcopy(self._state)
            next_scenario = state["scenario"]
            next_scenario["now"] = max(seconds, scenario["now"])
            reasons = []
            if self._pending_fuel:
                reasons.append("Fuel level updated")
                for row in next_scenario["vehicles"]:
                    if row["id"] in self._pending_fuel:
                        row["fuelPercent"] = self._pending_fuel[row["id"]]
            if self._pending_eta:
                reasons.append("Inbound ETA updated")
                for shipment in next_scenario["shipments"]:
                    if shipment["id"] in self._pending_eta:
                        shipment["inboundDelayMinutes"] = self._pending_eta[shipment["id"]]
            if learned:
                reasons.append("Road costs updated")
                next_scenario["routes"] = learned
            if self._pending_positions:
                reasons.append("Trusted truck location updated")
                for row in next_scenario["vehicles"]:
                    if row["id"] in self._pending_positions and not row.get("currentShipmentId"):
                        row["position"] = self._pending_positions[row["id"]]
                self._refresh_routes(next_scenario)
            changed = self._plan(state, ", ".join(reasons), kind="telemetry_updated", at=seconds)
            self._save(state)
            self._last_telemetry_plan = seconds
            self._pending_fuel.clear()
            self._pending_eta.clear()
            self._pending_positions.clear()
            return changed

    def view(self):
        with self._lock:
            current = self._state
            scenario = current["scenario"]
            now = scenario["now"]
            baseline = current["baseline"]
            plan = _active_plan(baseline)
            types = sorted({vehicle.get("vehicleType") or "heavy_vehicle" for vehicle in scenario["vehicles"]})
            road_now = max((row["observedAt"] for row in self._telemetry.values()), default=now)
            road_stats = [
                {key: value for key, value in self._learner.estimate(
                    route, vehicle_type=kind, departure_at=now, now_seconds=max(now, road_now), include_sections=True,
                ).items() if key != "coordinates"}
                for route in self._initial_routes for kind in types
            ]
            reference = baseline["strategies"]["fastest_fixed"]
            fuel = plan["metrics"].get("fuelLiters")
            reference_fuel = reference["metrics"].get("fuelLiters")
            savings = {
                "baselineStrategy": "fastest_fixed", "fuelSavedLiters": round(reference_fuel - fuel, 4),
                "fuelSavedPct": round(100 * (reference_fuel - fuel) / reference_fuel, 2) if reference_fuel else None,
            } if fuel is not None and reference_fuel is not None else None
            configured = public_scenario(scenario)
            for shipment in configured["shipments"]:
                shipment.pop("_execution", None)
            execution = {
                identifier: {key: value for key, value in row.items() if key != "acceptedPlan"}
                for identifier, row in current["execution"].items()
            }
            return localize_legacy_planning_view(deepcopy({
                "enabled": True, "mode": self.mode, "generatedAt": iso_timestamp(now), "revision": current["revision"],
                "scenario": configured, "plan": plan, "baseline": baseline, "previousPlan": current["previousPlan"],
                "recommendationReason": current["reason"], "eventHistory": list(reversed(current["history"])), "roadStats": road_stats,
                "telemetry": self._telemetry, "lockedShipments": sorted(current["locked"]), "comparison": savings,
                "execution": execution, "completedShipments": current["executedPlans"],
                "planAcknowledgements": current["planAcknowledgements"],
            }))

    def match_road_position(self, point):
        with self._lock:
            return self._road_matching.match(point, self._state["scenario"]["routes"])


class RemotePlanning:
    mode = "remote"

    def __init__(self, *, run_id=None, state_path=None):
        if run_id is not None and (
            not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", run_id) or run_id in {".", ".."}
        ):
            raise PlanningError("The remote simulation run ID is invalid.")
        self._run_id = run_id
        self._view = None
        self._revision = None
        self._lock = RLock()
        self._road_matching = RoadPositionMatcher()
        path = Path(state_path) if state_path and run_id else None
        self._path = path.with_name(f"{path.stem}.{run_id}{path.suffix}") if path else None
        if self._path and self._path.exists():
            try:
                restored = self._parse(json.loads(self._path.read_text(encoding="utf-8")))
            except (OSError, ValueError, RecursionError):
                raise PlanningError("The stored optimization snapshot could not be restored.", 503) from None
            if restored is not None:
                self._revision, self._view = restored

    def _parse(self, envelope):
        if not isinstance(envelope, dict) or envelope.get("event_type") != "optimization_result":
            raise PlanningError("The optimization result message is invalid.")
        if self._run_id is not None and envelope.get("runId") != self._run_id:
            return None
        snapshot = envelope.get("snapshot")
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("plan"), dict) or not isinstance(snapshot.get("scenario"), dict):
            raise PlanningError("The optimization result is invalid.")
        revision = None
        if self._run_id is not None:
            if snapshot.get("runId") not in (None, self._run_id):
                return None
            revision = envelope.get("revision")
            if type(revision) is not int or revision < 0 or snapshot.get("revision", revision) != revision:
                raise PlanningError("The optimization result revision is invalid.")
            snapshot = {**snapshot, "runId": self._run_id, "revision": revision}
        return revision, deepcopy(snapshot)

    def accept(self, envelope):
        parsed = self._parse(envelope)
        if parsed is None:
            return False
        revision, snapshot = parsed
        with self._lock:
            if self._revision is not None and revision < self._revision:
                return False
            if self._path and snapshot != self._view:
                record = {"event_type": "optimization_result", "runId": self._run_id,
                          "revision": revision, "snapshot": snapshot}
                try:
                    _replace_json(self._path, record)
                except (OSError, ValueError, TypeError, RecursionError):
                    raise PlanningError("The remote optimization snapshot could not be saved.", 503) from None
            self._revision, self._view = revision, snapshot
            return True

    def view(self):
        with self._lock:
            if self._view is None:
                return {"enabled": True, "mode": "remote", "waiting": True}
            return localize_legacy_planning_view({**deepcopy(self._view), "mode": "remote", "enabled": True})

    def observe(self, event, quality):
        return False

    def match_road_position(self, point):
        with self._lock:
            routes = self._view["scenario"].get("routes", ()) if self._view else ()
            return self._road_matching.match(point, routes)
