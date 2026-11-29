from copy import deepcopy
import unittest

from fleetguard.optimizer import OptimizationError, STRATEGIES, compare_strategies, solve


MINUTE = 60


def truck(identifier, site, *, payload=20_000, tank=100, fuel=100, reserve=10, available=True):
    return {
        "id": identifier, "siteId": site, "payloadKg": payload, "tankLiters": tank, "fuelPercent": fuel,
        "reserveLiters": reserve, "availableAt": 0, "available": available,
    }


def road(identifier, origin, destination, minutes, fuel, **options):
    return {
        "id": identifier, "fromId": origin, "toId": destination, "durationMinutes": minutes,
        "distanceKm": minutes, "fuelLiters": fuel, "hgvAllowed": True, "estimateSource": "simulation_model", **options,
    }


def order(identifier, origin, destination, inbound, *, deadline, **options):
    return {
        "id": identifier, "originId": origin, "hubId": "HUB", "destinationId": destination,
        "inboundVehicleId": inbound, "cargoKg": 8_000, "releaseAt": 0, "deadlineAt": deadline * MINUTE, **options,
    }


def single():
    return {
        "now": 0, "shipments": [order("s1", "A", "C", "inbound", deadline=165,
                                      outboundVehicleId="pickup", requiresTransfer=True)],
        "vehicles": [truck("inbound", "A"), truck("pickup", "DEPOT"), truck("tiny", "HUB", payload=2_000)],
        "hubs": [{
            "id": "HUB", "docks": [{"id": "D1", "availableAt": 0}], "unloadMinutes": 15, "loadMinutes": 10,
            "loadAvailableAt": 85 * MINUTE,
        }],
        "routes": [
            road("first-fast", "A", "HUB", 60, 20), road("first-eco", "A", "HUB", 70, 17),
            road("empty", "DEPOT", "HUB", 30, 3), road("last", "HUB", "C", 60, 18),
        ],
        "policy": {"bufferMinutes": 5, "idleFuelLph": 3},
    }


