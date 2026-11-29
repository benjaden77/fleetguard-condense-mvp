import tempfile
import unittest
from pathlib import Path

from fleetguard.optimizer import solve
from fleetguard.planning import PlanningError, PlanningSession
from fleetguard.telemetry import iso_timestamp


def _scenario():
    points = {"O": (11.9, 75.5), "S": (11.91, 75.52), "H": (11.96, 75.57), "D": (12.05, 75.66)}
    sites = [{"id": key, "latitude": lat, "longitude": lon} for key, (lat, lon) in points.items()]
    def route(identifier, start, end, minutes, fuel):
        return {"id": identifier, "fromId": start, "toId": end, "durationMinutes": minutes,
                "distanceKm": minutes, "fuelLiters": fuel, "hgvAllowed": True,
                "coordinates": [points[start], points[end]], "estimateSource": "fixture"}
    def truck(identifier, site, fuel, capacity=200):
        return {"id": identifier, "siteId": site, "available": True, "availableAt": 0,
                "tankLiters": capacity, "fuelPercent": fuel, "payloadKg": 10000, "reserveLiters": 10}
    return {
        "now": 0, "sites": sites,
        "shipments": [{"id": "ORDER", "originId": "O", "destinationId": "D", "cargoKg": 4000,
                       "releaseAt": 0, "deadlineAt": 3600, "requiresTransfer": True}],
        "vehicles": [truck("NEAR", "O", 6), truck("INBOUND", "S", 80), truck("OUTBOUND", "H", 80)],
        "hubs": [{"id": "H", "unloadMinutes": 2, "loadMinutes": 3,
                  "docks": [{"id": "U", "role": "unload"}, {"id": "L", "role": "load"}]}],
        "routes": [route("S-O", "S", "O", 4, 3), route("O-H", "O", "H", 10, 8),
                   route("O-H-ALT", "O", "H", 10, 9), route("H-D", "H", "D", 11, 7)],
    }


