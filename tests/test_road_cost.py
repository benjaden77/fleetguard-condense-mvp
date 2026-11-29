"""Test road-provider parsing and synthetic route observations without external requests."""

import json
import unittest
from io import BytesIO
from urllib.error import HTTPError
from unittest.mock import Mock

from fleetguard.road_cost import (
    RoadCostConfig, RoadCostModel, RouteProvider, RouteProviderError, route_provider_from_env,
)
from fleetguard.telemetry import iso_timestamp, parse_timestamp


_START = parse_timestamp("2026-07-06T08:00:00Z")
_M_PER_DEG = 111_195
_TRUSTED = {"accepted": True, "trusted": True}
_UNTRUSTED = {"accepted": True, "trusted": False}
_REJECTED = {"accepted": False, "trusted": False}
_A = {"id": "a", "latitude": 49.41, "longitude": 8.68}
_B = {"id": "b", "latitude": 49.43, "longitude": 8.71}
_VEHICLE = {
    "lengthM": 12, "widthM": 2.5, "heightM": 4, "grossWeightKg": 18_000,
    "axleLoadKg": 8000, "hazmat": False, "fuelLitersPer100Km": 30, "maxCargoKg": 8000,
}


def _feature(coords, distance, duration):
    return {
        "geometry": {"type": "LineString", "coordinates": coords},
        "properties": {"summary": {"distance": distance, "duration": duration}},
    }


def _reply(*features):
    return BytesIO(json.dumps({"type": "FeatureCollection", "features": features}).encode("utf-8"))


def _route(distance=120, *, reverse=False, fuel=None):
    coordinates = [[0, 0], [0, distance / _M_PER_DEG]]
    return {
        "id": "fixture", "fromId": "a", "toId": "b", "hgvAllowed": True,
        "coordinates": list(reversed(coordinates)) if reverse else coordinates,
        "distanceKm": distance / 1000, "durationMinutes": 3, "fuelLiters": fuel, "estimateSource": "fixture_baseline",
    }


def _sample(when, east, fuel, odometer=None):
    return {
        "vehicleId": "lab-truck", "timestamp": iso_timestamp(_START + when),
        "latitude": 0, "longitude": east / _M_PER_DEG, "fuelConsumptionLph": fuel, "odometerKm": odometer,
    }


class RouteProviderTests(unittest.TestCase):
    def test_official_ors_https_alternatives_and_profile_constraints(self):
        opener = Mock()
        opener.open.return_value = _reply(
            _feature([[8.68, 49.41], [8.71, 49.43]], 3000, 180),
            _feature([[8.68, 49.41], [8.70, 49.42], [8.71, 49.43]], 4000, 250),
        )
        provider = RouteProvider("ors", api_key="test-key", opener=opener)
        first, second = provider.candidates(_A, _B, vehicle=_VEHICLE)

        self.assertEqual(first["coordinates"], [[49.41, 8.68], [49.43, 8.71]])
        self.assertEqual((first["distanceKm"], first["durationMinutes"], first["fuelLiters"]), (3, 3, 0.9))
        self.assertEqual(first["maxCargoKg"], 8000)
        self.assertTrue(first["hgvAllowed"])
        self.assertEqual(first["evaluatedHgvProfile"]["grossWeightKg"], 18_000)
        self.assertNotEqual(first["id"], second["id"])
        self.assertGreater(second["distanceKm"], first["distanceKm"])

        request, = opener.open.call_args.args
        self.assertEqual(request.full_url, "https://api.heigit.org/openrouteservice/v2/directions/driving-hgv/geojson")
        self.assertEqual(request.get_header("Authorization"), "test-key")
        payload = json.loads(request.data)
        self.assertEqual(payload["coordinates"], [[8.68, 49.41], [8.71, 49.43]])
        self.assertEqual(payload["alternative_routes"]["target_count"], 3)
        options = payload["options"]
        self.assertEqual(options["vehicle_type"], "hgv")
        self.assertEqual(options["profile_params"]["restrictions"]["weight"], 18)
        self.assertEqual(options["profile_params"]["restrictions"]["axleload"], 8)
        self.assertNotIn("maxCargoKg", request.data.decode("utf-8"))

    def test_unsupported_alternatives_retry_primary_with_same_profile(self):
        opener = Mock()
        opener.open.side_effect = [
            HTTPError("https://api.heigit.org/", 400, "unsupported", {}, BytesIO(b"{}")),
            _reply(_feature([[8.68, 49.41], [8.71, 49.43]], 3000, 180)),
        ]
        route, = RouteProvider("ors", api_key="test-key", opener=opener).candidates(_A, _B, vehicle=_VEHICLE)
        self.assertTrue(route["hgvAllowed"])
        first, second = [json.loads(call.args[0].data) for call in opener.open.call_args_list]
        self.assertIn("alternative_routes", first)
        self.assertNotIn("alternative_routes", second)
        self.assertEqual(first["options"], second["options"])

    def test_provider_requires_explicit_opt_in_and_marks_unknown_profile(self):
        self.assertEqual(route_provider_from_env({}).candidates(_A, _B), [])
        with self.assertRaisesRegex(ValueError, "FLEET_ORS_API_KEY"):
            route_provider_from_env({"FLEET_ROUTE_PROVIDER": "ors"})
        opener = Mock()
        opener.open.return_value = _reply(_feature([[8.68, 49.41], [8.71, 49.43]], 3000, 180))
        route, = RouteProvider("ors", api_key="test-key", opener=opener).candidates(_A, _B, vehicle={"heightM": 4})
        self.assertIsNone(route["hgvAllowed"])
        self.assertIsNone(route["fuelLiters"])
        self.assertNotIn("maxCargoKg", route)
        self.assertIsNone(route_provider_from_env({"FLEET_ROUTE_PROVIDER": "demo"}).candidates(_A, _B)[0]["hgvAllowed"])

    def test_provider_error_is_redacted_and_demo_fallback_is_labeled(self):
        opener = Mock()
        opener.open.side_effect = TimeoutError("raw secret that may not escape")
        with self.assertRaises(RouteProviderError) as caught:
            RouteProvider("ors", api_key="test-key", opener=opener).candidates(_A, _B)
        self.assertNotIn("raw secret", str(caught.exception))
        route, = RouteProvider("ors", api_key="test-key", opener=opener, fallback="demo").candidates(_A, _B, vehicle=_VEHICLE)
        self.assertEqual(route["estimateSource"], "demo_straight_line")
        self.assertEqual(route["fallbackReason"], "openrouteservice_unavailable")
        self.assertIsNone(route["hgvAllowed"])


