"""Compare five planning strategies on paired, reproducible synthetic scenarios."""

import argparse
import json
from collections import defaultdict
from copy import deepcopy
from math import ceil, isfinite
from statistics import fmean
from time import perf_counter

from fleetguard.optimizer import STRATEGIES, solve
from fleetguard.planning_scenario import demo_scenario
from scripts.scenario_simulator import SCENARIO_NAMES, _seed_argument, build_fixture


DEFAULT_SEEDS = (7, 18, 29)
_METRICS = (
    "fuelLiters", "movingFuelLiters", "idleFuelLiters", "emptyDistanceKm", "distanceKm",
    "vehicleWaitMinutes", "cargoWaitMinutes", "handlingMinutes", "waitMinutes", "driveMinutes",
    "totalCost", "transfers", "planChanges", "meanOrderLeadMinutes", "plannedVehicleUtilizationPct",
)


def _run(scenario, strategy, previous=()):
    snapshot = deepcopy(scenario)
    started = perf_counter()
    result = solve(snapshot, strategy=strategy, previous=previous)
    return result, (perf_counter() - started) * 1000


def _duration_union(intervals):
    covered = 0.0
    latest = float("-inf")
    for start, end in sorted(intervals):
        covered += max(0, end - max(start, latest))
        latest = max(latest, end)
    return covered


def _utilization(scenario, plans):
    now = scenario["now"]
    horizon = max(order["deadlineAt"] for order in scenario["shipments"])
    available = {
        row["id"]: max(now, row.get("availableAt", now))
        for row in scenario["vehicles"] if row.get("available", True)
    }
    available_seconds = sum(max(0, horizon - start) for start in available.values())
    if not available_seconds or any("vehicleReservations" not in plan for plan in plans):
        return None, None, None
    occupied = defaultdict(list)
    for plan in plans:
        for item in plan.get("vehicleReservations", ()):
            vehicle = item["vehicleId"]
            if vehicle in available:
                start = max(available[vehicle], item["startAt"])
                end = min(horizon, item["endAt"])
                if end > start:
                    occupied[vehicle].append((start, end))
    booked_seconds = sum(_duration_union(intervals) for intervals in occupied.values())
    return booked_seconds / available_seconds * 100, booked_seconds / 60, available_seconds / 60


def _record(scenario, solution, elapsed_ms, previous):
    orders = {order["id"]: order for order in scenario["shipments"]}
    plans = solution["plans"] if solution["feasible"] else ()
    leads = []
    on_time = 0
    for plan in plans:
        order = orders[plan["shipmentId"]]
        leads.append((plan["arrivalAt"] - order["releaseAt"]) / 60)
        on_time += plan["arrivalAt"] <= order["deadlineAt"]
    # An infeasible plan has no executable bookings to measure.
    utilization, booked, available = _utilization(scenario, plans) if plans else (None, None, None)
    metrics = {
        **{field: solution["metrics"].get(field) for field in _METRICS},
        "meanOrderLeadMinutes": fmean(leads) if leads else None,
        "plannedVehicleUtilizationPct": utilization,
    }
    if not previous:
        metrics["planChanges"] = None
    return {
        "feasible": solution["feasible"],
        "status": solution["status"],
        "searchLimitHit": solution["searchLimitHit"],
        "orderRequests": len(orders), "scheduledOrders": len(plans), "onTimeOrders": on_time,
        "leadTimeOrders": len(leads), "bookedVehicleMinutes": booked, "availableVehicleMinutes": available,
        "diagnosticCodes": sorted({item["code"] for item in solution["diagnostics"]}),
        "consideredPlans": solution["consideredPlans"],
        "computeLatencyMs": elapsed_ms,
        "metrics": metrics,
    }


def _finite_measure(value):
    return type(value) in (int, float) and isfinite(value)


def _statistics(values):
    known = sorted(value for value in values if _finite_measure(value))
    if not known:
        return {"sampleCount": 0, "mean": None, "p50": None, "p95": None}
    return {
        "sampleCount": len(known), "mean": round(fmean(known), 4),
        "p50": round(known[ceil(len(known) * 0.5) - 1], 4),
        "p95": round(known[ceil(len(known) * 0.95) - 1], 4),
    }


def _ratio(numerator, denominator):
    return round(100 * numerator / denominator, 4) if denominator else None


