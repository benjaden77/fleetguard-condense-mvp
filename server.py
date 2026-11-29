import hmac
import json
import os
import re
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, unquote, urlsplit

from fleetguard.dashboard import DashboardIntelligence, public_point
from fleetguard.demo import DemoSource
from fleetguard.dispatch import DispatchError, DispatchStore
from fleetguard.dispatch_proxy import DISPATCH_READ_PATH, MAX_DISPATCH_JSON_BYTES, OPTIMIZATION_PATH, OPTIMIZATION_EVENTS
from fleetguard.live_ingest import MAX_REQUEST_BYTES, LiveIngest, timestamp_now, valid_token
from fleetguard.log_source import LogSource
from fleetguard.planning import PlanningError, RemotePlanning, planning_from_env
from fleetguard.settings import intelligence_options
from fleetguard.simulation_runtime import SIMULATION_PATH, simulation_command, simulation_from_env, simulation_run_id
from fleetguard.telemetry import iso_timestamp, parse_timestamp


PUBLIC = Path(__file__).resolve().parent / "public"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),

    "/index.html": ("index.html", "text/html; charset=utf-8"),

    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/optimization-v31.css": ("optimization-v31.css", "text/css; charset=utf-8"),
    "/simulation.css": ("simulation.css", "text/css; charset=utf-8"),
    "/fleet-monitor.css": ("fleet-monitor.css", "text/css; charset=utf-8"),

    "/app.js": ("app.js", "text/javascript; charset=utf-8"),

    "/intelligence.js": ("intelligence.js", "text/javascript; charset=utf-8"),
    "/fleet-monitor.js": ("fleet-monitor.js", "text/javascript; charset=utf-8"),
    "/geography.js": ("geography.js", "text/javascript; charset=utf-8"),

    "/dispatch.js": ("dispatch.js", "text/javascript; charset=utf-8"),

    "/optimization.js": ("optimization.js", "text/javascript; charset=utf-8"),
    "/simulation.js": ("simulation.js", "text/javascript; charset=utf-8"),

    "/gps-map.js": ("gps-map.js", "text/javascript; charset=utf-8"),

    "/real-map.js": ("real-map.js", "text/javascript; charset=utf-8"),

    "/vendor/leaflet/leaflet.js": (
        "vendor/leaflet/leaflet.js",
        "text/javascript; charset=utf-8"
    ),

    "/vendor/leaflet/leaflet.css": (
        "vendor/leaflet/leaflet.css",
        "text/css; charset=utf-8"
    ),
}
DISPATCH_TASKS = "/api/dispatch/tasks"
GEOGRAPHY = "/api/geography"
DISPATCH_ALERT = re.compile(r"/api/dispatch/alerts/([A-Za-z0-9_-]{1,64})")
_DEMO_ZONES = [
    {"id": "demo-depot", "name": "Demo Depot", "category": "stop", "latitude": 11.889, "longitude": 75.745, "radiusM": 400},
    {"id": "demo-yard", "name": "Demo Transfer Yard", "category": "stop", "latitude": 11.899, "longitude": 75.754, "radiusM": 380},
]

TRACK_ROUTE = re.compile(r"/api/vehicles/([^/]+)/track")


