"""Validate benchmark accounting and deterministic planning/telemetry fixtures."""

import unittest

from fleetguard.optimizer import STRATEGIES
from fleetguard.planning import PlanningSession
from fleetguard.planning_scenario import demo_scenario
from fleetguard.quality import QualityEngine
from fleetguard.telemetry import normalize_event
from scripts.benchmark import run_benchmark
from scripts.scenario_simulator import SCENARIO_NAMES, build_fixture, iter_events


class ScenarioSimulatorTests(unittest.TestCase):
    def test_labeled_event_streams_are_deterministic_and_playable(self):
        for scenario in SCENARIO_NAMES:
            with self.subTest(scenario=scenario):
                first = list(iter_events(scenario, seed=7, samples=3))
                self.assertEqual(first, list(iter_events(scenario, seed=7, samples=3)))
                session = PlanningSession(demo_scenario())
                quality = QualityEngine()
                received = []
                for event in first:
                    if "type" in event:
                        session.apply(event)
                        received.append(event["eventId"])
                    else:
                        point = normalize_event(event)
                        self.assertIsNotNone(point)
                        self.assertTrue(quality.observe(point)["trusted"])
                self.assertEqual(len(received), len(set(received)))

    def test_seeded_variations_and_stream_selection(self):
        normal, _ = build_fixture("normal", 7)
        disrupted, _ = build_fixture("simultaneous_orders", 7)
        self.assertEqual(len(disrupted["shipments"]), len(normal["shipments"]) + 1)
        self.assertNotEqual(
            list(iter_events("simultaneous_orders", seed=7, stream="business")),
            list(iter_events("simultaneous_orders", seed=18, stream="business")),
        )
        self.assertTrue(all("type" in item for item in iter_events("normal", stream="business")))
        self.assertTrue(all("event_type" in item for item in iter_events("normal", stream="telemetry")))


class BenchmarkTests(unittest.TestCase):
    def test_all_strategies_use_paired_trials_and_explicit_denominators(self):
        result = run_benchmark((7,), ("normal", "occupied_docks", "eco_slack"))
        self.assertEqual(result["trialsPerStrategy"], 3)
        self.assertEqual(tuple(result["strategies"]), STRATEGIES)
        for trial in result["trials"]:
            counts = {item["orderRequests"] for item in trial["results"].values()}
            self.assertEqual(len(counts), 1)
            for row in trial["results"].values():
                utilization = row["metrics"]["plannedVehicleUtilizationPct"]
                if row["feasible"]:
                    self.assertGreaterEqual(utilization, 0)
                    self.assertLessEqual(utilization, 100)
                    self.assertLessEqual(row["bookedVehicleMinutes"], row["availableVehicleMinutes"])
                else:
                    self.assertIsNone(utilization)
                    self.assertIsNone(row["metrics"]["fuelLiters"])
        for strategy, totals in result["strategies"].items():
            with self.subTest(strategy=strategy):
                self.assertEqual(totals["orderRequests"], 6)
                self.assertLessEqual(totals["onTimeOrders"], totals["scheduledOrders"])
                self.assertEqual(
                    totals["feasibleTrials"] + totals["infeasibleTrials"] + totals["undeterminedTrials"], 3,
                )
                self.assertEqual(totals["computeLatencyMs"]["sampleCount"], 3)
                self.assertEqual(totals["feasibleMetrics"]["fuelLiters"]["sampleCount"], totals["feasibleTrials"])
