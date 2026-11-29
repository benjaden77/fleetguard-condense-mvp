import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fleetguard.planning import PlanningError
from fleetguard.road_cost import RouteProviderError
from fleetguard.route_cache import CachedRouteProvider
from fleetguard.simulation_runtime import SimulationLoop, simulation_scenario
from test_server import request, running_server


def selected(view, shipment="ORDER_001"):
    return next((item for item in view["planning"]["plan"]["plans"] if item["shipmentId"] == shipment), None)


def submit(loop, event_id, kind, **fields):
    return loop.command({"action": "event", "event": {"eventId": event_id, "type": kind, **fields}})


class SimulationLoopTests(unittest.TestCase):
    def setUp(self):
        self.scenario = simulation_scenario({})

    def test_run_id_cannot_select_a_parent_state_directory(self):
        for value in (".", "..", "a/b", "a\\b"):
            with self.subTest(run_id=value), self.assertRaises(ValueError):
                SimulationLoop(self.scenario, value)

    def test_five_vehicles_and_two_orders_finish_using_planned_and_actual_state(self):
        loop = SimulationLoop(self.scenario, "normal")
        original = loop.view()
        self.assertTrue(original["planAcknowledgement"]["accepted"])
        self.assertEqual({row["vehicleId"] for row in original["vehicles"]},
                         {f"TRUCK_{index:03d}" for index in range(1, 6)})
        for _ in range(14):
            final = loop.command({"action": "advance", "seconds": 900})
        for row in final["orders"]:
            self.assertEqual(row["stage"], "delivered")
        self.assertEqual(set(final["planning"]["completedShipments"]), {"ORDER_001", "ORDER_002"})
        self.assertEqual(len(final["planning"]["completedShipments"]), 2)

    def test_low_fuel_reassigns_and_duplicate_event_ignores_transport_clock_change(self):
        loop = SimulationLoop(self.scenario, "fuel")
        before = loop.view()
        truck = selected(before)["outboundVehicleId"]
        after = submit(loop, "fuel-1", "vehicle_updated", vehicleId=truck, fuelPercent=2)
        self.assertTrue(after["planning"]["plan"]["feasible"])
        self.assertNotEqual(selected(after)["outboundVehicleId"], truck)
        self.assertGreater(after["planning"]["revision"], before["planning"]["revision"])
        loop.command({"action": "advance", "seconds": 40})
        duplicate = submit(loop, "fuel-1", "vehicle_updated", vehicleId=truck, fuelPercent=2)
        self.assertEqual(sum(row.get("eventId") == "fuel-1" for row in duplicate["planning"]["eventHistory"]), 1)
        with self.assertRaises(PlanningError):
            submit(loop, "fuel-1", "vehicle_updated", vehicleId=truck, fuelPercent=3)

    def test_road_closed_and_dynamic_order_outcomes(self):
        loop = SimulationLoop(self.scenario, "blocked")
        route = selected(loop.view())["inboundRouteId"]
        response = submit(loop, "road", "route_updated", routeId=route, available=False)
        self.assertTrue(response["planning"]["plan"]["feasible"])
        self.assertNotEqual(selected(response)["inboundRouteId"], route)

        for kg in (4500, 25000):
            with self.subTest(cargoKg=kg):
                loop = SimulationLoop(self.scenario, f"order-{kg}")
                response = submit(loop, "new-order", "shipment_created", shipment={
                    "id": "ORDER_003", "originId": "A", "hubId": "B", "destinationId": "C", "cargoKg": kg,
                    "priority": 10, "releaseAt": loop.clock + 110 * 60, "deadlineAt": loop.clock + 330 * 60,
                })
                if kg == 4500:
                    self.assertIsNotNone(selected(response, "ORDER_003"))
                else:
                    self.assertIsNone(selected(response, "ORDER_003"))
                    diagnostics = response["planning"]["plan"]["diagnostics"]
                    self.assertTrue(any("payload" in item["code"] for item in diagnostics), diagnostics)

    def test_restart_and_local_http_permission(self):
        with TemporaryDirectory() as store:
            loop = SimulationLoop(self.scenario, "recovery", state_dir=store)
            loop.command({"action": "advance", "seconds": 200})
            before = loop.view()
            reopened = SimulationLoop(self.scenario, "recovery", state_dir=store)
            self.assertEqual(reopened.view()["simulationTime"], before["simulationTime"])
            self.assertEqual(reopened.view()["planning"]["revision"], before["planning"]["revision"])
            self.assertTrue((Path(store) / "recovery" / "execution.json").is_file())
            token = "simulation-integration-test-token"
            with running_server(simulation=reopened, planning_token=token) as port:
                response, body = request(port, "GET", "/api/simulation")
                self.assertEqual(response, 200)
                self.assertTrue(json.loads(body)["locked"])
                response, _ = request(port, "POST", "/api/simulation", json.dumps({"action": "advance", "seconds": 5}))
                self.assertEqual(response, 401)
                response, body = request(port, "POST", "/api/simulation",
                                         json.dumps({"action": "advance", "seconds": 5}), token)
                self.assertEqual(response, 200)
                self.assertEqual(len(json.loads(body)["vehicles"]), 5)


class RouteCacheTests(unittest.TestCase):
    def test_persisted_route_is_isolated_by_vehicle_and_road_version(self):
        class Provider:
            mode = "ors"
            calls = 0
            unavailable = False

            def candidates(self, *_args, **_kwargs):
                self.calls += 1
                if self.unavailable:
                    raise RouteProviderError("Provider offline")
                return [{"estimateSource": "openrouteservice_hgv", "coordinates": [[11.9, 75.1], [11.91, 75.14]]}]

        origin = {"id": "A", "latitude": 11.9, "longitude": 75.1}
        destination = {"id": "B", "latitude": 11.91, "longitude": 75.14}
        provider = Provider()
        with TemporaryDirectory() as directory:
            file = Path(directory) / "roads.json"
            cache = CachedRouteProvider(provider, version="roads-1", path=file, ttl=10)
            with patch("fleetguard.route_cache.time", return_value=1000):
                cache.candidates(origin, destination, vehicle={"heightM": 4})
                self.assertEqual(cache.candidates(origin, destination, vehicle={"heightM": 4})[0]["routeCache"], "hit")
            self.assertEqual(provider.calls, 1)
            provider.unavailable = True
            reopened = CachedRouteProvider(provider, version="roads-1", path=file, ttl=10)
            with patch("fleetguard.route_cache.time", return_value=1020):
                self.assertEqual(reopened.candidates(origin, destination, vehicle={"heightM": 4})[0]["routeCache"], "fallback")
                with self.assertRaises(RouteProviderError):
                    reopened.candidates(origin, destination, vehicle={"heightM": 4.2})
                new_version = CachedRouteProvider(provider, version="roads-2", path=file)
                with self.assertRaises(RouteProviderError):
                    new_version.candidates(origin, destination, vehicle={"heightM": 4})
