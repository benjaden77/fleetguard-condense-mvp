"""Rank vehicles using explicit, time-bounded evidence from quality and alerts."""

from collections import defaultdict
from math import isfinite

from .telemetry import iso_timestamp, parse_timestamp

_ALERT_WEIGHTS = {
    "info": 0,
    "notice": 0,
    "warning": 12,
    "high": 20,
    "critical": 30,
}
_ALERT_SUBJECT_FIELDS = ("routeId", "zoneId", "metric")
_HEALTH_FIELDS = ("engineTempC", "coolantTempC", "batteryVoltage", "tyrePressureFrontPsi", "tyrePressureRearPsi")


def _alert_key(alert):
    details = alert.get("details", {})
    return (alert["type"], *(str(details.get(field, "")) for field in _ALERT_SUBJECT_FIELDS))


def _alert_weight(alert):
    return _ALERT_WEIGHTS.get(alert["severity"], 0)


def _level(score):
    if score >= 75:
        return "critical"
    if score >= 50:
        return "high"
    if score >= 25:
        return "medium"
    if score:
        return "low"
    return "normal"


class RiskEngine:
    def __init__(self, *, window_seconds=1800):
        if type(window_seconds) not in (int, float) or not isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError("Risk evidence window must be positive.")
        self.window_seconds = window_seconds
        self._quality = {}
        self._active = defaultdict(dict)
        self._recent = defaultdict(dict)
        self._latest_transition = defaultdict(dict)

    def observe(self, event, quality, alerts=()):
        if quality["accepted"]:
            instant = parse_timestamp(event["timestamp"])
            vehicle_id = event["vehicleId"]
            previous = self._quality.get(vehicle_id)
            if previous is None or instant > previous[0]:
                self._quality[vehicle_id] = (
                    instant, min(max(quality["score"], 0), 100), tuple(quality["reasons"]),
                    {key: event.get(key) for key in _HEALTH_FIELDS},
                )
        self.record_alerts(alerts)

    def record_alerts(self, alerts):
        for alert in alerts:
            if not _alert_weight(alert):
                continue
            instant = parse_timestamp(alert["timestamp"])
            vehicle_id = alert["vehicleId"]
            key = _alert_key(alert)
            active = self._active[vehicle_id]
            recent = self._recent[vehicle_id]
            phase = alert["phase"]
            if phase == "occurred":
                self._remember(recent, instant, alert, 0.7)
                continue

            latest = self._latest_transition[vehicle_id]
            if instant <= latest.get(key, float("-inf")):
                continue
            if phase == "started":
                active[key] = (instant, alert)
            elif phase == "resolved":
                previous = active.pop(key, None)
                if previous is not None:
                    self._remember(recent, instant, previous[1], 0.4)
            latest[key] = instant

    @staticmethod
    def _remember(recent, instant, alert, scale):
        key = (alert["type"], _alert_weight(alert), scale)
        previous = recent.get(key)
        if previous is None or instant > previous[0]:
            recent[key] = (instant, alert, scale)

    def _alert_contributions(self, vehicle_id, now_seconds):
        contributions = []
        for started_at, alert in self._active[vehicle_id].values():
            if started_at <= now_seconds:
                contributions.append({
                    "code": alert["type"], "points": _alert_weight(alert),
                    "alertId": alert["id"], "active": True,
                })

        # Combine repeated transient evidence by type so one noisy sensor
        # cannot dominate the fleet ranking with a rapid succession of events.
        by_type = {}
        cutoff = now_seconds - self.window_seconds
        recent = self._recent[vehicle_id]
        for identity, (instant, alert, scale) in list(recent.items()):
            if instant <= cutoff:
                del recent[identity]
                continue
            if instant > now_seconds:
                continue
            code = alert["type"]
            points = _alert_weight(alert) * scale * (instant - cutoff) / self.window_seconds
            previous = by_type.get(code)
            if previous is None or points > previous["points"]:
                by_type[code] = {"code": code, "points": points, "alertId": alert["id"], "active": False}
        contributions.extend(by_type.values())
        return contributions

    def snapshot(self, now_seconds):
        rows = []
        for vehicle_id in self._quality.keys() | self._active.keys() | self._recent.keys():
            contributions = self._alert_contributions(vehicle_id, now_seconds)
            quality = self._quality.get(vehicle_id)
            if quality is not None and quality[0] > now_seconds:
                quality = None

            for reason in contributions:
                reason["points"] = round(reason["points"], 1)
            contributions = [reason for reason in contributions if reason["points"]]
            contributions.sort(key=lambda item: (-item["points"], item["code"], item.get("alertId", "")))
            score = min(100, round(sum(reason["points"] for reason in contributions), 1))
            rows.append({
                "vehicleId": vehicle_id,
                "score": score,
                "level": _level(score),
                "contributions": contributions,
                "qualityScore": quality[1] if quality else None,
                "qualityReasons": list(quality[2]) if quality else [],
                "qualityObservedAt": iso_timestamp(quality[0]) if quality else None,
                "healthEvidence": quality[3].copy() if quality else dict.fromkeys(_HEALTH_FIELDS),
            })
        return sorted(rows, key=lambda row: (-row["score"], row["vehicleId"]))