class RequestError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class FleetHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 20

    def log_message(self, *_):
        pass

    def send_data(self, status, content, content_type, cache_control, headers):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in headers.items():
            self.send_header(name, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, status, body, **headers):
        content = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_data(status, content, "application/json; charset=utf-8", "no-store", headers)

    def safe_request(self, handler):
        try:
            handler(urlsplit(self.path))
        except (RequestError, DispatchError, PlanningError) as error:
            self.close_connection = True
            if error.status == 401 and self.command == "POST" and not self._post_body_started:
                self.discard_rejected_body()
            self.send_json(error.status, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (OSError, ValueError, sqlite3.Error) as error:
            print(f"FleetGuard request failed: {type(error).__name__}", flush=True)
            self.close_connection = True
            self.send_json(503, {"error": "Fleet data is temporarily unavailable. Check the log directory and service status."})

    def do_GET(self):
        self.safe_request(self.get_route)

    def do_POST(self):
        self._post_body_started = False
        self.safe_request(self.post_route)

    def discard_rejected_body(self):
        # A small unread body can reset the connection before the client receives the 401.
        if self.headers.get("Transfer-Encoding"):
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if not 0 < length <= MAX_DISPATCH_JSON_BYTES:
            return
        previous_timeout = self.connection.gettimeout()
        deadline = monotonic() + 0.1
        try:
            while length and (remaining := deadline - monotonic()) > 0:
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(length)
                if not chunk:
                    break
                length -= len(chunk)
        except OSError:
            pass
        finally:
            self.connection.settimeout(previous_timeout)

    def get_route(self, url):
        if url.path == SIMULATION_PATH:
            return self.send_json(200, self.server.simulation_response(self.authorized_panel(self.server.planning_auth)))

        if url.path == "/api/fleet":
            return self.send_json(200, self.server.fleet_response())

        if url.path == OPTIMIZATION_PATH:
            return self.send_optimization()

        if url.path == DISPATCH_READ_PATH:
            if url.query:
                raise RequestError(400, "The dispatch endpoint accepts no query parameters.")
            return self.send_dispatch()

        if url.path == "/api/intelligence":
            return self.send_json(200, self.server.intelligence_response())

        if url.path == GEOGRAPHY:
            enabled = self.server.geography_enabled
            token = self.server.dispatch_auth
            return self.send_json(200, {"enabled": enabled, "canWrite": enabled and self.authorized_panel(token),
                                        "requiresToken": enabled and token is not None})

        if track_route := TRACK_ROUTE.fullmatch(url.path):
            return self.send_track(track_route.group(1), url.query)

        if url.path == "/api/telemetry" and self.server.ingest:
            return self.send_json(405, {"error": "Use a POST request."}, Allow="POST")

        if asset := ASSETS.get(url.path):
            filename, content_type = asset
            return self.send_data(200, (PUBLIC / filename).read_bytes(), content_type, "no-cache", {})

        return self.send_json(404, {"error": "Page not found."})

    def send_track(self, encoded_id, query):
        if re.search(r"%(?![a-f0-9]{2})", encoded_id, re.IGNORECASE):
            raise RequestError(400, "The vehicle ID is invalid.")
        try:
            vehicle_id = unquote(encoded_id, errors="strict")
        except UnicodeDecodeError:
            raise RequestError(400, "The vehicle ID is invalid.") from None

        params = parse_qs(query, keep_blank_values=True)
        try:
            start = parse_timestamp(params["start"][0]) if "start" in params else -float("inf")
            end = parse_timestamp(params["end"][0]) if "end" in params else float("inf")
        except ValueError:
            raise RequestError(400, "Provide valid ISO 8601 timestamps, with the start at or before the end.") from None
        if start > end:
            raise RequestError(400, "Provide valid ISO 8601 timestamps, with the start at or before the end.")

        trusted = params.get("trusted") == ["1"]
        points = self.server.track_response(vehicle_id, trusted)
        if points is None:
            return self.send_json(404, {"error": "Vehicle not found."})
        in_range = [public_point(point) for point in points if start <= parse_timestamp(point["timestamp"]) <= end]
        if trusted and self.server.planning:
            for point in in_range:
                if position := self.server.planning.match_road_position(point):
                    point["roadPosition"] = position
        return self.send_json(200, {"vehicleId": vehicle_id, "points": in_range})

    def post_route(self, url):
        if url.path == SIMULATION_PATH:
            if not self.authorized_panel(self.server.planning_auth):
                raise RequestError(401, "A valid optimization token or local connection is required.")
            status, response = self.server.simulation_operation(self.read_json(MAX_DISPATCH_JSON_BYTES))
            return self.send_json(status, response)

        if url.path == GEOGRAPHY:
            if not self.server.geography_enabled:
                raise RequestError(404, "Geography editing is unavailable.")
            if not self.authorized_panel(self.server.dispatch_auth):
                raise RequestError(401, "A valid dispatch token or local connection is required.")
            payload = self.read_json(MAX_DISPATCH_JSON_BYTES)
            try:
                changes = self.server.add_geography(payload)
            except ValueError as error:
                raise RequestError(400, str(error)) from None
            return self.send_json(201, changes)
        if url.path == OPTIMIZATION_EVENTS:
            return self.post_optimization()
        if url.path == "/api/optimization/result":
            return self.accept_optimization_result()
        alert_route = DISPATCH_ALERT.fullmatch(url.path)
        if url.path == DISPATCH_TASKS or alert_route:
            if url.query:
                raise RequestError(400, "Dispatch operations accept no query parameters.")
            return self.post_dispatch(alert_route.group(1) if alert_route else None)
        if url.path != "/api/telemetry":
            self.close_connection = True
            return self.send_json(405, {"error": "Use a GET request."}, Allow="GET")
        ingest = self.server.ingest
        if not ingest:
            raise RequestError(404, "Live telemetry ingestion is disabled.")
        if not ingest.authorized(self.headers.get("Authorization", "")):
            raise RequestError(401, "The telemetry ingestion token is invalid.")
        payload = self.read_json()
        status, result = ingest.receive(payload)
        return self.send_json(status, result)

    def authorized_panel(self, credential):
        authorization = self.headers.get("Authorization", "")
        if credential is not None:
            return hmac.compare_digest(authorization.encode("latin-1"), credential)

        host = self.headers.get("Host", "")
        if not re.fullmatch(r"(?:localhost|127[.]0[.]0[.]1)(?::[0-9]{1,5})?", host, re.I):
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin.casefold() == f"http://{host.casefold()}"

    def send_dispatch(self):
        enabled = self.server.dispatch is not None
        requires_token = enabled and self.server.dispatch_auth is not None
        authorized = enabled and self.authorized_panel(self.server.dispatch_auth)
        flags = {"enabled": enabled, "canWrite": authorized, "requiresToken": requires_token, "locked": enabled and not authorized}
        if not authorized:
            return self.send_json(200, {**flags, "tasks": [], "alerts": [], "metrics": {}})
        return self.send_json(200, {**self.server.dispatch_operation(), **flags})

    def post_dispatch(self, alert_id):
        if self.server.dispatch is None:
            raise RequestError(404, "Dispatch is disabled.")
        if not self.authorized_panel(self.server.dispatch_auth):
            raise RequestError(401, "The dispatch token or request origin is invalid.")
        payload = self.read_json(MAX_DISPATCH_JSON_BYTES)
        if alert_id is not None:
            alert = self.server.dispatch_operation(payload, alert_id=alert_id)
            return self.send_json(200, {"alert": alert})
        task = self.server.dispatch_operation(payload)
        return self.send_json(201, {"task": task})

    def send_optimization(self):
        planner = self.server.planning
        authorized = planner is not None and self.authorized_panel(self.server.planning_auth)
        flags = {
            "enabled": planner is not None,
            "canWrite": authorized and not isinstance(planner, RemotePlanning),
            "requiresToken": planner is not None and self.server.planning_auth is not None,
            "locked": planner is not None and not authorized,
        }
        return self.send_json(200, {**(planner.view() if authorized else {}), **flags})

    def post_optimization(self):
        planner = self.server.planning
        if planner is None or isinstance(planner, RemotePlanning):
            raise RequestError(405, "This connection provides read-only optimization results.")
        if not self.authorized_panel(self.server.planning_auth):
            raise RequestError(401, "The planning token or request origin is invalid.")
        payload = self.read_json(MAX_DISPATCH_JSON_BYTES)
        result = self.server.simulation.sync_event(payload) if self.server.simulation else planner.apply(payload)
        return self.send_json(200, result)

    def accept_optimization_result(self):
        planner = self.server.planning
        if not isinstance(planner, RemotePlanning) or self.server.ingest is None:
            raise RequestError(404, "Optimization result ingestion is disabled.")
        if not self.server.ingest.authorized(self.headers.get("Authorization", "")):
            raise RequestError(401, "The optimization result ingestion token is invalid.")
        payload = self.read_json(1024 * 1024)
        if self.server.simulation_run:
            if (not isinstance(payload, dict) or payload.get("runId") != self.server.simulation_run
                    or not isinstance(payload.get("snapshot"), dict)
                    or payload["snapshot"].get("runId") not in (None, self.server.simulation_run)):
                raise RequestError(409, "The plan belongs to a different simulation run.")
            payload["snapshot"]["runId"] = self.server.simulation_run
        return self.send_json(202, {"accepted": planner.accept(payload)})

    def read_json(self, maximum=MAX_REQUEST_BYTES):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "Use application/json.")
        raw = self.read_body(maximum)
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            raise RequestError(400, "Send valid UTF-8 JSON.") from None

    def read_body(self, maximum=MAX_REQUEST_BYTES):
        self._post_body_started = True
        transfer_encoding = self.headers.get("Transfer-Encoding", "").lower().strip()
        content_length = self.headers.get("Content-Length")
        if transfer_encoding:
            if transfer_encoding != "chunked" or content_length is not None:
                raise RequestError(400, "This request encoding is unsupported.")
            return self.read_chunked_body(maximum)

        try:
            length = int(content_length or "")
        except ValueError:
            raise RequestError(411, "Provide a valid Content-Length header.") from None
        if length < 0:
            raise RequestError(411, "Provide a valid Content-Length header.")
        if length > maximum:
            raise RequestError(413, f"The request body exceeds the {maximum // 1024} KiB limit.")
        data = self.rfile.read(length)
        if len(data) != length:
            raise RequestError(400, "The request body is incomplete.")
        return data

    def read_chunked_body(self, maximum):
        body = bytearray()
        while True:
            size_line = self.rfile.readline(1025)
            size_text = size_line.split(b";", 1)[0].strip()
            if not size_line.endswith(b"\r\n") or not re.fullmatch(rb"[0-9a-fA-F]{1,8}", size_text):
                raise RequestError(400, "The chunked request body is invalid.")
            size = int(size_text, 16)
            if size == 0:
                for _ in range(32):
                    trailer = self.rfile.readline(1025)
                    if trailer == b"\r\n":
                        return body
                    if not trailer.endswith(b"\r\n"):
                        break
                raise RequestError(400, "The chunked request trailer is invalid.")
            if len(body) + size > maximum:
                raise RequestError(413, f"The request body exceeds the {maximum // 1024} KiB limit.")
            chunk = self.rfile.read(size + 2)
            if len(chunk) != size + 2 or not chunk.endswith(b"\r\n"):
                raise RequestError(400, "The request body is incomplete.")
            body.extend(chunk[:-2])