class PlannerPoolTests(unittest.TestCase):
    def test_automatic_hub_and_both_legs_charge_verified_inbound_empty_move(self):
        scenario = _scenario()
        result = solve(scenario)
        plan, = result["plans"]
        self.assertEqual((plan["hubId"], plan["inboundVehicleId"], plan["outboundVehicleId"]), ("H", "INBOUND", "OUTBOUND"))
        self.assertEqual(plan["inboundRepositionRouteId"], "S-O")
        self.assertEqual(plan["inboundRepositionDepartAt"], 0)
        self.assertEqual(plan["inboundOriginArriveAt"], 240)
        self.assertEqual(plan["inboundDepartAt"], 240)
        self.assertEqual(plan["metrics"]["inboundRepositionFuelLiters"], 3)
        self.assertEqual(plan["metrics"]["emptyDistanceKm"], 4)
        self.assertEqual(plan["remainingFuelLiters"]["INBOUND"], 149)

        scenario["vehicles"][1]["position"] = {"siteId": None, "latitude": 10, "longitude": 70, "observedAt": 0}
        unavailable = solve(scenario)
        self.assertFalse(unavailable["feasible"])
        self.assertIn("position_unroutable", {item["code"] for item in unavailable["diagnostics"]})

    def test_automatic_hub_uses_another_site_when_first_hub_has_no_loading_slot(self):
        scenario = _scenario()
        scenario["hubs"][0]["docks"][1]["available"] = False
        scenario["hubs"].append({"id": "H2", "unloadMinutes": 2, "loadMinutes": 3,
                                 "docks": [{"id": "H2-1", "role": "both"}]})
        scenario["vehicles"][2]["siteId"] = "H2"
        prototypes = {row["id"]: row for row in scenario["routes"]}
        scenario["routes"].extend([
            {**prototypes["O-H"], "id": "O-H2", "toId": "H2"},
            {**prototypes["H-D"], "id": "H2-D", "fromId": "H2"},
        ])
        result = solve(scenario)
        plan, = result["plans"]
        self.assertEqual(plan["hubId"], "H2")
        self.assertEqual({row["hubId"] for row in plan["dockReservations"]}, {"H2"})

    def test_unstarted_locked_empty_route_cannot_ignore_a_road_closure(self):
        scenario = _scenario()
        plan, = solve(scenario)["plans"]
        scenario["routes"][0]["available"] = False
        result = solve(scenario, locked=[plan])
        self.assertFalse(result["feasible"])
        self.assertIn("locked_conflict", {row["code"] for row in result["diagnostics"]})

    def test_update_cancel_and_retry_use_business_identity_without_transport_clock(self):
        session = PlanningSession(_scenario(), mode="simulation")
        update = {"type": "shipment_updated", "eventId": "edit", "shipmentId": "ORDER", "changes": {"cargoKg": 5000}}
        original = session.apply(update, observed_at=5)
        retry = session.apply(update, observed_at=40)
        self.assertEqual(retry["revision"], original["revision"])
        self.assertEqual(retry["scenario"]["now"], 5)
        self.assertEqual(retry["scenario"]["shipments"][0]["cargoKg"], 5000)
        ended = session.apply({"type": "shipment_cancelled", "eventId": "cancel", "shipmentId": "ORDER"}, observed_at=50)
        self.assertEqual(ended["scenario"]["shipments"][0]["cancelledAt"], 50)
        self.assertEqual(ended["plan"]["metrics"]["shipmentCount"], 0)
        self.assertEqual(ended["plan"]["plans"], [])
        self.assertFalse(session.tick(10000))

    def test_execution_uses_original_milestones_and_immutable_docks_after_closure(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "planner.json"
            session = PlanningSession(_scenario(), mode="demo", state_path=path)

            def view():
                return session.view()

            def plan():
                return view()["plan"]["plans"][0]

            def step(stage, field, role, **extra):
                current = plan()
                payload = {"type": "execution_progress", "eventId": stage, "shipmentId": "ORDER", "stage": stage,
                           "revision": view()["revision"], "at": current[field], "vehicleId": current[role + "VehicleId"], **extra}
                return session.apply(payload)

            empty, loaded = plan()["inboundRepositionRouteId"], plan()["inboundRouteId"]
            step("inbound_reposition_departed", "inboundRepositionDepartAt", "inbound", routeId=empty)
            step("inbound_reposition_arrived", "inboundOriginArriveAt", "inbound", routeId=empty)
            self.assertEqual(plan()["inboundOriginArriveAt"], 240)
            session.apply({"type": "route_updated", "eventId": "route-closure", "routeId": loaded, "available": False})
            loaded = plan()["inboundRouteId"]
            self.assertEqual(loaded, "O-H-ALT")
            issued_revision = view()["revision"]
            step("inbound_departed", "inboundDepartAt", "inbound", routeId=loaded, loaded=True)
            with self.assertRaises(PlanningError):
                session.apply({"type": "shipment_cancelled", "eventId": "unsafe-cancel", "shipmentId": "ORDER"})
            step("inbound_arrived", "hubArriveAt", "inbound", routeId=loaded, revision=issued_revision)
            step("unload_started", "unloadStartAt", "inbound", dockId=plan()["unloadDockId"])
            session.apply({"type": "dock_updated", "eventId": "unload-closure", "hubId": "H", "dockId": "U", "available": False})
            self.assertEqual(plan()["unloadDockId"], "U")
            step("cargo_ready", "cargoReadyAt", "inbound")
            self.assertEqual(plan()["unloadDockId"], "U")
            self.assertTrue(any(r["dockId"] == "U" for r in plan()["dockReservations"]))
            step("load_started", "loadStartAt", "outbound", dockId="L", loaded=True)
            self.assertEqual(plan()["outboundVehicleId"], "OUTBOUND")
            failed = session.apply({"type": "vehicle_updated", "eventId": "fault", "vehicleId": "OUTBOUND", "available": False})
            self.assertFalse(failed["plan"]["feasible"])
            self.assertIn("execution_conflict", {item["code"] for item in failed["plan"]["diagnostics"]})
            self.assertEqual(failed["execution"]["ORDER"]["milestones"]["load_started"]["vehicleId"], "OUTBOUND")
            session.apply({"type": "vehicle_updated", "eventId": "repair", "vehicleId": "OUTBOUND", "available": True})
            step("outbound_departed", "outboundDepartAt", "outbound", routeId="H-D", loaded=True)
            delivered = step("delivered", "arrivalAt", "outbound", routeId="H-D")
            self.assertEqual(delivered["scenario"]["shipments"][0]["status"], "delivered")
            self.assertEqual(delivered["plan"]["plans"], [])
            self.assertTrue(delivered["completedShipments"]["ORDER"]["onTime"])
            restored = PlanningSession(_scenario(), mode="demo", state_path=path)
            self.assertEqual(restored.view()["execution"], delivered["execution"])

    def test_only_trusted_registered_positions_change_the_idle_pool(self):
        session = PlanningSession(_scenario(), mode="simulation")
        at = iso_timestamp(10)
        event = {"vehicleId": "INBOUND", "timestamp": at, "latitude": 10.5, "longitude": 70,
                 "speedKmh": 0, "ignition": False}
        self.assertFalse(session.observe(event, {"accepted": True, "trusted": False}))
        self.assertTrue(session.view()["plan"]["feasible"])
        self.assertTrue(session.observe(event, {"accepted": True, "trusted": True}))
        vehicle = next(row for row in session.view()["scenario"]["vehicles"] if row["id"] == "INBOUND")
        self.assertIsNone(vehicle["position"]["siteId"])
        self.assertFalse(session.view()["plan"]["feasible"])
