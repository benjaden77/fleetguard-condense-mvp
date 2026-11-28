import unittest

from fleetguard.anomaly import domain_event
from fleetguard.risk import RiskEngine
from fleetguard.telemetry import iso_timestamp


class RiskEngineTests(unittest.TestCase):
    def test_quality_remains_separate_and_alert_evidence_decays_after_recovery(self):
        engine = RiskEngine(window_seconds=60)
        engine.observe(
            {"vehicleId": "A", "timestamp": iso_timestamp(0)},
            {"accepted": True, "score": 30, "reasons": ["impossible_gps_jump"]},
        )
        engine.observe(
            {"vehicleId": "B", "timestamp": iso_timestamp(0)},
            {"accepted": True, "score": 100, "reasons": []},
        )
        started = domain_event("B", "overspeed", 10, "warning", "started", {})
        resolved = domain_event("B", "overspeed", 20, "warning", "resolved", {})
        engine.record_alerts([started, started])
        b, a = engine.snapshot(10)
        self.assertEqual([b["vehicleId"], a["vehicleId"]], ["B", "A"])
        self.assertEqual((b["score"], a["score"], a["qualityScore"]), (12, 0, 30))
        self.assertEqual(a["qualityReasons"], ["impossible_gps_jump"])
        self.assertEqual(len(b["contributions"]), 1)

        engine.record_alerts([resolved, started])
        at_20 = engine.snapshot(20)[0]
        self.assertLess(at_20["score"], b["score"])
        self.assertFalse(at_20["contributions"][0]["active"])
        self.assertLess(engine.snapshot(40)[0]["score"], at_20["score"])
        self.assertEqual([row["score"] for row in engine.snapshot(80)], [0, 0])

    def test_caps_repeated_transient_alerts_per_type_and_keeps_critical_evidence(self):
        engine = RiskEngine()
        engine.record_alerts([
            domain_event("A", "harsh_braking", second, "warning", "occurred", {})
            for second in range(10)
        ])
        engine.record_alerts([domain_event("A", "overheating", 10, "critical", "started", {})])
        risk, = engine.snapshot(10)
        self.assertEqual(len(risk["contributions"]), 2)
        self.assertEqual(risk["score"], 38.4)
        self.assertEqual(risk["level"], "medium")
