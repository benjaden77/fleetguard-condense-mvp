"""Regression coverage for physical task execution and plan revision safety."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from fleetguard.planning import PlanningSession
from fleetguard.planning_scenario import demo_scenario
from fleetguard.simulation import SimulationEngine, SimulationError
from fleetguard.telemetry import normalize_event, parse_timestamp


_RUN = "simulation-regression"


def result(view, revision=None, run_id=_RUN):
    snapshot = deepcopy(view)
    if revision is not None:
        snapshot["revision"] = revision
    return {"event_type": "optimization_result", "runId": run_id, "revision": snapshot["revision"], "snapshot": snapshot}


def truck(engine, vehicle_id):
    return next(row for row in engine.snapshot()["vehicles"] if row["vehicleId"] == vehicle_id)


def order(engine, identifier):
    return next(row for row in engine.snapshot()["orders"] if row["shipmentId"] == identifier)


class SimulationEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenario = demo_scenario()
        cls.view = PlanningSession(cls.scenario).view()
        cls.start = cls.scenario["now"]
        cls.first = cls.view["plan"]["plans"][0]
        cls.inbound = cls.first["inboundVehicleId"]

    def make(self, state_path=None):
        return SimulationEngine(self.scenario, _RUN, state_path)

    def test_truck_is_parked_until_plan_ack_and_millestones_emit_at_exact_times(self):
        engine = self.make()
        initial = truck(engine, self.inbound)
        no_plan = engine.advance(10)
        self.assertEqual(no_plan["events"], [])
        self.assertEqual(truck(engine, self.inbound)["odometerKm"], initial["odometerKm"])

        fresh = self.make()
        self.assertTrue(fresh.accept_plan(result(self.view))["accepted"])
        starts = fresh.advance(5)
        departure = next(event for event in starts["events"] if event["stage"] == "inbound_departed")
        self.assertEqual(parse_timestamp(departure["at"]), self.first["inboundDepartAt"])
        self.assertTrue(departure["loaded"])
        current = truck(fresh, self.inbound)
        self.assertEqual(current["shipmentId"], self.first["shipmentId"])
        self.assertGreater(current["odometerKm"], initial["odometerKm"])
        self.assertLess(current["fuelLiters"], initial["fuelLiters"])
        self.assertGreater(current["speedKmh"], 0)
        self.assertNotEqual((current["latitude"], current["longitude"]), (initial["latitude"], initial["longitude"]))
        self.assertGreater(current["routeProgress"], 0)

        self.assertEqual(len(starts["telemetry"]), 5)
        self.assertTrue(all(normalize_event(row) for row in starts["telemetry"]))
        IDs = {row["eventId"] for row in starts["telemetry"]}
        self.assertEqual(len(IDs), 5)
        self.assertTrue(all(row["sequence"] == 1 and row["simulationTime"] == row["timestamp"] for row in starts["telemetry"]))
        self.assertTrue(all(row["runId"] == _RUN for row in starts["telemetry"]))
        sample = next(normalize_event(row) for row in starts["telemetry"] if row["asset_id"] == self.inbound)
        self.assertEqual((sample["routeId"], sample["currentOrder"], sample["dataSource"]),
                         (self.first["inboundRouteId"], self.first["shipmentId"], "simulation"))
        self.assertGreater(sample["routeProgressPct"], 0)

    def test_stale_wrong_run_and_conflicting_plan_do_not_replace_execution(self):
        engine = self.make()
        original = result(self.view)
        self.assertEqual(engine.accept_plan(original)["status"], "accepted")
        self.assertEqual(engine.accept_plan(original)["status"], "duplicate")
        self.assertEqual(engine.accept_plan(result(self.view, run_id="other"))["status"], "wrong_run")
        self.assertEqual(engine.accept_plan(result(self.view, 0))["status"], "stale")

        changed = deepcopy(self.view)
        candidate = next(row for row in changed["scenario"]["routes"] if row["id"] == self.first["inboundRouteId"])
        candidate["coordinates"][1][0] += 0.0001
        self.assertEqual(engine.accept_plan(result(changed))["status"], "conflict")
        self.assertEqual(engine.snapshot()["revision"], original["revision"])

    def test_new_infeasible_plan_does_not_drop_loaded_outbound_work(self):
        engine = self.make()
        engine.accept_plan(result(self.view))
        steps = engine.advance(self.first["outboundDepartAt"] - self.start + 10)
        self.assertIn("outbound_departed", {item["stage"] for item in steps["events"]})
        assigned = self.first["outboundVehicleId"]
        current = self.first["shipmentId"]
        self.assertEqual(truck(engine, assigned)["shipmentId"], current)
        alternative = deepcopy(self.view)
        alternative["plan"].update(feasible=False, plans=[])
        accepted = engine.accept_plan(result(alternative, revision=2))
        self.assertTrue(accepted["accepted"])
        self.assertIn(current, accepted["protectedShipmentIds"])
        final = engine.advance(self.first["arrivalAt"] - engine.snapshot()["clock"])
        delivered = next(item for item in final["events"] if item["stage"] == "delivered" and item["shipmentId"] == current)
        self.assertEqual(delivered["vehicleId"], assigned)
        self.assertEqual(parse_timestamp(delivered["at"]), self.first["arrivalAt"])
        self.assertEqual(order(engine, current)["stage"], "delivered")
        self.assertIsNone(truck(engine, assigned)["shipmentId"])

    def test_route_blockage_prevents_departure_until_reopened_and_events_are_idempotent(self):
        engine = self.make()
        engine.accept_plan(result(self.view))
        route_id = self.first["inboundRouteId"]
        close = {"type": "route_updated", "eventId": "closure-1", "routeId": route_id, "available": False}
        self.assertEqual(len(engine.inject(close)["events"]), 1)
        self.assertEqual(engine.inject(close)["events"], [])
        with self.assertRaises(SimulationError):
            engine.inject({**close, "available": True})
        self.assertFalse(any(item["vehicleId"] == self.inbound for item in engine.advance(5)["events"]))
        self.assertEqual(truck(engine, self.inbound)["status"], "parked")
        engine.inject({**close, "eventId": "reopened-1", "available": True})
        movements = engine.advance(10)["events"]
        self.assertEqual([item["stage"] for item in movements], ["inbound_departed"])
        self.assertEqual(parse_timestamp(movements[0]["at"]), self.start + 5)

    def test_restart_keeps_position_sequence_and_exact_execution_event_ids(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "execution.json"
            first = self.make(path)
            first.accept_plan(result(self.view))
            first.advance(45)
            snapshot = first.snapshot()
            restarted = self.make(path)
            self.assertEqual(restarted.snapshot(), snapshot)
            self.assertEqual(restarted.samples(), first.samples())
            self.assertEqual(restarted.advance(600), first.advance(600))
            self.assertEqual(restarted.snapshot(), first.snapshot())
            with self.assertRaises(SimulationError):
                SimulationEngine(self.scenario, "wrong-run", path)

    def test_full_execution_has_ordered_unique_milestones_and_delivery(self):
        engine = self.make()
        engine.accept_plan(result(self.view))
        duration = max(plan["arrivalAt"] for plan in self.view["plan"]["plans"]) - self.start
        stages = engine.advance(duration)["events"]
        self.assertEqual([item["at"] for item in stages], sorted(item["at"] for item in stages))
        self.assertEqual(len(stages), len({item["eventId"] for item in stages}))
        for plan in self.view["plan"]["plans"]:
            milestones = {item["stage"]: item for item in stages if item["shipmentId"] == plan["shipmentId"]}
            self.assertEqual(parse_timestamp(milestones["cargo_ready"]["at"]), plan["cargoReadyAt"])
            self.assertEqual(parse_timestamp(milestones["outbound_departed"]["at"]), plan["outboundDepartAt"])
            self.assertEqual(parse_timestamp(milestones["delivered"]["at"]), plan["arrivalAt"])
            self.assertEqual(order(engine, plan["shipmentId"])["stage"], "delivered")
        self.assertEqual(engine.advance(5)["events"], [])

    def test_kinematics_do_not_depend_on_caller_tick_size(self):
        fast, slow = self.make(), self.make()
        for engine in (fast, slow):
            engine.accept_plan(result(self.view))
        fast.advance(239)
        for step in (5, 12, 80, 99, 43):
            slow.advance(step)
        a, b = truck(fast, self.inbound), truck(slow, self.inbound)
        for key in ("latitude", "longitude", "odometerKm", "fuelLiters", "engineTempC"):
            self.assertAlmostEqual(a[key], b[key], places=7)

    def test_route_fuel_rate_varies_with_speed_and_payload(self):
        def reading(cargo, detour):
            engine = self.make()
            view = deepcopy(self.view)
            shipment = next(row for row in view["scenario"]["shipments"] if row["id"] == self.first["shipmentId"])
            shipment["cargoKg"] = cargo
            if detour:
                route = next(row for row in view["scenario"]["routes"] if row["id"] == self.first["inboundRouteId"])
                route["coordinates"].insert(1, [route["coordinates"][0][0] + 0.08, route["coordinates"][0][1]])
            self.assertTrue(engine.accept_plan(result(view))["accepted"])
            engine.advance(5)
            return truck(engine, self.inbound)

        light, heavy, faster = reading(3000, False), reading(10000, False), reading(3000, True)
        self.assertEqual(light["speedKmh"], heavy["speedKmh"])
        self.assertGreater(heavy["fuelConsumptionLph"], light["fuelConsumptionLph"])
        self.assertGreater(faster["speedKmh"], light["speedKmh"])
        self.assertGreater(faster["fuelConsumptionLph"], light["fuelConsumptionLph"])

    def test_outbox_retains_ack_and_telemetry_until_delivery_is_confirmed(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "execution-outbox.json"
            engine = SimulationEngine(self.scenario, _RUN, path, queue_outputs=True)
            ack = engine.accept_plan(result(self.view))
            batch = engine.advance(10)
            engine.inject({"type": "vehicle_updated", "eventId": "operator-fuel", "vehicleId": "TRUCK_005", "fuelPercent": 25})
            loaded = SimulationEngine(self.scenario, _RUN, path, queue_outputs=True)
            self.assertEqual(loaded.pending_outputs(), [{"events": [ack], "telemetry": []}, batch])
            loaded.clear_outputs()
            self.assertEqual(SimulationEngine(self.scenario, _RUN, path).pending_outputs(), [])

    def test_indefinite_dock_blockage_delays_unload_until_explicit_reopen(self):
        engine = self.make()
        engine.accept_plan(result(self.view))
        dock = {"type": "dock_updated", "hubId": self.first.get("hubId", "B"), "dockId": self.first["unloadDockId"]}
        engine.inject({**dock, "eventId": "dock-closed", "available": False})
        events = engine.advance(self.first["unloadStartAt"] - self.start + 20)["events"]
        self.assertFalse(any(row["stage"] == "unload_started" and row["shipmentId"] == self.first["shipmentId"] for row in events))
        self.assertEqual(order(engine, self.first["shipmentId"])["stage"], "waiting_unload")
        engine.inject({**dock, "eventId": "dock-opened", "available": True})
        started = next(row for row in engine.advance(1)["events"] if row["shipmentId"] == self.first["shipmentId"])
        self.assertEqual(started["stage"], "unload_started")
        self.assertEqual(parse_timestamp(started["at"]), self.first["unloadStartAt"] + 20)

    def test_automatically_selected_hub_can_drive_a_shipment_without_a_fixed_hub(self):
        engine = self.make()
        view = deepcopy(self.view)
        for row in view["plan"]["plans"]:
            shipment = next(entry for entry in view["scenario"]["shipments"] if entry["id"] == row["shipmentId"])
            row["hubId"] = shipment.pop("hubId")
        self.assertTrue(engine.accept_plan(result(view))["accepted"])
        self.assertEqual(order(engine, self.first["shipmentId"])["hubId"], self.first.get("hubId", "B"))

    def test_disabled_loaded_truck_keeps_cargo_and_does_not_drive_until_it_can_depart(self):
        engine = self.make()
        engine.accept_plan(result(self.view))
        engine.advance(self.first["loadStartAt"] - self.start + 1)
        outbound = self.first["outboundVehicleId"]
        shipment = self.first["shipmentId"]

        def change(identifier, **values):
            return engine.inject({"type": "vehicle_updated", "eventId": identifier, "vehicleId": outbound, **values})

        change("disabled-before-departure", available=False)
        engine.advance(self.first["outboundDepartAt"] - engine.snapshot()["clock"] + 20)
        loaded = truck(engine, outbound)
        self.assertEqual((loaded["status"], loaded["shipmentId"]), ("unavailable", shipment))
        self.assertEqual(order(engine, shipment)["stage"], "loaded")
        self.assertTrue(all(row.get("stage") != "outbound_departed" or row["shipmentId"] != shipment
                            for row in engine.snapshot()["events"]))

        change("low-fuel-after-load", available=True, fuelPercent=5)
        engine.advance(20)
        self.assertEqual(order(engine, shipment)["stage"], "loaded")
        self.assertEqual(truck(engine, outbound)["odometerKm"], loaded["odometerKm"])

        change("refuel-and-depart", fuelPercent=65)
        events = engine.advance(10)["events"]
        self.assertTrue(any(row["stage"] == "outbound_departed" and row["shipmentId"] == shipment for row in events))
        moving = truck(engine, outbound)
        change("mid-leg-unavailable", available=False)
        engine.advance(30)
        held = truck(engine, outbound)
        self.assertEqual((held["speedKmh"], held["shipmentId"]), (0, shipment))
        for key in ("latitude", "longitude", "routeProgress", "fuelLiters", "odometerKm"):
            self.assertEqual(held[key], moving[key])
        change("mid-leg-recovery", available=True)
        resumed = engine.advance(10)
        self.assertGreater(truck(engine, outbound)["routeProgress"], held["routeProgress"])
        self.assertFalse(any(row["stage"] == "outbound_departed" and row["shipmentId"] == shipment for row in resumed["events"]))

    def test_invalid_disruptions_use_validation_errors_and_leave_state_untouched(self):
        engine = self.make()
        before = engine.snapshot()
        for fields in ({"vehicleId": []}, {"vehicleId": "TRUCK_003", "fuelPercent": float("nan")},
                       {"vehicleId": "TRUCK_003", "available": []}, {"eventId": []}):
            with self.subTest(fields=fields), self.assertRaises(SimulationError):
                engine.inject({"type": "vehicle_updated", "eventId": "invalid-update", **fields})
        self.assertEqual(engine.snapshot(), before)