class RoadCostModelTests(unittest.TestCase):
    def test_integrates_rate_and_prefers_recent_directional_type_and_time_evidence(self):
        model = RoadCostModel()
        for index, rate in enumerate((12, 24, 36, 48)):
            model.observe(_sample(index * 10, index * 40, rate), _TRUSTED, "hgv")
        result = model.estimate(_route(), vehicle_type="hgv", departure_at=_START + 40, now_seconds=_START + 40)
        self.assertEqual(result["travelEstimateSource"], "telemetry_vehicle_type_time_bucket")
        self.assertEqual(result["fuelEstimateSource"], "telemetry_vehicle_type_time_bucket")
        self.assertAlmostEqual(result["durationMinutes"], 0.5, places=3)
        self.assertAlmostEqual(result["fuelLiters"], 0.25, places=3)
        evidence = result["roadEvidence"]
        self.assertEqual(evidence["sampleCount"], 3)
        self.assertEqual(evidence["observedDurationSeconds"], 30)
        self.assertEqual(evidence["observedFuelLiters"], 0.25)
        self.assertEqual(evidence["travelCoveragePct"], 100.0)

        different_time = model.estimate(_route(), vehicle_type="hgv", departure_at=_START + 32_400, now_seconds=_START + 40)
        self.assertEqual(different_time["travelEstimateSource"], "telemetry_vehicle_type")
        for route, kind, now in (
            (_route(reverse=True), "hgv", _START + 40),
            (_route(), "light", _START + 40),
            (_route(), "hgv", _START + 8 * 86400),
        ):
            fallback = model.estimate(route, vehicle_type=kind, departure_at=now, now_seconds=now)
            self.assertEqual(fallback["durationMinutes"], 3)
            self.assertIsNone(fallback["fuelLiters"])
            self.assertEqual(fallback["roadEvidence"]["sampleCount"], 0)

    def test_quality_gaps_and_odometer_resets_never_add_fuel_and_low_samples_fall_back(self):
        model = RoadCostModel(RoadCostConfig(max_gap_seconds=15))
        for when, east, rate, odometer, quality in (
            (0, 0, 18, 10, _TRUSTED),
            (0, 20, 98, 10.02, _REJECTED),
            (10, 40, 18, 10.04, _TRUSTED),
            (20, 60, 88, 10.06, _UNTRUSTED),
            (30, 80, 18, 10.08, _TRUSTED),
            (40, 100, 18, 1, _TRUSTED),
            (75, 140, 18, 1.04, _TRUSTED),
            (70, 120, 88, 1.02, _TRUSTED),
            (85, 180, 18, 1.08, _TRUSTED),
        ):
            model.observe(_sample(when, east, rate, odometer), quality, "hgv")
        outcome = model.estimate(_route(200, fuel=0.6), vehicle_type="hgv", departure_at=_START + 86, now_seconds=_START + 86)
        self.assertEqual(outcome["durationMinutes"], 3)
        self.assertEqual(outcome["fuelLiters"], 0.6)
        self.assertEqual(outcome["roadEvidence"]["sampleCount"], 2)
        self.assertEqual(outcome["roadEvidence"]["observedDurationSeconds"], 20)
        self.assertEqual(outcome["roadEvidence"]["observedFuelLiters"], 0.1)
