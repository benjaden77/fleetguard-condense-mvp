"""Translate the original built-in planning labels for stored and hosted views."""

_LEGACY_REASONS = {
    "\u65b0\u589e\u8ba2\u5355\uff0c\u91cd\u65b0\u5206\u914d\u8f66\u8f86\u548c\u6708\u53f0": "Shipment added. Replanning vehicle and dock assignments.",
    "\u4e0a\u6e38\u8f66\u8f86 ETA \u53d8\u5316\uff0c\u91cd\u65b0\u8ba1\u7b97\u63a5\u9a73": "Inbound ETA changed. Replanning the transfer.",
    "\u4e0a\u6e38\u8f66\u8f86\u5df2\u7ecf\u51fa\u53d1\uff0c\u56fa\u5b9a\u5df2\u6267\u884c\u7684\u8def\u7ebf": "The inbound truck departed. Its route is fixed.",
    "\u8f66\u8f86\u53ef\u7528\u72b6\u6001\u6216\u5269\u4f59\u71c3\u6cb9\u53d8\u5316": "Vehicle availability or fuel level changed.",
    "\u6708\u53f0\u91ca\u653e\u65f6\u95f4\u53d8\u5316\uff0c\u91cd\u65b0\u5b89\u6392\u88c5\u5378": "Dock availability changed. Rescheduling loading and unloading.",
    "\u88c5\u5378\u5b9e\u51b5\u66f4\u65b0\uff0c\u6309\u5b9e\u9645\u8d27\u7269\u5c31\u7eea\u65f6\u95f4\u89c4\u5212": "Cargo readiness reported. Planning from the observed ready time.",
    "\u8c03\u5ea6\u5458\u9501\u5b9a\u8ba1\u5212\u53ca\u5176\u8f66\u8f86\u548c\u6708\u53f0\u5360\u7528": "The dispatcher locked the plan and its vehicle and dock reservations.",
    "\u6f14\u793a\u65f6\u949f\u63a8\u8fdb\uff0c\u91cd\u65b0\u8bc4\u4f30\u5269\u4f59\u65f6\u95f4": "The demo clock advanced. Rechecking the remaining time.",
    "\u71c3\u6cb9\u66f4\u65b0": "Fuel level updated",
    "\u4e0a\u6e38 ETA \u66f4\u65b0": "Inbound ETA updated",
    "\u9053\u8def\u6210\u672c\u66f4\u65b0": "Road costs updated",
}

_LEGACY_DEMO_SITES = {
    "A": ("\u51fa\u53d1\u4ed3 A", 11.8643, 75.3553, "Origin Depot A"),
    "D": ("\u51fa\u53d1\u4ed3 D", 11.9769, 75.3844, "Origin Depot D"),
    "B": ("\u4e2d\u8f6c\u7ad9 B", 11.9439, 75.5529, "Transfer Hub B"),
    "C": ("\u4ea4\u4ed8\u7ad9 C", 11.7908, 75.7418, "Delivery Site C"),
    "F": ("\u4ea4\u4ed8\u7ad9 F", 12.0718, 75.6976, "Delivery Site F"),
    "E": ("\u5f85\u547d\u70b9 E", 11.9028, 75.4694, "Staging Site E"),
    "G": ("\u5f85\u547d\u70b9 G", 12.0031, 75.5224, "Staging Site G"),
    "H": ("\u5f85\u547d\u70b9 H", 11.995, 75.6651, "Staging Site H"),
}


def _reason(value):
    if not isinstance(value, str):
        return value
    pieces = value.split("\u3001")
    if all(piece in _LEGACY_REASONS for piece in pieces):
        return ", ".join(_LEGACY_REASONS[piece] for piece in pieces)
    return value


def localize_legacy_planning_view(snapshot):
    """Update a fresh response in place while preserving operator-entered text."""
    if "recommendationReason" in snapshot:
        snapshot["recommendationReason"] = _reason(snapshot["recommendationReason"])
    history = snapshot.get("eventHistory")
    if isinstance(history, list):
        for event in history:
            if isinstance(event, dict) and "reason" in event:
                event["reason"] = _reason(event["reason"])

    scenario = snapshot.get("scenario")
    sites = scenario.get("sites") if isinstance(scenario, dict) else None
    if snapshot.get("mode") in ("demo", "remote") and isinstance(sites, list):
        for site in sites:
            if not isinstance(site, dict) or not isinstance(site.get("id"), str):
                continue
            known = _LEGACY_DEMO_SITES.get(site["id"])
            if known is not None and (site.get("name"), site.get("latitude"), site.get("longitude")) == known[:3]:
                site["name"] = known[3]
    return snapshot
