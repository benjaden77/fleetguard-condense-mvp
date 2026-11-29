"""English presentation of known v3.0 planning labels in a v3.1 viewer."""

import json
import unittest
from copy import deepcopy
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import cloud_view
from fleetguard.planning_english import localize_legacy_planning_view
from test_cloud_runtime import _request, _serve


def _legacy_snapshot(mode="remote"):
    return {
        "mode": mode,
        "revision": 3,
        "recommendationReason": "\u71c3\u6cb9\u66f4\u65b0\u3001\u4e0a\u6e38 ETA \u66f4\u65b0",
        "eventHistory": [
            {"type": "shipment_created", "reason": "\u65b0\u589e\u8ba2\u5355\uff0c\u91cd\u65b0\u5206\u914d\u8f66\u8f86\u548c\u6708\u53f0"},
            {"type": "operator_note", "reason": "\u53f8\u673a\u5df2\u786e\u8ba4"},
        ],
        "scenario": {"sites": [
            {"id": "A", "name": "\u51fa\u53d1\u4ed3 A", "latitude": 11.8643, "longitude": 75.3553},
            {"id": "B", "name": "\u4e2d\u8f6c\u7ad9 B", "latitude": 43.1, "longitude": 75.5529},
            {"id": "private", "name": "\u53f8\u673a\u505c\u8f66\u573a", "latitude": 10.3, "longitude": 70},
        ]},
    }


class PlanningEnglishTests(unittest.TestCase):
    def test_only_exact_generated_text_and_matching_fixture_sites_are_localized(self):
        stored = _legacy_snapshot()
        view = localize_legacy_planning_view(deepcopy(stored))
        self.assertEqual(view["revision"], 3)
        self.assertEqual(view["recommendationReason"], "Fuel level updated, Inbound ETA updated")
        self.assertEqual(view["eventHistory"][0]["reason"], "Shipment added. Replanning vehicle and dock assignments.")
        self.assertEqual(view["eventHistory"][1]["reason"], "\u53f8\u673a\u5df2\u786e\u8ba4")
        self.assertEqual([item["name"] for item in view["scenario"]["sites"]], [
            "Origin Depot A", "\u4e2d\u8f6c\u7ad9 B", "\u53f8\u673a\u505c\u8f66\u573a",
        ])
        self.assertEqual(stored["scenario"]["sites"][0]["name"], "\u51fa\u53d1\u4ed3 A")
        localize_legacy_planning_view(view)
        self.assertEqual(view["scenario"]["sites"][0]["name"], "Origin Depot A")
        live_config = _legacy_snapshot("live")
        self.assertEqual(localize_legacy_planning_view(live_config)["scenario"]["sites"][0]["name"], "\u51fa\u53d1\u4ed3 A")

    def test_local_proxy_localizes_legacy_remote_plans_without_changing_access_flags(self):
        gateway = ThreadingHTTPServer(("127.0.0.1", 0), cloud_view.FleetGuardHandler)
        legacy = json.dumps({**_legacy_snapshot(), "requiresToken": True, "canWrite": False}).encode()
        with (
            _serve(gateway) as port,
            patch.object(cloud_view, "CLOUD_URL", "https://gateway.example.test/legacy"),
            patch.object(cloud_view, "forward_dispatch", return_value=(200, legacy)),
        ):
            status, _, body = _request(port, "GET", "/api/optimization")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["requiresToken"])
        self.assertFalse(data["canWrite"])
        self.assertEqual(data["scenario"]["sites"][0]["name"], "Origin Depot A")