_READ_DISPATCH = object()


class FleetServer(ThreadingHTTPServer):
    def __init__(self, port=0, *, mode="demo", log_dir="logs", refresh_ms=3000, stale_ms=30000,
                 ingest_token=None, rule_config=None, dispatch_path=None, dispatch_token=None,
                 planning=None, planning_token=None, geography_path=None,
                 simulation=None, simulation_run=None, simulation_publish=None):
        if dispatch_token is not None and not valid_token(dispatch_token):
            raise ValueError("FLEET_DISPATCH_TOKEN must contain at least 24 visible ASCII characters")
        if planning_token is not None and not valid_token(planning_token):
            raise ValueError("FLEET_OPTIMIZATION_TOKEN must contain at least 24 visible ASCII characters")
        self.simulation = simulation
        self.simulation_run = simulation_run_id(simulation_run) if simulation_run is not None else None
        if self.simulation_run:
            log_dir = Path(log_dir) / self.simulation_run
            log_dir.mkdir(parents=True, exist_ok=True)
        self.simulation_publish = simulation_publish
        self.planning = simulation.planner if simulation else planning
        self.planning_auth = f"Bearer {planning_token}".encode("ascii") if planning_token is not None else None
        self.mode = mode
        self.log_dir = Path(log_dir)
        self.refresh_ms = refresh_ms
        self.stale_ms = stale_ms
        options = intelligence_options(rule_config, offline_seconds=stale_ms / 1000)
        if mode == "demo" and rule_config is None and dispatch_path is not None:
            options["zones"] = _DEMO_ZONES
        self.geography_enabled = mode == "demo" or bool(geography_path)
        self.intelligence = DashboardIntelligence(
            options, collect_dispatch=dispatch_path is not None,
            planning=None if simulation else planning, geography_path=geography_path,
        )
        self.ingest = LiveIngest(log_dir, ingest_token) if mode == "live" else None
        self.source = simulation or (DemoSource(stale_ms=stale_ms) if mode == "demo" else LogSource(log_dir, refresh_ms))
        self.dispatch = None
        self.dispatch_auth = f"Bearer {dispatch_token}".encode("ascii") if dispatch_token is not None else None
        self._dispatch_lock = threading.Lock()
        self._telemetry_lock = threading.Lock()
        super().__init__(("127.0.0.1", port), FleetHandler)
        try:
            if dispatch_path is not None:
                self.dispatch = DispatchStore(dispatch_path)
        except (OSError, sqlite3.Error):
            self.server_close()
            raise

    def fleet_response(self):
        with self._telemetry_lock:
            snapshot = self.source.snapshot()
            now = self._sample_clock(snapshot)
            quality = {key: value for key, value in snapshot.items() if key not in {"tracks", "orderedEvents"}}
            metadata = self.ingest.metadata() if self.ingest else {}
            vehicles = self.intelligence.fleet(snapshot, now, self.stale_ms)
            if self.simulation_run:
                vehicles = [vehicle for vehicle in vehicles if vehicle.get("runId") == self.simulation_run]
                wall_now = time.time()
                for vehicle in vehicles:
                    arrived = vehicle.get("receivedAt")
                    vehicle["stale"] = not arrived or wall_now - parse_timestamp(arrived) >= self.stale_ms / 1000
            return {
                "mode": self.mode,
                "serverTime": timestamp_now(),
                **({"simulationTime": iso_timestamp(now)} if self.simulation or self.simulation_run and vehicles else {}),
                "refreshMs": self.refresh_ms,
                "staleMs": self.stale_ms,
                **quality,
                **metadata,
                "vehicles": vehicles,
            }

    def _hosted_simulation_clock(self, snapshot, planning):
        stamps = []
        if planning.get("runId") == self.simulation_run and planning.get("generatedAt") is not None:
            try:
                stamps.append(parse_timestamp(planning["generatedAt"]))
            except ValueError:
                pass
        rows = snapshot.get("orderedEvents")
        if rows is None:
            rows = (point for track in snapshot["tracks"].values() for point in track)
        latest = max(
            (row.get("simulationTime", row["timestamp"]) for row in rows if row.get("runId") == self.simulation_run),
            default=None,
        )
        if latest is not None:
            stamps.append(parse_timestamp(latest))
        return max(stamps, default=None)

    def _sample_clock(self, snapshot):
        if self.simulation:
            return parse_timestamp(snapshot["simulationTime"])
        if self.simulation_run:
            planning = self.planning.view() if self.planning else {}
            return self._hosted_simulation_clock(snapshot, planning) or 0
        return time.time()

    def simulation_response(self, authorized):
        if not (self.simulation or self.simulation_run):
            return {"enabled": False, "canWrite": False}
        if not authorized or (self.simulation_run and self.planning_auth is None):
            return {"enabled": True, "canWrite": False, "locked": True, "requiresToken": True}
        if self.simulation:
            return self.simulation.view()
        planning = self.planning.view() if self.planning else {}
        with self._telemetry_lock:
            snapshot = self.source.snapshot()
            clock = self._hosted_simulation_clock(snapshot, planning)
            simulation_time = iso_timestamp(clock) if clock is not None else None
        if planning.get("runId") != self.simulation_run:
            return {"enabled": True, "canWrite": False, "waiting": True, "runId": self.simulation_run,
                    "simulationTime": simulation_time}
        vehicles = [vehicle for vehicle in self.fleet_response()["vehicles"] if vehicle.get("runId") == self.simulation_run]
        retained = snapshot["tracks"]
        tracks = {}
        for vehicle in vehicles:
            identifier = vehicle["vehicleId"]
            tracks[identifier] = [
                public_point(row) for row in retained.get(identifier, ())
                if row.get("runId") == self.simulation_run
            ][-200:]
        return {
            "enabled": True, "canWrite": self.simulation_publish is not None and simulation_time is not None, "canControlTime": False,
            "runId": self.simulation_run, "simulationTime": simulation_time, "vehicles": vehicles,
            "orders": list(planning.get("execution", {}).values()),
            "events": planning.get("eventHistory", []), "planning": planning, "tracks": tracks,
        }

    def simulation_operation(self, payload):
        if self.simulation:
            return 200, self.simulation.command(payload)
        if self.simulation_publish is None or self.planning_auth is None:
            raise RequestError(405, "This connection has no writable simulation instance.")
        if simulation_command(payload) != "event":
            raise RequestError(405, "Hosted simulation time is controlled by the simulator service.")
        planning = self.planning.view()
        if planning.get("runId") != self.simulation_run:
            raise RequestError(409, "Wait for the first plan from this simulation run.")
        with self._telemetry_lock:
            clock = self._hosted_simulation_clock(self.source.snapshot(), planning)
        if clock is None:
            raise RequestError(409, "Wait for the first simulation timestamp.")
        return 202, self.simulation_publish.submit(payload.get("event"), iso_timestamp(clock))

    def intelligence_response(self):
        with self._telemetry_lock:
            snapshot = self.source.snapshot()
            return self.intelligence.snapshot(snapshot, self._sample_clock(snapshot))

    def add_geography(self, payload):
        with self._telemetry_lock:
            self.intelligence.snapshot(self.source.snapshot(), time.time())
            return self.intelligence.add_geography(payload)

    def track_response(self, vehicle_id, trusted):
        with self._telemetry_lock:
            snapshot = self.source.snapshot()
            points = snapshot["tracks"].get(vehicle_id)
            if points and trusted:
                return self.intelligence.track(snapshot, vehicle_id, self._sample_clock(snapshot))
            return points

    def _sync_dispatch(self):
        with self._telemetry_lock:
            now = time.time()
            geofences, vehicles, events = self.intelligence.dispatch_view(self.source.snapshot(), now, self.stale_ms)
        self.dispatch.sync(now, geofences, events)
        self.intelligence.ack_dispatch_events(events)
        zones = [{"id": zone["id"], "name": zone["name"]} for zone in geofences["zones"]]
        return now, vehicles, zones

    def dispatch_operation(self, payload=_READ_DISPATCH, *, alert_id=None):
        with self._dispatch_lock:
            now, vehicles, zones = self._sync_dispatch()
            if payload is _READ_DISPATCH:
                return {
                    **self.dispatch.snapshot(now),
                    "generatedAt": iso_timestamp(now),
                    "choices": {"vehicles": vehicles, "zones": zones},
                }
            if alert_id is not None:
                return self.dispatch.update_alert(alert_id, payload, now)
            return self.dispatch.create_task(
                payload, now, vehicle_ids={row["id"] for row in vehicles}, zone_ids={row["id"] for row in zones},
            )

    def _monitor_dispatch(self, stop):
        interval = max(0.25, self.refresh_ms / 1000)
        reporting_error = False
        while not stop.wait(interval):
            try:
                with self._dispatch_lock:
                    self._sync_dispatch()
                reporting_error = False
            except (OSError, ValueError, sqlite3.Error) as error:
                if not reporting_error:
                    print(f"FleetGuard dispatch sync failed: {type(error).__name__}", flush=True)
                    reporting_error = True

    def serve_forever(self, poll_interval=0.5):
        stop = threading.Event()
        workers = []
        if self.dispatch is not None:
            workers.append(threading.Thread(target=self._monitor_dispatch, args=(stop,), daemon=True))
        if self.simulation is not None:
            workers.append(threading.Thread(target=self._monitor_simulation, args=(stop,), daemon=True))
        for worker in workers:
            worker.start()
        try:
            super().serve_forever(poll_interval)
        finally:
            stop.set()
            for worker in workers:
                worker.join()

    def _monitor_simulation(self, stop):
        while not stop.wait(0.25):
            try:
                self.simulation.pump()
            except (ValueError, OSError) as error:
                self.simulation.command({"action": "configure", "paused": True})
                print(f"FleetGuard simulation paused after {type(error).__name__}.", flush=True)

    def server_close(self):
        super().server_close()
        if self.dispatch is not None:
            with self._dispatch_lock:
                self.dispatch.close()
                self.dispatch = None


