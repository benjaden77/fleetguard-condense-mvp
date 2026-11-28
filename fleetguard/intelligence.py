"""Shared incremental computation for the stream worker and the dashboard."""

from collections import Counter

from .quality import QualityEngine


class FleetIntelligence:
    def __init__(self, *, quality_config=None):
        self.quality = QualityEngine(quality_config)
        self.quality_by_vehicle = {}
        self.quality_counts = Counter()
        self.quality_reasons = Counter()

    def observe(self, event):
        quality = self.quality.observe(event)
        self.quality_counts["total"] += 1
        self.quality_counts["accepted"] += int(quality["accepted"])
        self.quality_counts["trusted"] += int(quality["accepted"] and quality["trusted"])
        self.quality_reasons.update(quality["reasons"])
        if quality["accepted"]:
            self.quality_by_vehicle[event["vehicleId"]] = quality
        return quality, []

    def tick(self, now_seconds):
        return []

    def quality_snapshot(self):
        return {
            **{key: self.quality_counts[key] for key in ("total", "accepted", "trusted")},
            "rejected": self.quality_counts["total"] - self.quality_counts["trusted"],
            "duplicate": self.quality_reasons["duplicate_timestamp"],
            "outOfOrder": self.quality_reasons["out_of_order"],
            "byReason": dict(self.quality_reasons),
        }
