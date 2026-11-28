import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from fleetguard.dashboard import DashboardIntelligence, public_point
from fleetguard.demo import DemoSource
from fleetguard.live_ingest import MAX_REQUEST_BYTES, LiveIngest, timestamp_now
from fleetguard.log_source import LogSource
from fleetguard.settings import intelligence_options
from fleetguard.telemetry import parse_timestamp


PUBLIC = Path(__file__).resolve().parent / "public"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),

    "/index.html": ("index.html", "text/html; charset=utf-8"),

    "/styles.css": ("styles.css", "text/css; charset=utf-8"),

    "/app.js": ("app.js", "text/javascript; charset=utf-8"),

    "/intelligence.js": ("intelligence.js", "text/javascript; charset=utf-8"),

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
        except RequestError as error:
            self.close_connection = True
            self.send_json(error.status, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (OSError, ValueError) as error:
            print(f"FleetGuard request failed: {type(error).__name__}", flush=True)
            self.close_connection = True
            self.send_json(503, {"error": "车队数据暂时不可用，请检查日志目录和服务状态"})

    def do_GET(self):
        self.safe_request(self.get_route)

    def do_POST(self):
        self.safe_request(self.post_route)

    def get_route(self, url):
        if url.path == "/api/fleet":
            snapshot = self.server.source.snapshot()
            now = time.time()
            quality = {key: value for key, value in snapshot.items() if key not in {"tracks", "orderedEvents"}}
            metadata = self.server.ingest.metadata() if self.server.ingest else {}
            return self.send_json(200, {
                "mode": self.server.mode,
                "serverTime": timestamp_now(),
                "refreshMs": self.server.refresh_ms,
                "staleMs": self.server.stale_ms,
                **quality,
                **metadata,
                "vehicles": self.server.intelligence.fleet(snapshot, now, self.server.stale_ms),
            })

        if url.path == "/api/intelligence":
            return self.send_json(200, self.server.intelligence.snapshot(self.server.source.snapshot(), time.time()))

        if track_route := TRACK_ROUTE.fullmatch(url.path):
            return self.send_track(track_route.group(1), url.query)

        if url.path == "/api/telemetry" and self.server.ingest:
            return self.send_json(405, {"error": "仅支持 POST 请求"}, Allow="POST")

        if asset := ASSETS.get(url.path):
            filename, content_type = asset
            return self.send_data(200, (PUBLIC / filename).read_bytes(), content_type, "no-cache", {})

        return self.send_json(404, {"error": "找不到页面"})

    def send_track(self, encoded_id, query):
        if re.search(r"%(?![a-f0-9]{2})", encoded_id, re.IGNORECASE):
            raise RequestError(400, "车辆编号格式无效")
        try:
            vehicle_id = unquote(encoded_id, errors="strict")
        except UnicodeDecodeError:
            raise RequestError(400, "车辆编号格式无效") from None

        params = parse_qs(query, keep_blank_values=True)
        try:
            start = parse_timestamp(params["start"][0]) if "start" in params else -float("inf")
            end = parse_timestamp(params["end"][0]) if "end" in params else float("inf")
        except ValueError:
            raise RequestError(400, "请提供有效且依序排列的 ISO 8601 起止时间") from None
        if start > end:
            raise RequestError(400, "请提供有效且依序排列的 ISO 8601 起止时间")

        snapshot = self.server.source.snapshot()
        points = snapshot["tracks"].get(vehicle_id)
        if not points:
            return self.send_json(404, {"error": "未找到车辆"})
        if params.get("trusted") == ["1"]:
            points = self.server.intelligence.track(snapshot, vehicle_id, time.time())
        in_range = [public_point(point) for point in points if start <= parse_timestamp(point["timestamp"]) <= end]
        return self.send_json(200, {"vehicleId": vehicle_id, "points": in_range})

    def post_route(self, url):
        if url.path != "/api/telemetry":
            self.close_connection = True
            return self.send_json(405, {"error": "仅支持 GET 请求"}, Allow="GET")
        ingest = self.server.ingest
        if not ingest:
            raise RequestError(404, "实时接入未开启")
        if not ingest.authorized(self.headers.get("Authorization", "")):
            raise RequestError(401, "实时接入凭据无效")
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "请使用 application/json")

        raw = self.read_body()
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            raise RequestError(400, "请求内容须为有效 UTF-8 JSON") from None
        status, result = ingest.receive(payload)
        return self.send_json(status, result)

    def read_body(self):
        transfer_encoding = self.headers.get("Transfer-Encoding", "").lower().strip()
        content_length = self.headers.get("Content-Length")
        if transfer_encoding:
            if transfer_encoding != "chunked" or content_length is not None:
                raise RequestError(400, "不支持此请求编码")
            return self.read_chunked_body()

        try:
            length = int(content_length or "")
        except ValueError:
            raise RequestError(411, "请提供有效的 Content-Length") from None
        if length < 0:
            raise RequestError(411, "请提供有效的 Content-Length")
        if length > MAX_REQUEST_BYTES:
            raise RequestError(413, "请求体不能超过 256 KiB")
        data = self.rfile.read(length)
        if len(data) != length:
            raise RequestError(400, "请求体不完整")
        return data

    def read_chunked_body(self):
        body = bytearray()
        while True:
            size_line = self.rfile.readline(1025)
            size_text = size_line.split(b";", 1)[0].strip()
            if not size_line.endswith(b"\r\n") or not re.fullmatch(rb"[0-9a-fA-F]{1,8}", size_text):
                raise RequestError(400, "无效的分块请求体")
            size = int(size_text, 16)
            if size == 0:
                for _ in range(32):
                    trailer = self.rfile.readline(1025)
                    if trailer == b"\r\n":
                        return body
                    if not trailer.endswith(b"\r\n"):
                        break
                raise RequestError(400, "无效的分块请求尾部")
            if len(body) + size > MAX_REQUEST_BYTES:
                raise RequestError(413, "请求体不能超过 256 KiB")
            chunk = self.rfile.read(size + 2)
            if len(chunk) != size + 2 or not chunk.endswith(b"\r\n"):
                raise RequestError(400, "请求体不完整")
            body.extend(chunk[:-2])


class FleetServer(ThreadingHTTPServer):
    def __init__(self, port=0, *, mode="demo", log_dir="logs", refresh_ms=3000, stale_ms=30000,
                 ingest_token=None, rule_config=None):
        self.mode = mode
        self.refresh_ms = refresh_ms
        self.stale_ms = stale_ms
        self.intelligence = DashboardIntelligence(intelligence_options(rule_config, offline_seconds=stale_ms / 1000))
        self.ingest = LiveIngest(log_dir, ingest_token) if mode == "live" else None
        self.source = DemoSource(stale_ms=stale_ms) if mode == "demo" else LogSource(log_dir, refresh_ms)
        super().__init__(("127.0.0.1", port), FleetHandler)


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
    with FleetServer(
        integer_setting("PORT", 3000, 0, 65535),
        mode=mode,
        log_dir=log_dir,
        refresh_ms=integer_setting("FLEET_REFRESH_MS", 3000, 200, 60000),
        stale_ms=integer_setting("FLEET_STALE_MS", 30000, 1000, 86400000),
        ingest_token=token,
        rule_config=os.environ.get("FLEET_INTELLIGENCE_CONFIG_JSON"),
    ) as app:
        print(f"FleetGuard ({mode}): http://127.0.0.1:{app.server_port}", flush=True)
        if mode != "demo":
            print(f"Reading telemetry logs from {Path(log_dir).resolve()}", flush=True)
        if mode == "live":
            print("Accepting telemetry at POST /api/telemetry", flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