def integer_setting(name, default, minimum, maximum):
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = minimum - 1
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer from {minimum} through {maximum}")
    return value


def main():
    log_dir = os.environ.get("FLEET_LOG_DIR")
    token = os.environ.get("FLEET_INGEST_TOKEN")
    default_mode = "live" if token else "logs" if log_dir else "demo"
    mode = os.environ.get("FLEET_MODE", default_mode)
    if mode not in {"demo", "logs", "live"}:
        raise ValueError("FLEET_MODE must be live, demo or logs")

    log_dir = log_dir or "logs"
    enabled = integer_setting("FLEET_DISPATCH_ENABLED", 1, 0, 1)
    dispatch_db = Path(log_dir) / ("dispatch-demo.sqlite3" if mode == "demo" else "dispatch.sqlite3")
    dispatch_path = os.environ.get("FLEET_DISPATCH_DB") or dispatch_db
    dispatch_token = os.environ.get("FLEET_DISPATCH_TOKEN") or None
    simulation = simulation_from_env() if mode == "demo" else None
    planning = planning_from_env(default_mode="demo" if mode == "demo" else "off") if simulation is None else None
    planning_token = os.environ.get("FLEET_OPTIMIZATION_TOKEN") or None
    simulation_run = (os.environ.get("FLEET_SIMULATION_RUN_ID", "").strip() or None) if isinstance(planning, RemotePlanning) else None
    simulation_publish = None
    if simulation_run and planning_token and os.environ.get("FLEET_SIMULATION_WRITE") == "1":
        from fleetguard.simulation_kafka import SimulationPublisher
        simulation_publish = SimulationPublisher(os.environ, simulation_run)
    with FleetServer(
        integer_setting("PORT", 3000, 0, 65535),
        mode=mode,
        log_dir=log_dir,
        refresh_ms=integer_setting("FLEET_REFRESH_MS", 3000, 200, 60000),
        stale_ms=integer_setting("FLEET_STALE_MS", 30000, 1000, 86400000),
        ingest_token=token,
        rule_config=os.environ.get("FLEET_INTELLIGENCE_CONFIG_JSON"),
        dispatch_path=dispatch_path if enabled else None,
        dispatch_token=dispatch_token if enabled else None,
        planning=planning, planning_token=planning_token,
        simulation=simulation, simulation_run=simulation_run, simulation_publish=simulation_publish,
        geography_path=os.environ.get("FLEET_GEOGRAPHY_PATH") or None,
    ) as app:
        print(f"FleetGuard ({mode}): http://127.0.0.1:{app.server_port}", flush=True)
        if mode != "demo":
            print(f"Reading telemetry logs from {app.log_dir.resolve()}", flush=True)
        if mode == "live":
            print("Accepting telemetry at POST /api/telemetry", flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error) as error:
        raise SystemExit(str(error)) from None
