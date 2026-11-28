"""Smoke tests for the repeatable P0 acceptance scenario and load runner."""

import unittest

from scripts.validate_p0 import run_load, run_scenario


class P0ScenarioTests(unittest.TestCase):
    def test_labeled_injections_match_and_control_stays_clear(self):
        result = run_scenario()
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["matchedTransitions"], result["expectedTransitions"])
        self.assertEqual(result["controlAlertCount"], 0)
        self.assertEqual(result["duplicateEventIds"], 0)

    def test_local_load_reports_all_observations_without_a_timing_requirement(self):
        result = run_load(5, 4)
        self.assertEqual(result["inputEvents"], 20)
        self.assertEqual(result["trustedEvents"], 20)
        self.assertGreater(result["eventsPerSecond"], 0)
