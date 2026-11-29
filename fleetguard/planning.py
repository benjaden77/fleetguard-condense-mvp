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
    shipments = scenario["shipments"]
    origins = {vehicle["siteId"] for vehicle in scenario["vehicles"]}
    origins.update(order["destinationId"] for order in shipments)
    pairs = {(site, order["hubId"]) for site in origins for order in shipments if site != order["hubId"]}
    for shipment in shipments:
        pairs.update({(shipment["originId"], shipment["hubId"]), (shipment["hubId"], shipment["destinationId"])})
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
        return RemotePlanning()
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
    return (
        plan["feasible"],
        tuple((row["shipmentId"], row.get("inboundRouteId"), row.get("outboundRouteId"), row.get("outboundVehicleId"),
               row.get("loadStartAt"), row.get("arrivalAt"), row.get("locked")) for row in plan["plans"]),
        tuple((row["code"], row.get("shipmentId")) for row in plan["diagnostics"]),
    )


class PlanningSession:
    def __init__(self, scenario, *, mode="demo", state_path=None, provider=None):
        self.mode = mode
        self._lock = RLock()
        self._learner = RoadCostModel()
        self._telemetry = {}
        self._fuel_samples = {}
        self._provider = provider or RouteProvider()
        self._new_route_provider = RouteProvider("demo") if mode == "demo" and self._provider.mode == "offline" else self._provider
        self._road_matching = RoadPositionMatcher()
        self._last_telemetry_plan = float("-inf")
        self._pending_fuel = {}
        self._pending_eta = {}
        self._last_road_check = float("-inf")
        self._path = Path(state_path) if state_path else None
        if self._path and self._path.is_file():
            self._state = json.loads(self._path.read_text(encoding="utf-8"))
            if mode == "demo" and "vehicleProfile" in scenario:
                self._state["scenario"].setdefault("vehicleProfile", deepcopy(scenario["vehicleProfile"]))
        else:
            scenario = deepcopy(scenario)
            if self._provider.mode == "ors":
                prepare_routes(scenario, self._provider, demo=mode == "demo", refresh=True)
            baseline = compare_strategies(scenario)
            self._state = {
                "scenario": scenario, "baseline": baseline, "locked": {}, "history": [], "receipts": {},
                "revision": 1, "previousPlan": None, "reason": baseline["recommendationReason"],
            }
            self._save(self._state)
        self._initial_routes = deepcopy(self._state["scenario"]["routes"])

    def _save(self, state):
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self._path.parent, delete=False) as file:
                    temporary = Path(file.name)
                    json.dump(state, file, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
                    file.flush()
                    os.fsync(file.fileno())
                temporary.replace(self._path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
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
    def _shipments(state, event):
        scenario = state["scenario"]
        source = event.get("shipment")
        if not isinstance(source, dict):
            raise PlanningError("Shipment details are required.")
        if len(scenario["shipments"]) >= 4:
            raise PlanningError("This planner supports up to four simultaneous shipments.", 409)
        identifier = _identifier(source.get("id"))
        if any(row["id"] == identifier for row in scenario["shipments"]):
            raise PlanningError("The shipment ID already exists.", 409)
        shipment = {key: _identifier(source.get(key)) for key in (
            "id", "originId", "hubId", "destinationId", "inboundVehicleId",
        )}
        if len({shipment["originId"], shipment["hubId"], shipment["destinationId"]}) != 3:
            raise PlanningError("Choose distinct origin, transfer hub, and destination sites.")
        for key in ("originId", "destinationId"):
            _lookup(scenario["sites"], shipment[key])
        _lookup(scenario["hubs"], shipment["hubId"])
        _lookup(scenario["vehicles"], shipment["inboundVehicleId"])
        shipment["cargoKg"] = _number(source.get("cargoKg"), 1, 50000)
        shipment["priority"] = _number(source.get("priority", 1), 1, 10)
        if "requiresTransfer" in source:
            if type(source["requiresTransfer"]) is not bool:
                raise PlanningError("requiresTransfer must be a Boolean.")
            shipment["requiresTransfer"] = source["requiresTransfer"]
        shipment["releaseAt"] = _instant(source.get("releaseAt"))
        shipment["deadlineAt"] = _instant(source.get("deadlineAt"))
        if shipment["deadlineAt"] <= shipment["releaseAt"]:
            raise PlanningError("The delivery deadline must be later than release time.")
        scenario["shipments"].append(shipment)

    def _update_event(self, state, event):
        kind = event["type"]
        scenario = state["scenario"]
        if kind == "site_configured":
            self._configure_site(scenario, event.get("site"))
        elif kind == "shipment_created":
            self._shipments(state, event)
            prepare_routes(scenario, self._new_route_provider, demo=self.mode == "demo")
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
                prepare_routes(scenario, self._new_route_provider, demo=self.mode == "demo")
            if not {"available", "fuelPercent", "availableAt", "siteId"} & event.keys():
                raise PlanningError("Provide at least one vehicle update.")
        elif kind == "dock_updated":
            hub = _lookup(scenario["hubs"], event.get("hubId"))
            dock = _lookup(hub["docks"], event.get("dockId"))
            dock["availableAt"] = _instant(event.get("availableAt"))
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
                route_id = _identifier(event.get("routeId"))
                route = _lookup(scenario["routes"], route_id)
                if (route["fromId"], route["toId"]) != (shipment["originId"], shipment["hubId"]):
                    raise PlanningError("The inbound route must connect the origin and transfer hub.")
                shipment["inboundStartedAt"] = _instant(event.get("at", scenario["now"]))
                shipment["inboundRouteId"] = route_id
            elif kind == "cargo_ready":
                shipment["cargoReadyAt"] = _instant(event.get("at", scenario["now"]))

    def _plan(self, state, reason, *, kind, at, event_id=None):
        prior = _active_plan(state["baseline"])
        result = compare_strategies(state["scenario"], locked=tuple(state["locked"].values()), previous=prior["plans"])
        current = _active_plan(result)
        changed = _plan_signature(prior) != _plan_signature(current)
        if changed:
            state["previousPlan"] = prior
            state["revision"] += 1
        state["baseline"] = result
        state["reason"] = reason
        state["history"].append({"type": kind, "reason": reason, "at": at, "revision": state["revision"],
                                 "changed": changed, "eventId": event_id})
        state["history"] = state["history"][-80:]
        return changed

    def apply(self, event):
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(kind, str) or kind not in _DETAILS:
            raise PlanningError("The business event type is unknown.")
        event_id = _identifier(event.get("eventId"))
        fingerprint = sha256(_canonical_event(event).encode("ascii")).hexdigest()
        with self._lock:
            if previous := self._state["receipts"].get(event_id):
                if previous != fingerprint:
                    raise PlanningError("This event ID was already used with a different payload.", 409)
                return self.view()
            state = deepcopy(self._state)
            if "at" in event and self.mode == "live":
                state["scenario"]["now"] = max(state["scenario"]["now"], _instant(event["at"]))
            self._update_event(state, event)
            self._plan(state, _DETAILS[kind], kind=kind, at=state["scenario"]["now"], event_id=event_id)
            state["receipts"][event_id] = fingerprint
            self._save(state)
            known = {route["id"] for route in self._initial_routes}
            self._initial_routes.extend(deepcopy(route) for route in state["scenario"]["routes"] if route["id"] not in known)
            if kind == "vehicle_updated" and "fuelPercent" in event:
                self._pending_fuel.pop(event["vehicleId"], None)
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
            "vehicleId": vehicle_id, "observedAt": seconds, "latitude": event["latitude"], "longitude": event["longitude"],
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
                rows.append(estimate)
                changed = True
            else:
                rows.append(old)
        return rows if changed else None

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
            observed = self._update_telemetry(event, seconds, vehicle)
            if observed is None:
                return False
            self._learner.observe(event, quality, vehicle_type=vehicle.get("vehicleType") or event.get("assetType"))
            if self.mode != "live":
                return False

            policy = scenario.get("policy", {})
            minimum = policy.get("minReplanSeconds", 45)
            plan = _active_plan(self._state["baseline"])
            used = sum(leg["fuelLiters"] for row in plan["plans"] for leg in row.get("vehicleReservations", ())
                       if leg.get("vehicleId") == vehicle_id and leg["endAt"] > seconds)
            fuel = observed["fuelPercent"]
            available = observed["remainingFuelLiters"]
            previous = _fuel_left(vehicle)
            floor = vehicle["reserveLiters"] + used
            critical = available is not None and (
                previous is None or (available < floor <= previous) or (previous < floor <= available)
            )
            if fuel is not None and (critical or abs(fuel - (vehicle.get("fuelPercent") or 0)) >= 2):
                self._pending_fuel[vehicle_id] = fuel
            elif fuel is not None:
                self._pending_fuel.pop(vehicle_id, None)

            for shipment in scenario["shipments"]:
                if shipment["inboundVehicleId"] != vehicle_id or "inboundStartedAt" not in shipment or "cargoReadyAt" in shipment:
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
            if seconds - self._last_road_check >= max(minimum, 60):
                learned = self._learned_routes(scenario, seconds)
                self._last_road_check = seconds
            if not (self._pending_fuel or self._pending_eta or learned):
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
            changed = self._plan(state, ", ".join(reasons), kind="telemetry_updated", at=seconds)
            self._save(state)
            self._last_telemetry_plan = seconds
            self._pending_fuel.clear()
            self._pending_eta.clear()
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
            return localize_legacy_planning_view(deepcopy({
                "enabled": True, "mode": self.mode, "generatedAt": iso_timestamp(now), "revision": current["revision"],
                "scenario": public_scenario(scenario), "plan": plan, "baseline": baseline, "previousPlan": current["previousPlan"],
                "recommendationReason": current["reason"], "eventHistory": list(reversed(current["history"])), "roadStats": road_stats,
                "telemetry": self._telemetry, "lockedShipments": sorted(current["locked"]), "comparison": savings,
            }))

    def match_road_position(self, point):
        with self._lock:
            return self._road_matching.match(point, self._state["scenario"]["routes"])


class RemotePlanning:
    mode = "remote"

    def __init__(self):
        self._view = None
        self._lock = RLock()
        self._road_matching = RoadPositionMatcher()

    def accept(self, envelope):
        if not isinstance(envelope, dict) or envelope.get("event_type") != "optimization_result":
            raise PlanningError("The optimization result message is invalid.")
        snapshot = envelope.get("snapshot")
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("plan"), dict) or not isinstance(snapshot.get("scenario"), dict):
            raise PlanningError("The optimization result is invalid.")
        with self._lock:
            self._view = snapshot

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
