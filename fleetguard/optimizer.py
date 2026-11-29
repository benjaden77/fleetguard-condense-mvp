"""Bounded joint search over HGV routes, truck movements and hub dock reservations."""

from collections import defaultdict
from dataclasses import dataclass


STRATEGIES = ("fastest_fixed", "eco_fixed", "fastest_dynamic", "eco_independent", "joint")
_WEIGHT_DEFAULTS = {"fuel": 1.6, "vehicleHour": 18, "cargoWaitHour": 12, "transfer": 1, "planChange": 3}
_METRIC_KEYS = (
    "inboundFuelLiters", "inboundRepositionFuelLiters", "repositionFuelLiters", "outboundFuelLiters", "movingFuelLiters", "idleFuelLiters",
    "fuelLiters", "distanceKm", "emptyDistanceKm", "inboundEmptyDistanceKm", "driveMinutes", "vehicleWaitMinutes", "cargoWaitMinutes",
    "waitMinutes", "handlingMinutes", "transfers", "planChanges", "totalCost",
)
_EPS = 1e-6
_REASONS = {
    "inbound_unavailable": "The assigned inbound truck cannot start or continue its shipment from the specified origin.",
    "outbound_unavailable": "No eligible truck is available for onward pickup.",
    "position_unroutable": "A fresh truck position is offsite. A verified road connection is required.",
    "route_unavailable": "The required road candidates are unavailable.",
    "missing_route": "No route candidate covers a required movement.",
    "hgv_or_payload_restriction": "Road HGV eligibility or cargo restrictions exclude candidates.",
    "transfer_required": "The shipment requires an outbound vehicle different from its inbound truck.",
    "payload_exceeded": "Vehicle payload is below shipment cargo weight.",
    "fuel_unknown": "A required vehicle fuel level is unknown.",
    "insufficient_fuel": "Projected fuel falls below the required reserve.",
    "no_docks": "The transfer hub has no usable docks.",
    "deadline_exceeded": "Buffered delivery ETA exceeds the shipment deadline.",
    "transfer_slack_exceeded": "A slower inbound route would delay delivery on the same feasible connection.",
    "execution_conflict": "A verified execution commitment conflicts with the current forecast or resource safety constraints.",
    "locked_conflict": "A locked movement or dock booking conflicts with current resources or deadline.",
    "search_limit": "Candidate budget reached. Feasibility and optimality beyond examined choices are unknown.",
    "joint_resource_conflict": "No complete schedule within the model satisfied all vehicle and hub constraints.",
}


class OptimizationError(ValueError):
    """An optimization request is outside the supported solver schema."""


class _Limit(Exception):
    pass


@dataclass(frozen=True)
class _Truck:
    site: str | None
    at: float
    fuel: float | None
    current: str | None
    scheduled: bool = False


@dataclass(frozen=True)
class _Inbound:
    vehicle: str
    route: dict | None
    depart: float | None
    arrive: float | None
    dock: str | None
    unload_start: float | None
    ready: float
    distance: float = 0
    drive: float = 0
    moving_fuel: float = 0
    idle_fuel: float = 0
    reposition: dict | None = None
    reposition_depart: float | None = None
    origin_arrive: float | None = None
    reposition_fraction: float = 1
    completed: bool = False

    @property
    def reposition_fuel(self):
        return self.reposition["fuelLiters"] * self.reposition_fraction if self.reposition else 0

    @property
    def reposition_distance(self):
        return self.reposition["distanceKm"] * self.reposition_fraction if self.reposition else 0

    @property
    def wait(self):
        return (self.unload_start - self.arrive) / 60 if self.dock is not None else 0

    @property
    def handling(self):
        return (self.ready - self.unload_start) / 60 if self.dock is not None else 0


def _number(value, name, *, minimum=0, maximum=1e12, optional=False):
    if value is None and optional:
        return None
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise OptimizationError(f"{name} must be a finite number within its allowed range")
    return float(value)


def _timestamp(value, name, *, optional=False):
    return _number(value, name, minimum=-62_135_596_800, maximum=253_402_300_799, optional=optional)


