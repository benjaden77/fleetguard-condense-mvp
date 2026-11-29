"""Cache provider routes by their full input and road-data version."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import time

from .road_cost import RouteProviderError
from .telemetry import iso_timestamp


class CachedRouteProvider:
    def __init__(self, provider, *, version, path=None, ttl=21600, fallback_age=604800, limit=256):
        self.provider = provider
        self.mode = provider.mode
        self.version = version
        self.path = Path(path) if path else None
        self.ttl = ttl
        self.fallback_age = fallback_age
        self.limit = limit
        self.lock = Lock()
        self.entries = {}
        if self.path and self.path.is_file():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                raise ValueError("The route cache is invalid.")
            self.entries = saved

    def _persist(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, mode="w", encoding="utf-8", delete=False) as file:
                temporary = Path(file.name)
                json.dump(self.entries, file, separators=(",", ":"), allow_nan=False)
            temporary.replace(self.path)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def candidates(self, origin, destination, *, vehicle=None, max_alternatives=3):
        endpoints = [{key: point[key] for key in ("id", "latitude", "longitude")} for point in (origin, destination)]
        packed = json.dumps([self.mode, self.version, endpoints, vehicle, max_alternatives],
                            sort_keys=True, separators=(",", ":"), allow_nan=False)
        key = sha256(packed.encode("utf-8")).hexdigest()
        now = time()
        with self.lock:
            entry = self.entries.get(key)
        if entry and 0 <= now - entry["at"] <= self.ttl:
            return [{**row, "routeCache": "hit"} for row in deepcopy(entry["routes"])]
        try:
            result = self.provider.candidates(origin, destination, vehicle=vehicle, max_alternatives=max_alternatives)
        except RouteProviderError:
            if entry and 0 <= now - entry["at"] <= self.fallback_age:
                return [{**row, "routeCache": "fallback"} for row in deepcopy(entry["routes"])]
            raise
        routes = [{**row, "routeFetchedAt": iso_timestamp(now), "roadDataVersion": self.version} for row in result]
        if routes and all(row.get("estimateSource") == "openrouteservice_hgv" for row in routes):
            with self.lock:
                self.entries[key] = {"at": now, "routes": deepcopy(routes)}
                if len(self.entries) > self.limit:
                    oldest = min(self.entries, key=lambda item: self.entries[item]["at"])
                    del self.entries[oldest]
                self._persist()
        return routes
