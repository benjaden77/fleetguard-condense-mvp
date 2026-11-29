"""Durable dispatch tasks and operator alert lifecycle for trusted geofence evidence."""

from collections import Counter, defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from statistics import median
from threading import RLock
from uuid import uuid4

from .telemetry import iso_timestamp, parse_timestamp


_SYSTEM_ACTOR = "FleetGuard"
_CONTROL = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")
_ALERT_COLUMNS = """SELECT a.*, t.title AS task_title, t.vehicle_id,
    t.zone_id AS destination_zone_id FROM dispatch_alert a JOIN dispatch_task t ON a.task_id = t.id"""
_SCHEMA = """
CREATE TABLE IF NOT EXISTS dispatch_task (
    id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    vehicle_id TEXT NOT NULL,
    zone_id TEXT NOT NULL,
    origin_zone_id TEXT,
    window_start REAL NOT NULL,
    window_end REAL NOT NULL,
    max_dwell_minutes REAL NOT NULL,
    created_at REAL NOT NULL,
    created_by TEXT NOT NULL,
    arrival_at REAL,
    departure_at REAL
);
CREATE INDEX IF NOT EXISTS dispatch_task_target ON dispatch_task (vehicle_id, zone_id);
CREATE INDEX IF NOT EXISTS dispatch_task_origin ON dispatch_task (vehicle_id, origin_zone_id);
CREATE TABLE IF NOT EXISTS dispatch_alert (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES dispatch_task (id),
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    zone_id TEXT NOT NULL,
    state TEXT NOT NULL,
    detected_at REAL NOT NULL,
    resolved_at REAL,
    condition_resolved_at REAL,
    assignee TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    details TEXT NOT NULL,
    UNIQUE (task_id, kind)
);
CREATE TABLE IF NOT EXISTS dispatch_history (
    sequence INTEGER PRIMARY KEY,
    alert_id TEXT NOT NULL REFERENCES dispatch_alert (id),
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    at REAL NOT NULL,
    note TEXT,
    assignee TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_history_alert ON dispatch_history (alert_id, sequence);
CREATE TABLE IF NOT EXISTS dispatch_transition (
    vehicle_id TEXT NOT NULL,
    zone_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    at REAL NOT NULL,
    PRIMARY KEY (vehicle_id, zone_id, kind, at)
);
CREATE TABLE IF NOT EXISTS dispatch_request (
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    result_id TEXT NOT NULL,
    PRIMARY KEY (scope, key)
);
"""


class DispatchError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _text(value, label, limit, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str):
        raise DispatchError(400, f"{label} must be text.")
    if _CONTROL.search(value) or len(value) > limit:
        raise DispatchError(400, f"{label} must contain at most {limit} characters and no control characters.")
    normalized = value.strip()
    if normalized:
        return normalized
    if optional:
        return None
    raise DispatchError(400, f"{label} is required.")


def _time(value, label):
    try:
        return parse_timestamp(value)
    except ValueError:
        raise DispatchError(400, f"{label} must be a valid ISO 8601 timestamp with a time zone.") from None


def _when(value):
    return iso_timestamp(value) if value is not None else None