def _identifier(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        raise OptimizationError(f"{name} must be a nonempty identifier")
    return value


def _indexed(items, name, limit, *, allow_empty=False):
    if not isinstance(items, (list, tuple)) or len(items) > limit or (not allow_empty and not items):
        raise OptimizationError(f"{name} must contain {'at most' if allow_empty else '1 to'} {limit} records")
    result = {}
    for row in items:
        if not isinstance(row, dict):
            raise OptimizationError(f"{name} records must be objects")
        identifier = _identifier(row.get("id"), f"{name}.id")
        if identifier in result:
            raise OptimizationError(f"{name} IDs must be unique")
        result[identifier] = row.copy()
    return result


def _duration(route):
    return 60 * (route["durationMinutes"] + route["uncertaintyMinutes"]) if route else 0


def _dock_slot(calendars, key, start, seconds):
    for begin, end in calendars.get(key, ()):
        if start + seconds <= begin + _EPS:
            break
        start = max(start, end)
    return start


def _book(calendars, key, start, end):
    result = calendars.copy()
    result[key] = tuple(sorted((*calendars.get(key, ()), (start, end))))
    return result


def _reservation(vehicle, start_site, end_site, begin, end, fuel):
    return {
        "vehicleId": vehicle, "startSiteId": start_site, "endSiteId": end_site,
        "startAt": begin, "endAt": end, "fuelLiters": fuel,
    }


def _dock_use(hub, dock, start, end, activity):
    return {"hubId": hub, "dockId": dock, "startAt": start, "endAt": end, "activity": activity}


def _cost(metrics, weights):
    hours = (metrics["driveMinutes"] + metrics["vehicleWaitMinutes"] + metrics["handlingMinutes"]) / 60
    return (
        weights["fuel"] * metrics["fuelLiters"] + weights["vehicleHour"] * hours
        + weights["cargoWaitHour"] * metrics["cargoWaitMinutes"] / 60
        + weights["transfer"] * metrics["transfers"] + weights["planChange"] * metrics["planChanges"]
    )


def _round_metrics(metrics):
    return {key: round(value, 4) for key, value in metrics.items()}


class _Search:
    def __init__(self, scenario, strategy, previous):
        if not isinstance(scenario, dict) or strategy not in STRATEGIES:
            raise OptimizationError("Unknown scenario or optimization strategy")
        self.strategy = strategy
        self.now = _timestamp(scenario.get("now"), "now")
        shipments = _indexed(scenario.get("shipments"), "shipments", 200, allow_empty=True)
        self.shipments = {key: row for key, row in shipments.items() if row.get("status") not in ("cancelled", "delivered")}
        if len(self.shipments) > 8:
            raise OptimizationError("The search supports up to eight active shipments")
        self.vehicles = _indexed(scenario.get("vehicles"), "vehicles", 40)
        self.hubs = _indexed(scenario.get("hubs"), "hubs", 10)
        self.docks = {}
        self.dock_rules = {}
        self.routes = {}
        self.pairs = defaultdict(list)
        self.reasons = set()
        self.nodes = 0
        self.previous = {plan["shipmentId"]: plan for plan in previous}
        self._load_routes(scenario)
        self._load_hubs()
        self._load_shipments()
        self._load_trucks()
        policy = scenario.get("policy", {})
        if not isinstance(policy, dict) or not isinstance(policy.get("weights", {}), dict):
            raise OptimizationError("policy and policy.weights must be objects")
        self.weights = {
            key: _number(policy.get("weights", {}).get(key, default), f"policy.weights.{key}")
            for key, default in _WEIGHT_DEFAULTS.items()
        }
        self.buffer = 60 * _number(policy.get("bufferMinutes", 0), "policy.bufferMinutes")
        self.idle_rate = _number(policy.get("idleFuelLph", 0), "policy.idleFuelLph")
        self.change_tolerance = 60 * _number(policy.get("changeToleranceMinutes", 1), "policy.changeToleranceMinutes")
        self.limit = policy.get("maxSearchNodes", 50_000)
        if type(self.limit) is not int or not 1 <= self.limit <= 200_000:
            raise OptimizationError("policy.maxSearchNodes must be between 1 and 200000")

    def _load_routes(self, scenario):
        for route_id, route in _indexed(scenario.get("routes"), "routes", 240, allow_empty=True).items():
            start = _identifier(route.get("fromId"), "route.fromId")
            end = _identifier(route.get("toId"), "route.toId")
            for key in ("distanceKm", "durationMinutes", "fuelLiters"):
                route[key] = _number(route.get(key), f"route.{key}", minimum=_EPS)
            route["uncertaintyMinutes"] = _number(route.get("uncertaintyMinutes", 0), "route.uncertaintyMinutes")
            route["maxCargoKg"] = _number(route.get("maxCargoKg"), "route.maxCargoKg", optional=True)
            source = route.get("estimateSource")
            if source is not None:
                _identifier(source, "route.estimateSource")
            self.routes[route_id] = route
            self.pairs[start, end].append(route)

    def _load_hubs(self):
        for hub_id, hub in self.hubs.items():
            for activity in ("unload", "load"):
                duration = f"{activity}Minutes"
                release = f"{activity}AvailableAt"
                hub[duration] = _number(hub.get(duration), f"hub.{duration}", minimum=_EPS)
                hub[release] = _timestamp(hub[release], f"hub.{release}") if hub.get(release) is not None else self.now
            for dock_id, dock in _indexed(hub.get("docks"), "docks", 32, allow_empty=True).items():
                key = (hub_id, dock_id)
                role = dock.get("role", "both")
                if role not in ("load", "unload", "both"):
                    raise OptimizationError("Dock role must be load, unload, or both")
                self.dock_rules[key] = (role, _number(
                    dock.get("handlingMinutes"), "dock.handlingMinutes", minimum=_EPS, optional=True,
                ))
                if dock.get("available", True) is True:
                    self.docks[key] = _timestamp(dock.get("availableAt", self.now), "dock.availableAt")

    def _dock_duration(self, hub, dock, activity):
        _, duration = self.dock_rules[hub, dock]
        return 60 * (duration if duration is not None else self.hubs[hub][f"{activity}Minutes"])

    def _load_shipments(self):
        for shipment in self.shipments.values():
            for field in ("originId", "destinationId"):
                _identifier(shipment.get(field), f"shipment.{field}")
            for field, allowed in (("hubId", self.hubs), ("inboundVehicleId", self.vehicles)):
                value = shipment.get(field)
                if value is not None and _identifier(value, f"shipment.{field}") not in allowed:
                    raise OptimizationError("Shipment hub or inbound vehicle is unknown")
                shipment[field] = value
            if shipment["originId"] == shipment["destinationId"] or shipment["hubId"] in (
                shipment["originId"], shipment["destinationId"],
            ):
                raise OptimizationError("Shipment origin, hub and destination must be distinct")
            shipment["cargoKg"] = _number(shipment.get("cargoKg"), "shipment.cargoKg", minimum=_EPS)
            shipment["priority"] = _number(shipment.get("priority", 0), "shipment.priority")
            for field in ("releaseAt", "deadlineAt", "inboundStartedAt", "cargoReadyAt", "fixedDispatchAt"):
                shipment[field] = _timestamp(shipment.get(field), f"shipment.{field}", optional=field not in {"releaseAt", "deadlineAt"})
            if shipment["deadlineAt"] < shipment["releaseAt"]:
                raise OptimizationError("Shipment deadline must not precede release")
            started = shipment["inboundStartedAt"]
            if started is not None and shipment["cargoReadyAt"] is None:
                route_id = _identifier(shipment.get("inboundRouteId"), "shipment.inboundRouteId")
                if (route_id not in self.routes or started > self.now or started < shipment["releaseAt"]
                    or shipment["inboundVehicleId"] is None or shipment["hubId"] is None):
                    raise OptimizationError("An in-progress shipment needs an existing route and past actual start time")
            shipment["inboundDelayMinutes"] = _number(shipment.get("inboundDelayMinutes", 0), "shipment.inboundDelayMinutes")
            shipment["requiresTransfer"] = shipment.get("requiresTransfer", False)
            if type(shipment["requiresTransfer"]) is not bool:
                raise OptimizationError("shipment.requiresTransfer must be a boolean")
            if shipment.get("outboundVehicleId") is not None:
                _identifier(shipment["outboundVehicleId"], "shipment.outboundVehicleId")

    def _load_trucks(self):
        self.trucks = {}
        for truck_id, truck in self.vehicles.items():
            site = _identifier(truck.get("siteId"), "vehicle.siteId")
            position = truck.get("position")
            if isinstance(position, dict) and "siteId" in position:
                site = position["siteId"]
                if site is not None:
                    _identifier(site, "vehicle.position.siteId")
            capacity = _number(truck.get("tankLiters"), "vehicle.tankLiters", minimum=_EPS)
            percent = _number(truck.get("fuelPercent"), "vehicle.fuelPercent", maximum=100, optional=True)
            truck["reserveLiters"] = _number(truck.get("reserveLiters"), "vehicle.reserveLiters", maximum=capacity)
            truck["payloadKg"] = _number(truck.get("payloadKg"), "vehicle.payloadKg")
            truck["availableAt"] = _timestamp(truck.get("availableAt", self.now), "vehicle.availableAt")
            self.trucks[truck_id] = _Truck(
                site, truck["availableAt"], capacity * percent / 100 if percent is not None else None,
                truck.get("currentShipmentId"),
            )

    def visit(self):
        if self.nodes >= self.limit:
            raise _Limit
        self.nodes += 1

    def reject(self, shipment, code, *, record=True):
        if record:
            self.reasons.add((shipment["id"] if shipment else None, code))
        return None

    def routes_for(self, shipment, start, end, *, empty=False, required_id=None):
        if start is None:
            self.reject(shipment, "position_unroutable")
            return []
        if start == end and empty:
            return [None]
        options = self.pairs.get((start, end), ())
        if required_id is not None:
            options = [item for item in options if item["id"] == required_id]
        if not options:
            self.reject(shipment, "missing_route")
            return []
        open_options = [route for route in options if route.get("available", True) is True or required_id is not None]
        if not open_options:
            self.reject(shipment, "route_unavailable")
            return []
        cargo = 0 if empty else shipment["cargoKg"]
        allowed = [item for item in open_options if item.get("hgvAllowed") is True and
                   (item["maxCargoKg"] is None or item["maxCargoKg"] >= cargo)]
        if not allowed:
            self.reject(shipment, "hgv_or_payload_restriction")
            return []
        fastest = lambda route: (_duration(route), route["fuelLiters"], route["id"])
        eco = lambda route: (route["fuelLiters"], _duration(route), route["id"])
        if self.strategy == "joint":
            return sorted(allowed, key=fastest)
        return [min(allowed, key=eco if self.strategy.startswith("eco") else fastest)]

    def reserve(self, shipment, truck_id, truck, fuel, *, record=True):
        if truck.fuel is None:
            return self.reject(shipment, "fuel_unknown", record=record)
        result = truck.fuel - fuel
        if result + _EPS < self.vehicles[truck_id]["reserveLiters"]:
            return self.reject(shipment, "insufficient_fuel", record=record)
        return max(0, result)


    def inbound(self, shipment, truck, route, hub, dock, calendars, reposition=None):
        vehicle = shipment["inboundVehicleId"]
        execution = shipment.get("_execution", {})
        empty_start = execution.get("inbound_reposition_departed")
        empty_end = execution.get("inbound_reposition_arrived")
        loaded_end = execution.get("inbound_arrived")
        unload_start = execution.get("unload_started")
        started = shipment["inboundStartedAt"]
        if route is None:
            completed = execution.get("cargo_ready")
            return _Inbound(
                vehicle, self.routes.get(shipment.get("inboundRouteId")) if completed else None,
                started if completed else None, loaded_end["at"] if loaded_end else None,
                unload_start.get("dockId") if unload_start else None, unload_start["at"] if unload_start else None,
                shipment["cargoReadyAt"], reposition=self.routes.get(empty_start.get("routeId")) if empty_start else None,
                reposition_depart=empty_start["at"] if empty_start else None, origin_arrive=empty_end["at"] if empty_end else None,
                reposition_fraction=0, completed=True,
            )
        resource = self.vehicles[vehicle]
        if resource["payloadKg"] < shipment["cargoKg"]:
            return self.reject(shipment, "payload_exceeded")
        if truck.current not in (None, shipment["id"]):
            return self.reject(shipment, "inbound_unavailable")
        reposition_depart = origin_arrive = None
        reposition_fraction = 1
        if started is None:
            if resource.get("available") is not True:
                return self.reject(shipment, "execution_conflict" if empty_start else "inbound_unavailable")
            earliest = max(self.now, truck.at)
            travel = _duration(reposition)
            if empty_start:
                reposition_depart = empty_start["at"]
                origin_arrive = empty_end["at"] if empty_end else max(self.now, reposition_depart + travel)
                reposition_fraction = 0 if empty_end or not travel else max(0, min(1, (reposition_depart + travel - self.now) / travel))
                earliest = max(earliest, origin_arrive)
            elif reposition is not None:
                reposition_depart = max(earliest, shipment["releaseAt"] - travel)
                origin_arrive = reposition_depart + travel
                earliest = max(earliest, origin_arrive)
            depart = max(earliest, shipment["releaseAt"])
        else:
            if truck.scheduled and truck.at > started + _EPS:
                return self.reject(shipment, "inbound_unavailable")
            depart = started
            if empty_start:
                reposition = self.routes.get(empty_start.get("routeId"))
                reposition_depart = empty_start["at"]
                origin_arrive = empty_end["at"] if empty_end else None
                reposition_fraction = 0
        duration = _duration(route) + 60 * shipment["inboundDelayMinutes"]
        arrive = loaded_end["at"] if loaded_end else max(self.now, depart + duration)
        hub_settings = self.hubs[hub]
        unload_duration = self._dock_duration(hub, dock, "unload")
        if unload_start:
            unload = unload_start["at"]
            if _dock_slot(calendars, (hub, dock), unload, unload_duration) > unload + _EPS:
                return self.reject(shipment, "execution_conflict")
        else:
            unload = _dock_slot(
                calendars, (hub, dock), max(self.now, arrive, self.docks[hub, dock], hub_settings["unloadAvailableAt"]), unload_duration,
            )
        ready = max(self.now, unload + unload_duration)
        fraction = 0 if loaded_end else (
            1 if started is None else max(0, min(1, (depart + _duration(route) - self.now) / _duration(route)))
        )
        fuel = route["fuelLiters"] * fraction
        idle = self.idle_rate * max(0, (unload - max(arrive, self.now))) / 3600
        empty_fuel = reposition["fuelLiters"] * reposition_fraction if reposition else 0
        if self.reserve(shipment, vehicle, truck, fuel + idle + empty_fuel) is None:
            return None
        return _Inbound(vehicle, route, depart, arrive, dock, unload, ready,
                        route["distanceKm"] * fraction, max(0, (arrive - max(depart, self.now))) / 60, fuel, idle,
                        reposition, reposition_depart, origin_arrive, reposition_fraction)

    @staticmethod
    def inbound_truck(shipment, trucks, inbound):
        updated = trucks.copy()
        if inbound.route is not None and not inbound.completed:
            truck = trucks[inbound.vehicle]
            updated[inbound.vehicle] = _Truck(
                shipment["hubId"], inbound.ready, truck.fuel - inbound.moving_fuel - inbound.idle_fuel - inbound.reposition_fuel, None, True,
            )
        return updated

    def plan(self, shipment, trucks, calendars, inbound, truck_id, reposition, route, load_dock, *, record=True):
        hub, destination = shipment["hubId"], shipment["destinationId"]
        moved_trucks = self.inbound_truck(shipment, trucks, inbound)
        dock_reservations = []
        vehicle_reservations = []
        if inbound.dock is not None:
            if not inbound.completed:
                calendars = _book(calendars, (hub, inbound.dock), inbound.unload_start, inbound.ready)
            dock_reservations.append(_dock_use(hub, inbound.dock, inbound.unload_start, inbound.ready, "unload"))
            start_site = inbound.reposition["fromId"] if inbound.reposition else shipment["originId"]
            vehicle_reservations.append(_reservation(
                inbound.vehicle, start_site, hub, inbound.reposition_depart if inbound.reposition else inbound.depart,
                inbound.ready, inbound.moving_fuel + inbound.idle_fuel + inbound.reposition_fuel,
            ))
        pickup = moved_trucks[truck_id]
        resource = self.vehicles[truck_id]
        execution = shipment.get("_execution", {})
        empty_start = execution.get("reposition_departed")
        empty_end = execution.get("reposition_arrived")
        fixed_load = execution.get("load_started")
        departed = execution.get("outbound_departed")
        if empty_start and empty_start["vehicleId"] != truck_id:
            empty_start = empty_end = None
        if resource.get("available") is not True or pickup.current not in (None, shipment["id"]):
            return self.reject(shipment, "outbound_unavailable", record=record)
        if resource["payloadKg"] < shipment["cargoKg"]:
            return self.reject(shipment, "payload_exceeded", record=record)
        switched = truck_id != inbound.vehicle
        buffer = self.buffer if switched else 0
        ready = max(self.now, pickup.at, shipment["releaseAt"])
        if self.strategy.endswith("_fixed") and shipment["fixedDispatchAt"] is not None:
            ready = max(ready, shipment["fixedDispatchAt"])
        travel = _duration(reposition)
        hub_settings = self.hubs[hub]
        load_seconds = self._dock_duration(hub, load_dock, "load")
        if fixed_load:
            load = fixed_load["at"]
            if _dock_slot(calendars, (hub, load_dock), load, load_seconds) > load + _EPS:
                return self.reject(shipment, "execution_conflict", record=record)
        else:
            meetup = ready + travel + buffer
            if empty_start:
                meetup = empty_end["at"] if empty_end else max(self.now, empty_start["at"] + travel)
            load = _dock_slot(calendars, (hub, load_dock), max(
                ready, meetup, inbound.ready, self.docks[hub, load_dock], hub_settings["loadAvailableAt"],
            ), load_seconds)
        dispatch = ready if self.strategy.endswith("_fixed") or not switched else max(ready, load - travel - buffer)
        hub_arrival = dispatch + travel
        if empty_start:
            dispatch = empty_start["at"]
            hub_arrival = empty_end["at"] if empty_end else max(self.now, dispatch + travel)
        if fixed_load and not empty_start:
            dispatch = hub_arrival = fixed_load["at"]
        end_load = load + load_seconds
        outbound_depart = departed["at"] if departed else max(self.now, end_load)
        delivery = max(self.now, outbound_depart + _duration(route))
        empty_fraction = 1
        if empty_start:
            empty_fraction = 0 if empty_end or not travel else max(0, min(1, (dispatch + travel - self.now) / travel))
        outbound_fraction = 1 if not departed else max(0, min(1, (delivery - self.now) / _duration(route)))
        if delivery > shipment["deadlineAt"] + _EPS:
            return self.reject(shipment, "deadline_exceeded", record=record)
        empty_fuel = reposition["fuelLiters"] * empty_fraction if reposition else 0
        pickup_wait = max(0, (load - max(hub_arrival, self.now))) / 60
        pickup_idle = self.idle_rate * pickup_wait / 60
        delivery_fuel = route["fuelLiters"] * outbound_fraction
        onward_fuel = empty_fuel + delivery_fuel + pickup_idle
        remaining = self.reserve(shipment, truck_id, pickup, onward_fuel, record=record)
        if remaining is None:
            return None
        dock_reservations.append(_dock_use(hub, load_dock, load, end_load, "load"))
        vehicle_reservations.append(_reservation(truck_id, pickup.site, destination, dispatch, delivery, onward_fuel))
        calendars = _book(calendars, (hub, load_dock), load, end_load)
        participating = {truck_id: remaining}
        if inbound.route is not None and inbound.vehicle != truck_id and not inbound.completed:
            participating[inbound.vehicle] = moved_trucks[inbound.vehicle].fuel
        result = {
            "shipmentId": shipment["id"], "inboundVehicleId": inbound.vehicle, "outboundVehicleId": truck_id,
            "originId": shipment["originId"], "hubId": hub, "destinationId": destination,
            "inboundRepositionRouteId": inbound.reposition["id"] if inbound.reposition else None,
            "inboundRepositionDepartAt": inbound.reposition_depart, "inboundOriginArriveAt": inbound.origin_arrive,
            "inboundRouteId": inbound.route["id"] if inbound.route else None,
            "repositionRouteId": reposition["id"] if reposition else None,
            "outboundRouteId": route["id"], "inboundDepartAt": inbound.depart, "hubArriveAt": inbound.arrive,
            "cargoReadyAt": inbound.ready, "unloadDockId": inbound.dock, "unloadStartAt": inbound.unload_start,
            "unloadEndAt": inbound.ready if inbound.dock is not None else None,
            "repositionDepartAt": dispatch, "outboundHubArriveAt": hub_arrival,
            "loadDockId": load_dock, "loadStartAt": load, "loadEndAt": end_load,
            "outboundDepartAt": outbound_depart, "arrivalAt": delivery, "deadlineAt": shipment["deadlineAt"],
            "slackMinutes": 0, "slackUsedMinutes": 0, "slackProtected": False,
            "bufferMinutesUsed": buffer / 60, "transferAllowed": switched, "switched": switched,
            "locked": False, "onTimeDelivery": True, "remainingFuelLiters": participating,
            "executionProtected": bool(execution),
            "fuelReserveLiters": {vehicle: self.vehicles[vehicle]["reserveLiters"] for vehicle in participating},
            "estimateSources": sorted({item.get("estimateSource") or "unspecified"
                                       for item in (inbound.reposition, inbound.route, reposition, route) if item is not None}),
            "uncertaintyMinutes": sum(item["uncertaintyMinutes"] for item in (inbound.reposition, inbound.route, reposition, route) if item is not None),
            "vehicleReservations": vehicle_reservations, "dockReservations": dock_reservations,
        }
        cargo_wait = max(0, (load - inbound.ready) / 60)
        fuel = inbound.moving_fuel + inbound.reposition_fuel + empty_fuel + delivery_fuel
        idle = inbound.idle_fuel + pickup_idle
        empty_distance = reposition["distanceKm"] * empty_fraction if reposition else 0
        metrics = {
            "inboundFuelLiters": inbound.moving_fuel, "inboundRepositionFuelLiters": inbound.reposition_fuel,
            "repositionFuelLiters": empty_fuel, "outboundFuelLiters": delivery_fuel,
            "movingFuelLiters": fuel, "idleFuelLiters": idle, "fuelLiters": fuel + idle,
            "distanceKm": inbound.distance + inbound.reposition_distance + empty_distance + route["distanceKm"] * outbound_fraction,
            "emptyDistanceKm": empty_distance + inbound.reposition_distance, "inboundEmptyDistanceKm": inbound.reposition_distance,
            "driveMinutes": inbound.drive + (
                travel * empty_fraction + _duration(route) * outbound_fraction + _duration(inbound.reposition) * inbound.reposition_fraction
            ) / 60,
            "vehicleWaitMinutes": inbound.wait + pickup_wait, "cargoWaitMinutes": cargo_wait,
            "waitMinutes": inbound.wait + pickup_wait + cargo_wait, "handlingMinutes": (0 if inbound.completed else inbound.handling)
            + max(0, end_load - max(load, self.now)) / 60,
            "transfers": int(switched), "planChanges": self.plan_changed(result),
        }
        metrics["totalCost"] = _cost(metrics, self.weights)
        result["metrics"] = metrics
        moved_trucks[truck_id] = _Truck(destination, delivery, remaining, None, True)
        return result, moved_trucks, calendars

    def plan_changed(self, current):
        old = self.previous.get(current["shipmentId"])
        if not old:
            return 0
        keys = ("hubId", "inboundVehicleId", "inboundRepositionRouteId", "inboundRouteId", "repositionRouteId",
                "outboundRouteId", "outboundVehicleId", "unloadDockId", "loadDockId")
        if any(current.get(key) != old.get(key) for key in keys):
            return 1
        return int(any(
            type(old.get(key)) in (int, float) and abs(current[key] - old[key]) > self.change_tolerance
            for key in ("repositionDepartAt", "loadStartAt", "arrivalAt")
        ))

    def candidates(self, shipment, trucks, calendars):
        hubs = [shipment["hubId"]] if shipment["hubId"] else sorted(
            hub for hub in self.hubs if hub not in (shipment["originId"], shipment["destinationId"])
        )
        inbound = [shipment["inboundVehicleId"]] if shipment["inboundVehicleId"] else sorted(trucks)
        if shipment["cargoReadyAt"] is not None and not shipment["inboundVehicleId"]:
            inbound = [None]
        for hub in hubs:
            for truck in inbound:
                resolved = {**shipment, "hubId": hub, "inboundVehicleId": truck}
                yield from self.assigned_candidates(resolved, trucks, calendars)

    def assigned_candidates(self, shipment, trucks, calendars):
        hub = shipment["hubId"]
        execution = shipment.get("_execution", {})
        fixed_load = execution.get("load_started")
        fixed_unload = execution.get("unload_started")
        departed = execution.get("outbound_departed")
        load_docks = [fixed_load["dockId"]] if fixed_load else sorted(
            dock for hub_id, dock in self.docks if hub_id == hub and self.dock_rules[hub_id, dock][0] in ("load", "both")
        )
        unload_docks = [None] if shipment["cargoReadyAt"] is not None else [fixed_unload["dockId"]] if fixed_unload else sorted(
            dock for hub_id, dock in self.docks if hub_id == hub and self.dock_rules[hub_id, dock][0] in ("unload", "both")
        )
        if not load_docks or not unload_docks:
            self.reject(shipment, "no_docks")
            return
        outbound_routes = self.routes_for(
            shipment, hub, shipment["destinationId"], required_id=departed.get("routeId") if departed else None,
        )
        inbound_routes = [None] if shipment["cargoReadyAt"] is not None else self.routes_for(
            shipment, shipment["originId"], hub,
            required_id=shipment.get("inboundRouteId") if shipment["inboundStartedAt"] is not None else None,
        )
        inbound_vehicle = shipment["inboundVehicleId"]
        committed = fixed_load or execution.get("reposition_departed")
        if committed and (fixed_load or self.vehicles[committed["vehicleId"]].get("available") is True):
            outbound_vehicles = [committed["vehicleId"]]
        elif self.strategy.endswith("_fixed") and (shipment.get("outboundVehicleId") or inbound_vehicle):
            outbound_vehicles = [shipment.get("outboundVehicleId") or inbound_vehicle]
        else:
            outbound_vehicles = sorted(trucks)
        inbound_truck = trucks.get(inbound_vehicle)
        inbound_empty = execution.get("inbound_reposition_departed")
        if shipment["cargoReadyAt"] is not None or shipment["inboundStartedAt"] is not None:
            repositioning = [None]
        elif inbound_empty:
            repositioning = [self.routes.get(inbound_empty.get("routeId"))]
        else:
            repositioning = self.routes_for(shipment, inbound_truck.site, shipment["originId"], empty=True)
        for unload_dock in unload_docks:
            for inbound_reposition in repositioning:
                yield from self.connection_options(
                    shipment, trucks, calendars, hub, unload_dock, load_docks, inbound_routes,
                    inbound_truck, inbound_reposition, outbound_routes, outbound_vehicles,
                )

    def connection_options(self, shipment, trucks, calendars, hub, unload_dock, load_docks,
                           inbound_routes, inbound_truck, inbound_reposition, outbound_routes, outbound_vehicles):
        incoming_choices = [
            choice for route in inbound_routes
            if (choice := self.inbound(shipment, inbound_truck, route, hub, unload_dock, calendars, inbound_reposition)) is not None
        ]
        if not incoming_choices:
            return
        fastest = incoming_choices[0]
        inbound_vehicle = shipment["inboundVehicleId"]
        for incoming in incoming_choices:
            moved = self.inbound_truck(shipment, trucks, incoming)
            for truck_id in outbound_vehicles:
                if shipment["requiresTransfer"] and truck_id == inbound_vehicle:
                    self.reject(shipment, "transfer_required")
                    continue
                if truck_id not in moved or self.vehicles[truck_id].get("available") is not True:
                    code = "execution_conflict" if shipment.get("_execution", {}).get("load_started") else "outbound_unavailable"
                    self.reject(shipment, code)
                    continue
                empty = shipment.get("_execution", {}).get("reposition_departed")
                if empty and empty["vehicleId"] == truck_id:
                    options = [self.routes.get(empty.get("routeId"))]
                elif shipment.get("_execution", {}).get("load_started"):
                    options = [None]
                else:
                    options = self.routes_for(shipment, moved[truck_id].site, hub, empty=True)
                for reposition in options:
                    for onward in outbound_routes:
                        for load_dock in load_docks:
                            self.visit()
                            option = self.plan(shipment, trucks, calendars, incoming, truck_id, reposition, onward, load_dock)
                            if option is None:
                                continue
                            result = option[0]
                            if self.strategy != "joint" or incoming is fastest:
                                result["slackMinutes"] = result["metrics"]["cargoWaitMinutes"]
                            else:
                                reference = self.plan(
                                    shipment, trucks, calendars, fastest, truck_id, reposition, onward, load_dock, record=False,
                                )
                                if reference is not None:
                                    anchor = reference[0]
                                    slower = incoming.ready > fastest.ready + _EPS
                                    if slower and result["arrivalAt"] > anchor["arrivalAt"] + _EPS:
                                        self.reject(shipment, "transfer_slack_exceeded")
                                        continue
                                    result["slackMinutes"] = max(0, (anchor["loadStartAt"] - fastest.ready) / 60)
                                    result["slackUsedMinutes"] = min(
                                        result["slackMinutes"], max(0, (incoming.ready - fastest.ready) / 60),
                                    )
                                    result["slackProtected"] = slower and incoming.moving_fuel < fastest.moving_fuel - _EPS
                            yield option


    def locked_resources(self, locked):
        trucks = self.trucks.copy()
        calendars = {}
        plans = []
        dock_bookings = []
        vehicle_uses = []
        known = set()
        for commitment in locked:
            try:
                identifier = commitment["shipmentId"]
                shipment = self.shipments[identifier]
                if identifier in known or commitment["arrivalAt"] > shipment["deadlineAt"] + _EPS:
                    return self.reject(shipment, "locked_conflict")
                known.add(identifier)
                if not self.locked_routes_valid(commitment, shipment):
                    return self.reject(shipment, "locked_conflict")
                dock_bookings.extend((item["startAt"], identifier, item) for item in commitment["dockReservations"])
                vehicle_uses.extend((item["startAt"], identifier, item) for item in commitment["vehicleReservations"])
                metrics = {key: commitment["metrics"].get(key, 0) for key in _METRIC_KEYS}
                metrics["planChanges"] = 0
                metrics["totalCost"] = _cost(metrics, self.weights)
                plans.append({**commitment, "locked": True, "deadlineAt": shipment["deadlineAt"], "metrics": metrics})
            except (KeyError, TypeError, ValueError):
                return self.reject(None, "locked_conflict")

        for start, identifier, use in sorted(dock_bookings, key=lambda item: item[:2]):
            if use["endAt"] <= self.now:
                continue
            key = (use["hubId"], use["dockId"])
            if key not in self.docks or self.dock_rules[key][0] not in (use["activity"], "both"):
                return self.reject(self.shipments[identifier], "locked_conflict")
            hub = self.hubs[key[0]]
            first_possible = max(self.docks[key], hub[f"{use['activity']}AvailableAt"])
            if (start >= self.now and first_possible > start + _EPS) or any(
                end > start + _EPS and begin < use["endAt"] - _EPS for begin, end in calendars.get(key, ())
            ):
                return self.reject(self.shipments[identifier], "locked_conflict")
            calendars = _book(calendars, key, start, use["endAt"])

        occupied = {}
        for start, identifier, use in sorted(vehicle_uses, key=lambda item: item[:2]):
            end = use["endAt"]
            if end <= self.now:
                continue
            vehicle = use["vehicleId"]
            truck = trucks.get(vehicle)
            shipment = self.shipments[identifier]
            if (
                truck is None or truck.current not in (None, identifier)
                or occupied.get(vehicle, float("-inf")) > start + _EPS
                or self.vehicles[vehicle]["payloadKg"] < shipment["cargoKg"]
                or (start >= self.now and (truck.at > start + _EPS or truck.site != use["startSiteId"]
                                           or self.vehicles[vehicle].get("available") is not True))
            ):
                return self.reject(shipment, "locked_conflict")
            fraction = min(1, (end - self.now) / (end - start)) if end > start else 0
            fuel = self.reserve(shipment, vehicle, truck, use["fuelLiters"] * fraction, record=False)
            if fuel is None:
                return self.reject(shipment, "locked_conflict")
            trucks[vehicle] = _Truck(use["endSiteId"], end, fuel, None, True)
            occupied[vehicle] = end
        return plans, trucks, calendars, known

    def locked_routes_valid(self, plan, shipment):
        if shipment["requiresTransfer"] and plan["inboundVehicleId"] == plan["outboundVehicleId"]:
            return False
        if plan["arrivalAt"] <= self.now:
            return True
        if shipment["cargoReadyAt"] is not None and shipment["cargoReadyAt"] > plan["loadStartAt"] + _EPS:
            return False
        legs = (
            ("inboundRepositionRouteId", "inboundRepositionDepartAt", "inboundOriginArriveAt", 0, 0),
            ("inboundRouteId", "inboundDepartAt", "hubArriveAt", shipment["cargoKg"], shipment["inboundDelayMinutes"]),
            ("repositionRouteId", "repositionDepartAt", "outboundHubArriveAt", 0, 0),
            ("outboundRouteId", "outboundDepartAt", "arrivalAt", shipment["cargoKg"], 0),
        )
        for field, start, end, cargo, delay in legs:
            route_id = plan.get(field)
            if route_id is None or plan[end] <= self.now:
                continue
            route = self.routes.get(route_id)
            if route is None or route.get("hgvAllowed") is not True or (
                plan[start] >= self.now and route.get("available", True) is not True
            ):
                return False
            if route["maxCargoKg"] is not None and route["maxCargoKg"] < cargo:
                return False
            if plan[start] + _duration(route) + delay * 60 > plan[end] + _EPS:
                return False
        return True


def _plan_order(plans):
    return sorted(plans, key=lambda plan: plan["shipmentId"])


def _rank(plans):
    return (
        round(sum(plan["metrics"]["totalCost"] for plan in plans), 9),
        sum(plan["arrivalAt"] for plan in plans),
        tuple((item["shipmentId"], item["outboundVehicleId"], item["inboundRouteId"] or "",
               item["outboundRouteId"], item["loadDockId"]) for item in _plan_order(plans)),
    )


def _greedy_rank(strategy, option):
    plan = option[0]
    earliest = plan["arrivalAt"]
    cost = plan["metrics"]["totalCost"]
    return (earliest, cost, _rank([plan])) if strategy.startswith("fastest") else (cost, earliest, _rank([plan]))


def solve(scenario, strategy="joint", locked=(), previous=()):
    """Solve the bounded candidate set. Only complete feasible schedules are executable."""
    model = _Search(scenario, strategy, previous)
    initial = model.locked_resources(locked)
    best = None
    exhausted = False
    fixed_plans = []
    if initial is not None:
        fixed_plans, trucks, calendars, locked_ids = initial
        pending = sorted(
            (shipment for shipment in model.shipments.values() if shipment["id"] not in locked_ids),
            key=lambda item: (-item["priority"], item["deadlineAt"], item["id"]),
        )

        def search(remaining, plans, current_trucks, current_calendars):
            nonlocal best
            if not remaining:
                if best is None or _rank(plans) < _rank(best):
                    best = plans
                return
            if best is not None and _rank(plans)[0] > _rank(best)[0]:
                return
            # A feasible incumbent is most useful early under the bounded budget.
            # Check tight delivery windows first, then low-cost local candidates.
            ranked = sorted(enumerate(remaining), key=lambda pair: (
                pair[1]["deadlineAt"], pair[1]["releaseAt"], -pair[1]["priority"], pair[1]["id"],
            ))
            for index, shipment in ranked:
                options = sorted(
                    model.candidates(shipment, current_trucks, current_calendars),
                    key=lambda item: (item[0]["metrics"]["totalCost"], item[0]["arrivalAt"]),
                )
                for plan, updated_trucks, updated_calendars in options:
                    search(remaining[:index] + remaining[index + 1:], [*plans, plan], updated_trucks, updated_calendars)

        try:
            if strategy == "joint":
                search(pending, fixed_plans, trucks, calendars)
            else:
                prepared = fixed_plans.copy()
                for shipment in pending:
                    choices = model.candidates(shipment, trucks, calendars)
                    option = min(choices, key=lambda item: _greedy_rank(strategy, item), default=None)
                    if option is None:
                        break
                    plan, trucks, calendars = option
                    prepared.append(plan)
                if len(prepared) == len(model.shipments):
                    best = prepared
        except _Limit:
            exhausted = True
            model.reject(None, "search_limit")

    feasible = best is not None
    plan_set = best if feasible else fixed_plans
    if not feasible and not exhausted and initial is not None:
        model.reject(None, "joint_resource_conflict")
    totals = _round_metrics({key: sum(item["metrics"][key] for item in plan_set) for key in _METRIC_KEYS})
    if not feasible:
        totals = dict.fromkeys(totals)
    totals.update({
        "shipmentCount": len(model.shipments),
        "onTimeDeliveries": len(plan_set),
        "onTimeRatePct": 100 if feasible and model.shipments else None,
    })
    diagnostic_keys = {item for item in model.reasons if not feasible or item[1] == "search_limit"}
    diagnostics = [
        {"shipmentId": identifier, "code": code, "message": _REASONS[code]}
        for identifier, code in sorted(diagnostic_keys, key=lambda pair: (pair[0] or "", pair[1]))
    ]
    plans = [{**plan, "metrics": _round_metrics(plan["metrics"])} for plan in _plan_order(plan_set)]
    return {
        "strategy": strategy, "feasible": feasible, "plans": plans, "metrics": totals, "diagnostics": diagnostics,
        "consideredPlans": model.nodes, "searchLimitHit": exhausted,
        "status": ("feasible_limited" if exhausted else "feasible") if feasible else ("undetermined" if exhausted else "infeasible"),
    }


def compare_strategies(scenario, locked=(), previous=()):
    """Evaluate the same scenario and physical constraints for every strategy."""
    locked, previous = tuple(locked), tuple(previous)
    strategies = {strategy: solve(scenario, strategy, locked, previous) for strategy in STRATEGIES}
    selected = min(
        (result for result in strategies.values() if result["feasible"]),
        key=lambda item: (item["metrics"]["totalCost"], item["strategy"] != "joint", item["strategy"]),
        default=None,
    )
    return {
        "strategies": strategies,
        "recommendedStrategy": selected["strategy"] if selected else None,
        "recommendationReason": (
            "Lowest estimated operating cost among the feasible schedules evaluated." if selected
            else "No evaluated strategy produced a complete feasible schedule."
        ),
    }
