import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from condense.planning_stream import PlanningStream
from condense.routing import Destinations, telemetry_routes
from fleetguard.intelligence import FleetIntelligence
from fleetguard.planning import PlanningError, PlanningSession, RemotePlanning
from fleetguard.planning_scenario import demo_scenario
from fleetguard.road_cost import RoadPositionMatcher
from fleetguard.telemetry import iso_timestamp, normalize_event
from test_server import request, running_server


class PlanningIntegrationTests(unittest.TestCase):
    def test_custom_origin_hub_destination_have_routes_and_separate_dock_roles(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "planning.json"
            scenario = demo_scenario()
            session = PlanningSession(scenario, state_path=path)
            for site in [
                {"id": "new-warehouse", "name": "New warehouse", "kind": "warehouse", "latitude": 11.89, "longitude": 75.48},
                {"id": "new-hub", "name": "New hub", "kind": "hub", "latitude": 11.9, "longitude": 75.495, "docks": [
                    {"id": "receipt", "role": "unload", "handlingMinutes": 7},
                    {"id": "dispatch", "role": "load", "handlingMinutes": 6},
                ]},
                {"id": "new-customer", "name": "New customer", "kind": "customer", "latitude": 11.91, "longitude": 75.51},
            ]:
                session.apply({"type": "site_configured", "eventId": site["id"], "site": site})
            session.apply({"type": "vehicle_updated", "eventId": "stage", "vehicleId": "TRUCK_005", "siteId": "new-warehouse"})
            request = {"type": "shipment_created", "eventId": "new-order", "shipment": {
                "id": "ORDER_NEW", "originId": "new-warehouse", "hubId": "new-hub", "destinationId": "new-customer",
                "inboundVehicleId": "TRUCK_005", "cargoKg": 4000, "releaseAt": scenario["now"] + 10800,
                "deadlineAt": scenario["now"] + 21600,
            }}
            result = session.apply(request)
            plan = next(row for row in result["plan"]["plans"] if row["shipmentId"] == "ORDER_NEW")
            for activity, dock, duration in (("unload", "receipt", 7), ("load", "dispatch", 6)):
                reservation = next(item for item in plan["dockReservations"] if item["activity"] == activity)
                self.assertEqual(reservation["dockId"], dock)
                self.assertEqual(reservation["endAt"] - reservation["startAt"], duration * 60)
            self.assertIn("demo_straight_line", plan["estimateSources"])
            self.assertEqual(PlanningSession(scenario, state_path=path).view()["plan"], result["plan"])

    def test_live_fuel_replans_and_preserves_observed_status(self):
        scenario = demo_scenario()
        session = PlanningSession(scenario, mode="live")
        before = session.view()
        vehicle = before["plan"]["plans"][0]["outboundVehicleId"]
        point = normalize_event({
            "asset_id": vehicle, "timestamp": iso_timestamp(scenario["now"] + 1),
            "speed_kmh": 0, "ignition_on": True, "fuel_level_pct": 2,
            "gps": {"latitude": 11.9, "longitude": 75.5, "accuracy_m": 4},
        })
        self.assertTrue(session.observe(point, {"trusted": True, "accepted": True}))
        current = session.view()
        self.assertGreater(current["revision"], before["revision"])
        self.assertNotEqual(current["plan"]["plans"][0]["outboundVehicleId"], vehicle)
        self.assertEqual(current["telemetry"][vehicle]["status"], "idling")
        self.assertEqual(current["telemetry"][vehicle]["fuelPercent"], 2)

    def test_road_projection_uses_verified_coordinates_and_refuses_ambiguous_fixes(self):
        matcher = RoadPositionMatcher()
        original = {"latitude": 11.0, "longitude": 75.0001, "accuracyM": 7}
        first = {"id": "first", "estimateSource": "openrouteservice_hgv", "coordinates": [[10.99, 75.0], [11.01, 75.0]]}
        synthetic = {**first, "id": "synthetic", "estimateSource": "simulation_model"}
        self.assertIsNone(matcher.match(original, [synthetic]))
        matched = matcher.match(original, [first])
        self.assertEqual(matched["longitude"], 75.0)
        self.assertEqual(original["longitude"], 75.0001)
        self.assertIsNone(matcher.match({**original, "accuracyM": 100}, [first]))
        parallel = {**first, "id": "parallel", "coordinates": [[10.99, 75.0002], [11.01, 75.0002]]}
        self.assertIsNone(matcher.match(original, [first, parallel]))

    def test_geography_editor_keeps_rules_on_restart_and_requires_dispatch_access(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            token = "fixture-only-geography-token"
            rules = {"zones": [{"id": "gate", "name": "Gate", "latitude": 12.0, "longitude": 75.8, "radiusM": 100}],
                     "routes": [{"id": "link", "points": [[12.0, 75.8], [12.1, 75.9]], "corridorM": 150}]}
            with running_server(geography_path=path, dispatch_token=token) as port:
                self.assertEqual(request(port, "POST", "/api/geography", json.dumps(rules))[0], 401)
                self.assertEqual(request(port, "POST", "/api/geography", json.dumps(rules), token)[0], 201)
                self.assertEqual(request(port, "POST", "/api/geography", json.dumps(rules), token)[0], 400)
            with running_server(geography_path=path) as port:
                status, body = request(port, "GET", "/api/intelligence")
                self.assertEqual(status, 200)
                result = json.loads(body)["geofences"]
                self.assertEqual(result["zones"][0]["id"], "gate")
                self.assertEqual(result["routes"][0]["corridorM"], 150)

    def test_dynamic_replan_and_durable_lock(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "optimization.json"
            session = PlanningSession(demo_scenario(), state_path=path)
            before = session.view()
            chosen = before["plan"]["plans"][0]
            self.assertEqual(chosen["inboundRouteId"], "A-B-ECO")
            self.assertNotEqual(chosen["outboundVehicleId"], chosen["inboundVehicleId"])
            self.assertGreater(chosen["slackUsedMinutes"], 0)
            self.assertEqual(len(before["scenario"]["vehicles"]), 5)

            update = {"eventId": "delay", "type": "inbound_eta_updated", "shipmentId": "ORDER_001", "delayMinutes": 12}
            after = session.apply(update)
            current = after["plan"]["plans"][0]
            self.assertEqual(current["inboundRouteId"], "A-B-FAST")
            self.assertEqual(chosen["arrivalAt"], current["arrivalAt"])
            self.assertGreater(after["revision"], before["revision"])
            self.assertEqual(session.apply(update)["revision"], after["revision"])

            with self.assertRaises(PlanningError) as conflict:
                session.apply({**update, "delayMinutes": 13})
            self.assertEqual(conflict.exception.status, 409)
            with self.assertRaises(PlanningError):
                session.apply({"eventId": "stale-lock", "type": "plan_locked", "shipmentId": "ORDER_001",
                               "expectedRevision": before["revision"]})
            locked = session.apply({"eventId": "lock", "type": "plan_locked", "shipmentId": "ORDER_001",
                                    "expectedRevision": after["revision"]})
            reopened = PlanningSession(demo_scenario(), state_path=path).view()
            self.assertEqual(reopened["lockedShipments"], ["ORDER_001"])
            self.assertEqual(reopened["plan"], locked["plan"])
            self.assertEqual(reopened["eventHistory"][0]["eventId"], "lock")

    def test_fuel_and_business_routes_feed_the_remote_dashboard(self):
        scenario = demo_scenario()
        session = PlanningSession(scenario)
        stream = PlanningStream(session, "isolated_results")
        engine = FleetIntelligence()
        coordinates = scenario["sites"][0]
        for i, at in enumerate((scenario["now"], scenario["now"] + 10)):
            raw = {
                "event_type": "fleet_telemetry", "asset_id": "TRUCK_001", "asset_type": "heavy_vehicle",
                "timestamp": iso_timestamp(at), "heading_deg": 90, "speed_kmh": 0, "ignition_on": True,
                "fuel_consumption_lph": 36, "fuel_level_pct": 58, "odometer_km": 12000,
                "gps": {"latitude": coordinates["latitude"], "longitude": coordinates["longitude"], "accuracy_m": 3},
            }
            normalized = normalize_event(raw)
            rows = list(telemetry_routes(normalized, Destinations("normalized"), engine,
                                         observe=lambda point, quality: stream.observe(point, quality, i * 16)))
            self.assertEqual([topic for topic, _, _ in rows], ["normalized", "isolated_results"])
            self.assertEqual(rows[0][2]["assetType"], "heavy_vehicle")
        latest = rows[-1][2]["snapshot"]
        self.assertAlmostEqual(latest["telemetry"]["TRUCK_001"]["observedFuelLiters"], 0.1)

        candidate_before = latest["plan"]["plans"][0]["outboundVehicleId"]
        event = {"eventId": "truck-down", "type": "vehicle_updated", "vehicleId": candidate_before, "available": False}
        for malformed in ({**event, "type": []}, {**event, "availableAt": "2026-11-29T02:00:00"}):
            with self.assertRaises(PlanningError):
                stream.business(json.dumps(malformed).encode())
        self.assertEqual(session.view()["revision"], latest["revision"])
        output, key, envelope = stream.business(json.dumps(event).encode())
        self.assertEqual((output, key), ("isolated_results", b"fleetguard-optimization"))
        self.assertNotEqual(envelope["snapshot"]["plan"]["plans"][0]["outboundVehicleId"], candidate_before)

        token = "fixture-only-optimization-ingest"
        planning_token = "fixture-only-optimization-read-key"
        with TemporaryDirectory() as directory, running_server(
            mode="live", log_dir=directory, ingest_token=token, planning=RemotePlanning(), planning_token=planning_token,
        ) as port:
            status, body = request(port, "GET", "/api/optimization")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"enabled": True, "canWrite": False, "requiresToken": True, "locked": True})
            status, body = request(port, "GET", "/api/optimization", token=planning_token)
            self.assertTrue(json.loads(body)["waiting"])
            self.assertEqual(request(port, "POST", "/api/optimization/result", json.dumps(envelope))[0], 401)
            self.assertEqual(request(port, "POST", "/api/optimization/result", json.dumps(envelope), token)[0], 202)
            status, body = request(port, "GET", "/api/optimization", token=planning_token)
            remote = json.loads(body)
            self.assertEqual(status, 200)
            self.assertEqual(remote["plan"], envelope["snapshot"]["plan"])
            self.assertEqual(remote["mode"], "remote")
            self.assertFalse(remote["canWrite"])
            self.assertEqual(request(port, "POST", "/api/optimization/events", json.dumps(event), planning_token)[0], 405)

    def test_order_entry_and_authentication_in_standard_http_server(self):
        session = PlanningSession(demo_scenario())
        token = "fixture-only-optimization-write-key"
        with running_server(planning=session, planning_token=token) as port:
            scenario = session.view()["scenario"]
            event = {"type": "shipment_created", "eventId": "create-order", "shipment": {
                **scenario["shipments"][0], "id": "ORDER_TEST", "releaseAt": scenario["now"] + 300,
                "deadlineAt": scenario["now"] + 12000,
            }}
            self.assertEqual(request(port, "POST", "/api/optimization/events", json.dumps(event))[0], 401)
            bad = {**event, "shipment": {**event["shipment"], "originId": "B"}}
            self.assertEqual(request(port, "POST", "/api/optimization/events", json.dumps(bad), token)[0], 400)
            bad = {**event, "shipment": {**event["shipment"], "releaseAt": "invalid"}}
            self.assertEqual(request(port, "POST", "/api/optimization/events", json.dumps(bad), token)[0], 400)
            status, body = request(port, "POST", "/api/optimization/events", json.dumps(event), token)
            self.assertEqual(status, 200)
            self.assertEqual(len(json.loads(body)["scenario"]["shipments"]), 3)
            status, body = request(port, "GET", "/optimization.js")
            self.assertEqual(status, 200)
            self.assertIn(b"createOptimizationView", body)


if __name__ == "__main__":
    unittest.main()