def _fingerprint(*fields):
    return sha256(json.dumps(fields, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _task(row, now):
    arrival, departure = row["arrival_at"], row["departure_at"]
    start, end = row["window_start"], row["window_end"]
    if departure is not None:
        status = "departed"
    elif arrival is not None:
        status = "arrived"
    else:
        status = "overdue" if now > end else "scheduled"
    timeliness = None
    if arrival is not None:
        timeliness = "early" if arrival < start else "late" if arrival > end else "on_time"
    return {
        "id": row["id"], "title": row["title"], "vehicleId": row["vehicle_id"],
        "zoneId": row["zone_id"], "originZoneId": row["origin_zone_id"],
        "windowStart": _when(start), "windowEnd": _when(end), "maxDwellMinutes": row["max_dwell_minutes"],
        "arrivalAt": _when(arrival), "departureAt": _when(departure), "status": status, "timeliness": timeliness,
        "createdAt": _when(row["created_at"]), "createdBy": row["created_by"],
    }


def _history_row(row):
    return {
        "action": row["action"], "actor": row["actor"], "at": _when(row["at"]),
        "note": row["note"], "assignee": row["assignee"],
    }


def _alert(row, history):
    return {
        "id": row["id"], "taskId": row["task_id"], "taskTitle": row["task_title"],
        "vehicleId": row["vehicle_id"], "zoneId": row["zone_id"], "destinationZoneId": row["destination_zone_id"],
        "type": row["kind"], "severity": row["severity"], "status": row["state"],
        "detectedAt": _when(row["detected_at"]), "resolvedAt": _when(row["resolved_at"]),
        "conditionActive": row["condition_resolved_at"] is None,
        "conditionResolvedAt": _when(row["condition_resolved_at"]),
        "assignee": row["assignee"], "version": row["version"],
        "details": json.loads(row["details"]), "history": history,
    }


def _metrics(tasks, alerts):
    tasks_by_status = Counter(task["status"] for task in tasks)
    timeliness = Counter(task["timeliness"] for task in tasks if task["timeliness"] is not None)
    alerts_by_status = Counter(alert["status"] for alert in alerts)
    arrivals = timeliness.total()
    excess = [
        max(0, alert["details"]["observedDwellSeconds"] - alert["details"]["limitSeconds"])
        for alert in alerts if alert["type"] in {"dwell_exceeded", "origin_dwell_exceeded"}
    ]
    time_to_ack = []
    for alert in alerts:
        ack = next((item for item in alert["history"] if item["action"] == "acknowledge"), None)
        if ack is not None:
            time_to_ack.append(max(0, parse_timestamp(ack["at"]) - parse_timestamp(alert["detectedAt"])))
    return {
        "totalTasks": len(tasks), "scheduledTasks": tasks_by_status["scheduled"],
        "overdueTasks": tasks_by_status["overdue"], "arrivedTasks": tasks_by_status["arrived"],
        "departedTasks": tasks_by_status["departed"], "verifiedArrivals": arrivals,
        "earlyArrivals": timeliness["early"], "onTimeArrivals": timeliness["on_time"],
        "lateArrivals": timeliness["late"],
        "onTimeRatePct": round(100 * timeliness["on_time"] / arrivals, 1) if arrivals else None,
        "openAlerts": alerts_by_status["open"], "acknowledgedAlerts": alerts_by_status["acknowledged"],
        "inProgressAlerts": alerts_by_status["in_progress"], "closedAlerts": alerts_by_status["closed"],
        "activeConditions": sum(alert["conditionActive"] for alert in alerts),
        "averageExcessDwellSeconds": round(sum(excess) / len(excess), 3) if excess else None,
        "excessDwellObservationCount": len(excess),
        "medianTimeToAckSeconds": round(median(time_to_ack), 3) if time_to_ack else None,
        "timeToAckObservationCount": len(time_to_ack),
    }


def _observed_dwell(value):
    # A duration is evidence only when the upstream geofence computes it
    # from accepted samples between an entry and the last trusted observation.
    return value if type(value) in (int, float) and 0 <= value <= 315_576_000_000 else None


def _transition_stream(geofences, events, now):
    transitions = {}
    occupancy = {}
    for item in geofences.get("occupancy", ()):
        if item.get("stale") is not False:
            continue
        vehicle, zone = item["vehicleId"], item["zoneId"]
        entry = parse_timestamp(item["enteredAt"])
        measured = _observed_dwell(item.get("dwellSeconds"))
        if entry > now or measured is None:
            continue
        occupancy[(vehicle, zone)] = (entry, min(now, entry + measured), item.get("estimatedEntry") is False)
        if item.get("estimatedEntry") is False:
            transitions[(entry, vehicle, zone, "geofence_enter")] = {}
    for event in events:
        kind = event.get("type")
        if kind not in {"geofence_enter", "geofence_exit"}:
            continue
        entry = parse_timestamp(event["timestamp"])
        if entry <= now:
            details = event["details"]
            transitions[(entry, event["vehicleId"], details["zoneId"], kind)] = details
    return occupancy, sorted(transitions.items())


class DispatchStore:
    """Persist a single dispatch ledger across request threads and restarts."""

    def __init__(self, path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=5)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(_SCHEMA)

    def close(self):
        with self._lock:
            self._db.close()

    @contextmanager
    def _transaction(self, *, write=True):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield self._db
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

    @staticmethod
    def _prior_request(db, scope, request, fingerprint):
        if request is None:
            return None
        row = db.execute(
            "SELECT fingerprint, result_id FROM dispatch_request WHERE scope = ? AND key = ?", (scope, request),
        ).fetchone()
        if row is None:
            return None
        if row["fingerprint"] != fingerprint:
            raise DispatchError(409, "This requestId was already used with a different payload.")
        return row["result_id"]

    @staticmethod
    def _remember_request(db, scope, request, fingerprint, result):
        if request is not None:
            db.execute("INSERT INTO dispatch_request VALUES (?, ?, ?, ?)", (scope, request, fingerprint, result))

    def create_task(self, payload, now_seconds, *, vehicle_ids, zone_ids):
        if not isinstance(payload, dict):
            raise DispatchError(400, "The task must be a JSON object.")
        title = _text(payload.get("title"), "Task title", 120)
        vehicle = _text(payload.get("vehicleId"), "Vehicle ID", 128)
        zone = _text(payload.get("zoneId"), "Destination geofence", 128)
        origin = _text(payload.get("originZoneId"), "Origin geofence", 128, optional=True)
        start = _time(payload.get("windowStart"), "Window start")
        end = _time(payload.get("windowEnd"), "Window end")
        actor = _text(payload.get("actor", "dispatcher"), "Operator", 80)
        request = _text(payload.get("requestId"), "requestId", 128, optional=True)
        maximum = payload.get("maxDwellMinutes")
        if not (type(maximum) in (int, float) and 0 < maximum <= 1440):
            raise DispatchError(400, "The dwell limit must be greater than 0 and at most 1,440 minutes.")
        if end <= start:
            raise DispatchError(400, "The window end must be later than its start.")
        if origin is not None and origin == zone:
            raise DispatchError(400, "Choose distinct origin and destination geofences.")
        values = (title, vehicle, zone, origin, start, end, float(maximum))
        fingerprint = _fingerprint(*values)
        request_fingerprint = _fingerprint(fingerprint, actor)
        with self._transaction() as db:
            result = self._prior_request(db, "create_task", request, request_fingerprint)
            if result is not None:
                row = db.execute("SELECT * FROM dispatch_task WHERE id = ?", (result,)).fetchone()
                return _task(row, now_seconds)
            row = db.execute("SELECT * FROM dispatch_task WHERE fingerprint = ?", (fingerprint,)).fetchone()
            if row is None:
                if vehicle not in vehicle_ids:
                    raise DispatchError(400, "Select a known vehicle.")
                if zone not in zone_ids or (origin is not None and origin not in zone_ids):
                    raise DispatchError(400, "Select a configured geofence.")
                identifier = uuid4().hex
                db.execute(
                    """INSERT INTO dispatch_task
                    (id, fingerprint, title, vehicle_id, zone_id, origin_zone_id, window_start, window_end,
                     max_dwell_minutes, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (identifier, fingerprint, *values, now_seconds, actor),
                )
                row = db.execute("SELECT * FROM dispatch_task WHERE id = ?", (identifier,)).fetchone()
                if now_seconds > end:
                    self._late(db, row, now_seconds)
            self._remember_request(db, "create_task", request, request_fingerprint, row["id"])
            return _task(row, now_seconds)

    @staticmethod
    def _add_history(db, alert_id, action, actor, when, note=None, assignee=None):
        db.execute(
            "INSERT INTO dispatch_history (alert_id, action, actor, at, note, assignee) VALUES (?, ?, ?, ?, ?, ?)",
            (alert_id, action, actor, when, note, assignee),
        )

    def _raise(self, db, task, kind, at, zone, details):
        identifier = _fingerprint(task["id"], kind)[:32]
        cursor = db.execute(
            """INSERT INTO dispatch_alert (id, task_id, kind, severity, zone_id, state, detected_at, details)
            VALUES (?, ?, ?, 'warning', ?, 'open', ?, ?) ON CONFLICT (task_id, kind) DO NOTHING""",
            (identifier, task["id"], kind, zone, at, json.dumps(details, ensure_ascii=False, allow_nan=False)),
        )
        if cursor.rowcount:
            self._add_history(db, identifier, "opened", _SYSTEM_ACTOR, at)

    def _late(self, db, task, when):
        self._raise(db, task, "late_arrival", when, task["zone_id"], {"windowEnd": _when(task["window_end"])})

    def _resolve(self, db, task, kind, when):
        alert = db.execute(
            """SELECT id FROM dispatch_alert
            WHERE task_id = ? AND kind = ? AND condition_resolved_at IS NULL""",
            (task["id"], kind),
        ).fetchone()
        if alert is not None:
            db.execute("UPDATE dispatch_alert SET condition_resolved_at = ? WHERE id = ?", (when, alert["id"]))
            self._add_history(db, alert["id"], "condition_resolved", _SYSTEM_ACTOR, when)

    def _dwell(self, db, task, kind, start, latest, zone, now_seconds):
        limit = task["max_dwell_minutes"] * 60
        if latest - start < limit:
            return
        details = {
            "startedAt": _when(start), "lastObservedAt": _when(latest), "thresholdAt": _when(start + limit),
            "observedDwellSeconds": round(latest - start, 3), "limitSeconds": round(limit, 3),
        }
        alert = db.execute(
            "SELECT id, details, condition_resolved_at FROM dispatch_alert WHERE task_id = ? AND kind = ?",
            (task["id"], kind),
        ).fetchone()
        if alert is None:
            self._raise(db, task, kind, now_seconds, zone, details)
        elif alert["condition_resolved_at"] is None:
            previous = json.loads(alert["details"])
            if (
                previous["startedAt"] == details["startedAt"]
                and previous["observedDwellSeconds"] < details["observedDwellSeconds"]
            ):
                db.execute("UPDATE dispatch_alert SET details = ? WHERE id = ?", (json.dumps(details), alert["id"]))

    def _enter(self, db, when, vehicle, zone, now_seconds):
        candidates = db.execute(
            """SELECT * FROM dispatch_task WHERE vehicle_id = ? AND zone_id = ? AND arrival_at IS NULL
            AND created_at <= ?""", (vehicle, zone, when),
        ).fetchall()
        if not candidates:
            return

        # One observed entry serves one assignment. Prefer a matching window
        # and otherwise use the closest scheduled interval for early/late arrivals.
        def priority(item):
            delta = max(item["window_start"] - when, when - item["window_end"], 0)
            return delta, item["window_end"], item["created_at"], item["id"]

        task = min(candidates, key=priority)
        db.execute("UPDATE dispatch_task SET arrival_at = ? WHERE id = ?", (when, task["id"]))
        if when > task["window_end"]:
            self._late(db, task, now_seconds)
        self._resolve(db, task, "late_arrival", when)
        self._resolve(db, task, "origin_dwell_exceeded", when)

    @staticmethod
    def _exit_evidence(when, evidence):
        entered_at = evidence.get("enteredAt")
        last_inside_at = evidence.get("lastInsideAt")
        dwell = _observed_dwell(evidence.get("dwellSeconds"))
        entered_at = parse_timestamp(entered_at) if entered_at else (when - dwell if dwell is not None else None)
        last_inside_at = parse_timestamp(last_inside_at) if last_inside_at else None
        if last_inside_at is not None and not (entered_at is not None and entered_at <= last_inside_at < when):
            last_inside_at = None
        return entered_at, last_inside_at

    def _exit(self, db, when, vehicle, zone, evidence, now_seconds):
        entered_at, last_inside_at = self._exit_evidence(when, evidence)
        if evidence.get("estimatedEntry") is not True:
            if entered_at is None:
                row = db.execute(
                    """SELECT MAX(at) FROM dispatch_transition WHERE vehicle_id = ? AND zone_id = ?
                    AND kind = 'geofence_enter' AND at < ?""", (vehicle, zone, when),
                ).fetchone()
                entered_at = row[0]
            if entered_at is not None:
                task = db.execute(
                    """SELECT * FROM dispatch_task WHERE vehicle_id = ? AND zone_id = ?
                    AND arrival_at BETWEEN ? AND ? AND departure_at IS NULL
                    ORDER BY arrival_at DESC, id LIMIT 1""",
                    (vehicle, zone, entered_at - 0.002, entered_at + 0.002),
                ).fetchone()
                if task is not None and task["arrival_at"] < when:
                    if last_inside_at is not None:
                        self._dwell(db, task, "dwell_exceeded", task["arrival_at"], last_inside_at, zone, now_seconds)
                    db.execute("UPDATE dispatch_task SET departure_at = ? WHERE id = ?", (when, task["id"]))
                    self._resolve(db, task, "dwell_exceeded", when)

        pending_origins = db.execute(
            """SELECT * FROM dispatch_task WHERE vehicle_id = ? AND origin_zone_id = ? AND created_at <= ?
            AND (arrival_at IS NULL OR arrival_at > ?)""", (vehicle, zone, when, when),
        ).fetchall()
        for task in pending_origins:
            if last_inside_at is not None:
                self._dwell(
                    db, task, "origin_dwell_exceeded", max(task["created_at"], entered_at),
                    last_inside_at, zone, now_seconds,
                )
            self._resolve(db, task, "origin_dwell_exceeded", when)

    def sync(self, now_seconds, geofences, events):
        occupancy, transitions = _transition_stream(geofences, events, now_seconds)
        with self._transaction() as db:
            for (when, vehicle, zone, kind), evidence in transitions:
                cursor = db.execute(
                    "INSERT OR IGNORE INTO dispatch_transition VALUES (?, ?, ?, ?)", (vehicle, zone, kind, when),
                )
                if not cursor.rowcount:
                    continue
                if kind == "geofence_enter":
                    self._enter(db, when, vehicle, zone, now_seconds)
                else:
                    self._exit(db, when, vehicle, zone, evidence, now_seconds)

            active_tasks = db.execute("SELECT * FROM dispatch_task WHERE departure_at IS NULL")
            for task in active_tasks:
                vehicle, zone, origin = task["vehicle_id"], task["zone_id"], task["origin_zone_id"]
                arrival = task["arrival_at"]
                if arrival is None:
                    if now_seconds > task["window_end"]:
                        self._late(db, task, now_seconds)
                    if origin and (observed := occupancy.get((vehicle, origin))):
                        entry, latest, _ = observed
                        self._dwell(
                            db, task, "origin_dwell_exceeded", max(entry, task["created_at"]), latest, origin, now_seconds,
                        )
                elif observed := occupancy.get((vehicle, zone)):
                    entry, latest, verified = observed
                    if verified and abs(entry - arrival) <= 0.002:
                        self._dwell(db, task, "dwell_exceeded", arrival, latest, zone, now_seconds)

    def snapshot(self, now_seconds):
        with self._transaction(write=False) as db:
            tasks = [
                _task(row, now_seconds)
                for row in db.execute("SELECT * FROM dispatch_task ORDER BY window_start, id")
            ]
            history = defaultdict(list)
            for row in db.execute("SELECT * FROM dispatch_history ORDER BY sequence"):
                history[row["alert_id"]].append(_history_row(row))
            alerts = [
                _alert(row, history[row["id"]])
                for row in db.execute(_ALERT_COLUMNS + " ORDER BY a.detected_at DESC, a.id")
            ]
            return {"tasks": tasks, "alerts": alerts, "metrics": _metrics(tasks, alerts)}

    @staticmethod
    def _read_alert(db, alert_id):
        row = db.execute(_ALERT_COLUMNS + " WHERE a.id = ?", (alert_id,)).fetchone()
        if row is None:
            raise DispatchError(404, "Alert not found.")
        return row

    def update_alert(self, alert_id, payload, now_seconds):
        if not isinstance(payload, dict):
            raise DispatchError(400, "The alert action must be a JSON object.")
        action = payload.get("action")
        if action not in ("acknowledge", "assign", "close"):
            raise DispatchError(400, "Choose acknowledge, assign, or close.")
        actor = _text(payload.get("actor"), "Operator", 80)
        note = _text(payload.get("note"), "Action note", 500, optional=action != "close")
        assignee = _text(payload.get("assignee"), "Assignee", 80, optional=action != "assign")
        if action != "assign" and assignee is not None:
            raise DispatchError(400, "An assignee is allowed only for an assign action.")
        request = _text(payload.get("requestId"), "requestId", 128, optional=True)
        version = payload.get("version")
        if version is not None and (type(version) is not int or not 0 < version < 2**63):
            raise DispatchError(400, "The version must be a positive integer.")
        scope = f"update_alert:{alert_id}"
        fingerprint = _fingerprint(action, actor, note, assignee)
        with self._transaction() as db:
            row = self._read_alert(db, alert_id)
            prior = self._prior_request(db, scope, request, fingerprint)
            if prior is None:
                if version is not None and row["version"] != version:
                    raise DispatchError(409, "The alert has changed. Refresh and try again.")
                # Keep resolution time distinct from telemetry recovery and
                # keep equivalent retries from duplicating the operator audit.
                last = db.execute(
                    """SELECT action, actor, note, assignee FROM dispatch_history WHERE alert_id = ?
                    AND action IN ('acknowledge', 'assign', 'close') ORDER BY sequence DESC LIMIT 1""",
                    (alert_id,),
                ).fetchone()
                retry = last is not None and tuple(last) == (action, actor, note, assignee)
                if not retry:
                    state = row["state"]
                    if state == "closed" or (action == "acknowledge" and state != "open"):
                        raise DispatchError(409, "This action is unavailable in the alert's current state.")
                    next_state = {"acknowledge": "acknowledged", "assign": "in_progress", "close": "closed"}[action]
                    db.execute(
                        """UPDATE dispatch_alert SET state = ?, assignee = ?, resolved_at = ?,
                        version = version + 1 WHERE id = ?""",
                        (next_state, assignee if action == "assign" else row["assignee"],
                         now_seconds if action == "close" else None, alert_id),
                    )
                    self._add_history(db, alert_id, action, actor, now_seconds, note, assignee)
                    row = self._read_alert(db, alert_id)
                self._remember_request(db, scope, request, fingerprint, alert_id)
            return _alert(row, [
                _history_row(item)
                for item in db.execute("SELECT * FROM dispatch_history WHERE alert_id = ? ORDER BY sequence", (alert_id,))
            ])
