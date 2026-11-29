import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fleetguard.dispatch import DispatchError, DispatchStore
from fleetguard.telemetry import iso_timestamp, parse_timestamp


BASE = parse_timestamp("2026-11-29T00:00:00Z")
ZONES = {"yard", "hub", "dock"}
VEHICLES = {"A", "B", "C"}


def instant(seconds):
    return iso_timestamp(BASE + seconds)


def transition(seconds, kind, *, vehicle="A", zone="dock", **details):
    return {
        "type": f"geofence_{kind}", "vehicleId": vehicle, "timestamp": instant(seconds),
        "details": {"zoneId": zone, **details},
    }


def presence(seconds, dwell, *, vehicle="A", zone="dock", estimated=False, stale=False):
    return {
        "vehicleId": vehicle, "zoneId": zone, "enteredAt": instant(seconds), "dwellSeconds": dwell,
        "estimatedEntry": estimated, "stale": stale,
    }


def task_input(**fields):
    return {
        "title": "\u5317\u7ad9\u5378\u8d27", "vehicleId": "A", "zoneId": "dock",
        "windowStart": instant(20), "windowEnd": instant(60), "maxDwellMinutes": 0.5, **fields,
    }


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.store = DispatchStore(":memory:")
        self.addCleanup(self.store.close)

    def create(self, *, now=0, store=None, **fields):
        return (store or self.store).create_task(task_input(**fields), BASE + now, vehicle_ids=VEHICLES, zone_ids=ZONES)

    def sync(self, now, *events, occupancy=()):
        self.store.sync(BASE + now, {"occupancy": occupancy}, events)
        return self.store.snapshot(BASE + now)

    def test_window_early_equal_boundary_and_late_requires_verified_entry(self):
        early_task = self.create()
        on_time_task = self.create(vehicleId="B")
        late_task = self.create(vehicleId="C")
        before = self.sync(61, occupancy=[
            presence(30, 31, vehicle="C", estimated=True),
            presence(50, 11, vehicle="B", stale=True),
        ])
        self.assertEqual(before["metrics"]["overdueTasks"], 3)
        self.assertEqual(before["metrics"]["verifiedArrivals"], 0)

        snapshot = self.sync(
            80, transition(70, "enter", vehicle="C"), transition(15, "enter"),
            transition(60, "enter", vehicle="B"),
        )
        by_id = {task["id"]: task for task in snapshot["tasks"]}
        self.assertEqual(by_id[early_task["id"]]["timeliness"], "early")
        self.assertEqual(by_id[on_time_task["id"]]["timeliness"], "on_time")
        self.assertEqual(by_id[late_task["id"]]["timeliness"], "late")
        self.assertEqual(snapshot["metrics"]["onTimeRatePct"], 33.3)
        self.assertEqual(snapshot["metrics"]["overdueTasks"], 0)
        self.assertEqual(snapshot["metrics"]["activeConditions"], 0)
        self.assertEqual(snapshot["metrics"]["openAlerts"], 3)

    def test_one_entry_matches_closest_window_and_no_departure_after_unobserved_gap(self):
        pending = self.create(title="\u66f4\u65e9\u7684\u4efb\u52a1", windowStart=instant(2), windowEnd=instant(15))
        matched = self.create(title="\u76ee\u7684\u5730\u4efb\u52a1")
        work = self.sync(30, transition(30, "enter"))
        by_id = {task["id"]: task for task in work["tasks"]}
        self.assertEqual(by_id[pending["id"]]["status"], "overdue")
        self.assertEqual(by_id[matched["id"]]["arrivalAt"], instant(30))
        gap = self.sync(99, transition(99, "exit", enteredAt=instant(75), lastInsideAt=instant(90),
                                      dwellSeconds=24, estimatedEntry=True))
        self.assertEqual({task["id"]: task for task in gap["tasks"]}[matched["id"]]["status"], "arrived")
        self.assertEqual([alert["type"] for alert in gap["alerts"]], ["late_arrival"])

        work = self.sync(110, transition(110, "enter"))
        by_id = {task["id"]: task for task in work["tasks"]}
        self.assertEqual(by_id[pending["id"]]["arrivalAt"], instant(110))
        self.assertEqual(by_id[matched["id"]]["arrivalAt"], instant(30))
        exited = self.sync(120, transition(120, "exit", enteredAt=instant(110), lastInsideAt=instant(118),
                                           dwellSeconds=10, estimatedEntry=False))
        by_id = {task["id"]: task for task in exited["tasks"]}
        self.assertIsNone(by_id[matched["id"]]["departureAt"])
        self.assertEqual(by_id[pending["id"]]["departureAt"], instant(120))

    def test_dwell_uses_last_known_inside_and_measures_origin_and_destination_separately(self):
        task = self.create(originZoneId="yard")
        snapshot = self.sync(35, occupancy=[presence(0, 35, zone="yard", estimated=True)])
        origin, = snapshot["alerts"]
        self.assertEqual((origin["type"], origin["zoneId"]), ("origin_dwell_exceeded", "yard"))
        self.assertEqual(origin["destinationZoneId"], "dock")
        self.assertEqual(snapshot["metrics"]["averageExcessDwellSeconds"], 5)

        snapshot = self.sync(46, occupancy=[
            presence(0, 44, zone="yard", estimated=True, stale=True),
            presence(40, 6, zone="dock"),
        ])
        self.assertEqual(snapshot["metrics"]["averageExcessDwellSeconds"], 5)
        self.assertEqual(snapshot["tasks"][0]["arrivalAt"], instant(40))
        self.assertFalse(snapshot["alerts"][0]["conditionActive"])

        advanced = self.sync(88, occupancy=[presence(40, 48)])
        alerts = {alert["type"]: alert for alert in advanced["alerts"]}
        self.assertEqual(advanced["metrics"]["excessDwellObservationCount"], 2)
        self.assertEqual(advanced["metrics"]["averageExcessDwellSeconds"], 11.5)
        self.assertEqual(alerts["dwell_exceeded"]["details"]["lastObservedAt"], instant(88))

        exited = self.sync(100, transition(100, "exit", enteredAt=instant(40), lastInsideAt=instant(95),
                                          dwellSeconds=60, estimatedEntry=False))
        alerts = {alert["type"]: alert for alert in exited["alerts"]}
        self.assertEqual(exited["tasks"][0]["id"], task["id"])
        self.assertEqual(exited["tasks"][0]["status"], "departed")
        self.assertFalse(alerts["dwell_exceeded"]["conditionActive"])
        self.assertEqual(alerts["dwell_exceeded"]["status"], "open")
        self.assertEqual(exited["metrics"]["averageExcessDwellSeconds"], 15)

    def test_exit_sample_alone_does_not_overstate_inside_time(self):
        self.create()
        left = self.sync(
            80, transition(25, "enter"), transition(80, "exit", enteredAt=instant(25),
            lastInsideAt=instant(49), dwellSeconds=55, estimatedEntry=False),
        )
        self.assertEqual(left["tasks"][0]["status"], "departed")
        self.assertEqual(left["alerts"], [])

    def test_alert_transitions_version_retries_and_recovery_independent_of_manual_close(self):
        self.create()
        late, = self.sync(70)["alerts"]
        self.assertEqual(late["version"], 1)
        ack_input = {"action": "acknowledge", "actor": "\u963f\u6587", "version": 1, "requestId": "ack-once"}
        ack = self.store.update_alert(late["id"], ack_input, BASE + 76)
        self.assertEqual((ack["status"], ack["version"]), ("acknowledged", 2))
        self.assertEqual(self.store.snapshot(BASE + 76)["metrics"]["medianTimeToAckSeconds"], 6)
        assigned = self.store.update_alert(late["id"], {
            "action": "assign", "actor": "\u963f\u6587", "assignee": "Amy", "version": 2,
        }, BASE + 78)
        self.assertEqual((assigned["status"], assigned["version"], assigned["assignee"]), ("in_progress", 3, "Amy"))
        refreshed_retry = self.store.update_alert(late["id"], ack_input, BASE + 79)
        self.assertEqual(refreshed_retry, assigned)

        with self.assertRaises(DispatchError) as stale:
            self.store.update_alert(late["id"], {
                "action": "close", "actor": "Sam", "version": 2, "note": "\u5df2\u8054\u7edc\u53f8\u673a",
            }, BASE + 80)
        self.assertEqual(stale.exception.status, 409)
        with self.assertRaises(DispatchError) as missing_note:
            self.store.update_alert(late["id"], {
                "action": "close", "actor": "Sam", "version": 3, "note": "  ",
            }, BASE + 80)
        self.assertEqual(missing_note.exception.status, 400)
        closed = self.store.update_alert(late["id"], {
            "action": "close", "actor": "Sam", "note": "\u5df2\u8054\u7edc\u53f8\u673a", "version": 3,
        }, BASE + 81)
        self.assertEqual((closed["status"], closed["conditionActive"]), ("closed", True))
        after = self.sync(90, transition(90, "enter"))
        alert, = after["alerts"]
        self.assertEqual(alert["resolvedAt"], instant(81))
        self.assertEqual(alert["conditionResolvedAt"], instant(90))
        self.assertEqual(alert["status"], "closed")
        self.assertEqual(alert["version"], 4)
        self.assertEqual([item["action"] for item in alert["history"]], [
            "opened", "acknowledge", "assign", "close", "condition_resolved",
        ])
        self.assertEqual(after["metrics"]["timeToAckObservationCount"], 1)

    def test_ignores_events_before_creation_and_defers_future_evidence(self):
        self.create(now=10)
        future = transition(25, "enter")
        snapshot = self.sync(20, transition(5, "enter"), future, occupancy=[presence(25, 0)])
        self.assertEqual(snapshot["metrics"]["scheduledTasks"], 1)
        self.assertIsNone(snapshot["tasks"][0]["arrivalAt"])
        snapshot = self.sync(25, future)
        self.assertEqual(snapshot["tasks"][0]["arrivalAt"], instant(25))

    def test_task_validation_idempotent_file_reopen_and_threaded_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dispatch.sqlite3"
            store = DispatchStore(path)
            try:
                with ThreadPoolExecutor(4) as workers:
                    created = list(workers.map(lambda _: self.create(store=store, requestId="task-once"), range(8)))
                self.assertEqual(len({task["id"] for task in created}), 1)
                self.assertEqual(self.create(store=store)["id"], created[0]["id"])
                with self.assertRaises(DispatchError) as conflict:
                    self.create(store=store, requestId="task-once", title="\u5176\u4ed6\u4efb\u52a1")
                self.assertEqual(conflict.exception.status, 409)
                store.sync(BASE + 85, {"occupancy": []}, [transition(82, "enter")])
            finally:
                store.close()
            reopened = DispatchStore(path)
            try:
                reopened.sync(BASE + 90, {"occupancy": []}, [transition(82, "enter")])
                snapshot = reopened.snapshot(BASE + 90)
                self.assertEqual(snapshot["metrics"]["totalTasks"], 1)
                self.assertEqual(snapshot["tasks"][0]["arrivalAt"], instant(82))
                self.assertEqual(snapshot["alerts"][0]["detectedAt"], instant(85))
                self.assertEqual(snapshot["alerts"][0]["conditionResolvedAt"], instant(82))
                self.assertEqual([item["action"] for item in snapshot["alerts"][0]["history"]], [
                    "opened", "condition_resolved",
                ])
            finally:
                reopened.close()

        for bad in (
            {"windowEnd": instant(1)}, {"maxDwellMinutes": True}, {"maxDwellMinutes": float("nan")},
            {"zoneId": "fake"}, {"vehicleId": "unknown"}, {"originZoneId": "dock"},
            {"title": "\u53f0\u8d26\x00"},
        ):
            with self.subTest(bad=bad), self.assertRaises(DispatchError) as invalid:
                self.create(**bad)
            self.assertEqual(invalid.exception.status, 400)