class OptimizerTests(unittest.TestCase):
    def test_faster_connection_counterfactual_protects_delivery_using_ten_minutes_slack(self):
        report = compare_strategies(single())
        self.assertEqual(tuple(report["strategies"]), STRATEGIES)
        self.assertEqual(report["recommendedStrategy"], "joint")
        joint, = report["strategies"]["joint"]["plans"]
        fastest, = report["strategies"]["fastest_dynamic"]["plans"]
        fixed, = report["strategies"]["fastest_fixed"]["plans"]
        self.assertEqual(joint["inboundRouteId"], "first-eco")
        self.assertEqual(joint["arrivalAt"], fastest["arrivalAt"])
        self.assertEqual(joint["arrivalAt"], 155 * MINUTE)
        self.assertEqual((joint["slackMinutes"], joint["slackUsedMinutes"]), (10, 10))
        self.assertTrue(joint["slackProtected"])
        self.assertEqual(joint["repositionDepartAt"], 50 * MINUTE)
        self.assertEqual(joint["bufferMinutesUsed"], 5)
        self.assertEqual(joint["metrics"]["cargoWaitMinutes"], 0)
        self.assertEqual(joint["metrics"]["repositionFuelLiters"], 3)
        self.assertAlmostEqual(fastest["metrics"]["fuelLiters"] - joint["metrics"]["fuelLiters"], 3)
        self.assertGreater(fixed["metrics"]["vehicleWaitMinutes"], joint["metrics"]["vehicleWaitMinutes"])

    def test_slow_route_rejected_without_slack_even_when_cheaper_and_before_deadline(self):
        scenario = single()
        scenario["hubs"][0]["loadAvailableAt"] = 0
        scenario["shipments"][0]["deadlineAt"] = 200 * MINUTE
        plan, = solve(scenario)["plans"]
        self.assertEqual(plan["inboundRouteId"], "first-fast")
        self.assertEqual(plan["slackUsedMinutes"], 0)

    def test_joint_search_allocates_scarce_high_payload_vehicle_without_dock_overlap(self):
        scenario = {
            "now": 0,
            "shipments": [
                order("small", "A", "C", "old1", deadline=120, cargoKg=2_000, priority=2, cargoReadyAt=0),
                order("large", "B", "D", "old2", deadline=120, cargoReadyAt=0),
            ],
            "vehicles": [
                truck("heavy", "HUB", payload=8_000), truck("medium", "DEPOT", payload=4_000),
                truck("old1", "A", available=False), truck("old2", "B", available=False),
                truck("small", "HUB", payload=500),
            ],
            "hubs": [{"id": "HUB", "docks": [{"id": "D1"}], "loadMinutes": 15, "unloadMinutes": 10}],
            "routes": [road("hub-c", "HUB", "C", 20, 4), road("hub-d", "HUB", "D", 20, 4),
                       road("depot-hub", "DEPOT", "HUB", 5, 1)],
        }
        solution = compare_strategies(scenario)
        self.assertFalse(solution["strategies"]["eco_independent"]["feasible"])
        joint = solution["strategies"]["joint"]
        self.assertTrue(joint["feasible"])
        plans = {plan["shipmentId"]: plan for plan in joint["plans"]}
        self.assertEqual(plans["large"]["outboundVehicleId"], "heavy")
        self.assertEqual(plans["small"]["outboundVehicleId"], "medium")
        docks = sorted((reservation["startAt"], reservation["endAt"])
                       for plan in joint["plans"] for reservation in plan["dockReservations"])
        self.assertLessEqual(docks[0][1], docks[1][0])
        self.assertEqual(solve(scenario), joint)

    def test_sequential_truck_reuse_requires_return_route_and_combined_reserve(self):
        scenario = {
            "now": 0,
            "shipments": [
                order("one", "A", "C", "old", deadline=55, cargoReadyAt=0),
                order("two", "A", "D", "old", deadline=120, cargoReadyAt=0),
            ],
            "vehicles": [truck("old", "A", available=False), truck("only", "HUB", tank=40)],
            "hubs": [{"id": "HUB", "docks": [{"id": "D1"}], "loadMinutes": 15, "unloadMinutes": 10}],
            "routes": [
                road("hub-c", "HUB", "C", 20, 10), road("hub-d", "HUB", "D", 20, 10),
                road("return", "C", "HUB", 10, 5),
            ],
        }
        result = solve(scenario)
        one, two = result["plans"]
        self.assertEqual(two["repositionRouteId"], "return")
        self.assertEqual(one["outboundVehicleId"], two["outboundVehicleId"])
        self.assertGreaterEqual(two["repositionDepartAt"], one["arrivalAt"])
        self.assertEqual(two["remainingFuelLiters"]["only"], 15)
        scenario["vehicles"][1]["fuelPercent"] = 80
        self.assertFalse(solve(scenario)["feasible"])

    def test_hgv_reserve_payload_and_deadline_failures_are_not_fabricated_plans(self):
        changes = [
            ("hgv_or_payload_restriction", lambda s: s["routes"][3].update(hgvAllowed=None)),
            ("insufficient_fuel", lambda s: s["vehicles"][1].update(fuelPercent=10)),
            ("fuel_unknown", lambda s: s["vehicles"][1].update(fuelPercent=None)),
            ("payload_exceeded", lambda s: s["vehicles"][1].update(payloadKg=7_999)),
            ("deadline_exceeded", lambda s: s["shipments"][0].update(deadlineAt=154 * MINUTE)),
            ("no_docks", lambda s: s["hubs"][0]["docks"][0].update(available=False)),
        ]
        for reason, apply in changes:
            scenario = single()
            apply(scenario)
            with self.subTest(reason=reason):
                outcome = solve(scenario)
                self.assertFalse(outcome["feasible"])
                self.assertEqual(outcome["plans"], [])
                self.assertIsNone(outcome["metrics"]["totalCost"])
                self.assertIn(reason, {item["code"] for item in outcome["diagnostics"]})

    def test_lock_holds_the_assignment_and_rejects_a_conflicting_change(self):
        scenario = single()
        first, = solve(scenario)["plans"]
        valid = solve(scenario, locked=[first])
        self.assertTrue(valid["feasible"])
        plan, = valid["plans"]
        self.assertTrue(plan["locked"])
        for field in ("inboundRouteId", "outboundVehicleId", "loadStartAt", "arrivalAt", "dockReservations"):
            self.assertEqual(plan[field], first[field])
        scenario["vehicles"][1]["available"] = False
        conflict = solve(scenario, locked=[first])
        self.assertFalse(conflict["feasible"])
        self.assertEqual([item["code"] for item in conflict["diagnostics"]], ["locked_conflict"])
        scenario["vehicles"][1]["available"] = True
        scenario["shipments"][0]["inboundDelayMinutes"] = 12
        replan = solve(scenario, previous=[first])
        revised, = replan["plans"]
        self.assertEqual(revised["inboundRouteId"], "first-fast")
        self.assertEqual(revised["metrics"]["planChanges"], 1)
        self.assertFalse(solve(scenario, locked=[first])["feasible"])

    def test_in_progress_inbound_preserves_its_road_and_only_counts_remaining_fuel(self):
        scenario = single()
        scenario["now"] = 30 * MINUTE
        scenario["shipments"][0].update(inboundStartedAt=0, inboundRouteId="first-fast")
        scenario["vehicles"][0].update(siteId="GPS_CURRENT", currentShipmentId="s1", available=False)
        plan, = solve(scenario)["plans"]
        self.assertEqual(plan["inboundRouteId"], "first-fast")
        self.assertEqual(plan["inboundDepartAt"], 0)
        self.assertEqual(plan["metrics"]["inboundFuelLiters"], 10)
        self.assertEqual(plan["metrics"]["driveMinutes"], 120)

    def test_budget_and_invalid_types_are_disclosed(self):
        scenario = single()
        scenario["policy"]["maxSearchNodes"] = 1
        limited = solve(scenario)
        self.assertTrue(limited["searchLimitHit"])
        self.assertIn(limited["status"], {"undetermined", "feasible_limited"})
        self.assertEqual(limited["consideredPlans"], 1)
        scenario = deepcopy(single())
        scenario["shipments"][0]["requiresTransfer"] = "yes"
        with self.assertRaises(OptimizationError):
            solve(scenario)