def _summary(records, paired):
    all_orders = sum(record["orderRequests"] for record in records)
    scheduled = sum(record["scheduledOrders"] for record in records)
    on_time = sum(record["onTimeOrders"] for record in records)
    return {
        "trials": len(records), "feasibleTrials": sum(row["feasible"] for row in records),
        "infeasibleTrials": sum(row["status"] == "infeasible" for row in records),
        "undeterminedTrials": sum(row["status"] == "undetermined" for row in records),
        "searchLimitedTrials": sum(row["searchLimitHit"] for row in records),
        "orderRequests": all_orders, "scheduledOrders": scheduled, "onTimeOrders": on_time,
        "onTimePctOfRequested": _ratio(on_time, all_orders),
        "onTimePctOfScheduled": _ratio(on_time, scheduled),
        "computeLatencyMs": _statistics(row["computeLatencyMs"] for row in records),
        "feasibleMetrics": {
            field: _statistics(row["metrics"][field] for row in records if row["feasible"]) for field in _METRICS
        },
        "allStrategiesFeasibleMetrics": {
            field: _statistics(row["metrics"][field] for row in paired) for field in _METRICS
        },
    }


def _pair_deltas(trials, strategy):
    fields = ("fuelLiters", "vehicleWaitMinutes", "cargoWaitMinutes", "emptyDistanceKm", "totalCost")
    pairs = [
        (trial["results"][strategy]["metrics"], trial["results"]["joint"]["metrics"])
        for trial in trials if trial["results"][strategy]["feasible"] and trial["results"]["joint"]["feasible"]
    ]
    return {
        "pairedFeasibleTrials": len(pairs),
        "baselineMinusJoint": {
            field: _statistics(
                baseline[field] - joint[field] for baseline, joint in pairs
                if _finite_measure(baseline[field]) and _finite_measure(joint[field])
            ) for field in fields
        },
    }


def run_benchmark(seeds=DEFAULT_SEEDS, scenarios=SCENARIO_NAMES):
    """Run a matched simulation; each strategy compares against its own normal plan."""
    seeds = tuple(dict.fromkeys(seeds))
    scenarios = tuple(dict.fromkeys(scenarios))
    if not seeds or not scenarios:
        raise ValueError("At least one scenario and one seed are required.")
    # Normal conditions do not depend on the random seed. Reuse the executable
    # reference plans for disruptions while timing each measured trial separately.
    normal_input = demo_scenario()
    reference = {strategy: _run(normal_input, strategy)[0]["plans"] for strategy in STRATEGIES}
    trials = []
    for name in scenarios:
        for seed in seeds:
            fixture, _ = build_fixture(name, seed)
            outcomes = {}
            for strategy in STRATEGIES:
                last_plan = reference[strategy] if name != "normal" else ()
                result, elapsed_ms = _run(fixture, strategy, last_plan)
                outcomes[strategy] = _record(fixture, result, elapsed_ms, last_plan)
            trials.append({"scenario": name, "seed": seed, "results": outcomes})

    paired = [trial for trial in trials if all(row["feasible"] for row in trial["results"].values())]
    return {
        "scope": "synthetic route and business inputs; predicted schedules and local solver latency",
        "seeds": list(seeds), "scenarios": list(scenarios), "trialsPerStrategy": len(trials),
        "allStrategiesFeasibleTrials": len(paired),
        "metricDefinitions": {
            "onTimePctOfRequested": "Complete schedules delivering by deadline divided by all requested orders.",
            "onTimePctOfScheduled": "On-time orders divided by orders in complete feasible schedules.",
            "plannedVehicleUtilizationPct": "Union of planned vehicle bookings per vehicle divided by available fleet minutes from scenario start to last deadline.",
            "meanOrderLeadMinutes": "Mean planned time from shipment release to delivery within each feasible trial.",
            "planChanges": "Compared to the same strategy's feasible normal reference; otherwise unavailable.",
            "baselineMinusJoint": "Per-pair difference only where both strategies produced a complete feasible schedule. Negative values favor the named baseline for lower-is-better metrics.",
        },
        "strategies": {
            strategy: _summary(
                [trial["results"][strategy] for trial in trials], [trial["results"][strategy] for trial in paired],
            ) for strategy in STRATEGIES
        },
        "pairedWithJoint": {strategy: _pair_deltas(trials, strategy) for strategy in STRATEGIES if strategy != "joint"},
        "trials": trials,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print pretty JSON (output is always JSON)")
    parser.add_argument("--seed", type=_seed_argument, action="append", help="Seed; repeat to evaluate multiple seeds")
    parser.add_argument("--scenario", choices=SCENARIO_NAMES, action="append", help="Scenario; repeat to select more")
    options = parser.parse_args()
    results = run_benchmark(options.seed or DEFAULT_SEEDS, options.scenario or SCENARIO_NAMES)
    print(json.dumps(results, ensure_ascii=True, allow_nan=False, indent=2 if options.json else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
