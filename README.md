# FleetGuard v3.2

**English** · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md)

[Portfolio case study (Traditional Chinese)](https://tods-notes.netlify.app/projects/fleetguard/) · [Project PDF](docs/submission/project-description.pdf) · [Validation PDF](docs/submission/validation-results.pdf) · [Submission checklist](docs/submission/REVIEW-CHECKLIST.md)

## Overview

Built for the **Fleet Management and Tracking** challenge at CONFIGURE 2026, FleetGuard helps dispatchers coordinate multi-leg deliveries. A single simulated fleet connects GPS and fuel telemetry, joint routing and scheduling, and observed order execution. The v3.2 submission scenario includes **5 trucks, 8 sites, and 2 orders**. [Project brief](docs/submission/PROJECT.md)

## Problem

When a truck loses fuel, a road closes, or a dock becomes unavailable, the change can delay both legs of a delivery. Dispatchers need to know which order is affected, how much time remains, and which truck, route, and dock can still complete it.

## Solution

FleetGuard checks incoming telemetry and combines trusted fixes and fuel readings with order and resource events. The worker recomputes the remaining schedule. The simulator acknowledges an eligible plan revision and reports execution milestones. The dashboard shows planned and observed times side by side.

## Try it without Kafka

Run from the repository root with Python 3.12 or newer. The local demo runs without a Kafka broker, Docker, or external API credentials.

**Linux and macOS**

```sh
FLEET_MODE=demo FLEET_SIMULATION=1 python3 server.py
```

**Windows PowerShell**

```powershell
$env:FLEET_MODE = 'demo'
$env:FLEET_SIMULATION = '1'
python server.py
```

Open the Simulation workspace. While the run is paused, use **Scenario controls → Change vehicle fuel** to set `TRUCK_003` to **2%**. For `ORDER_001`, the outbound assignment moves to `TRUCK_004` and the plan advances from revision 1 to 2. Choose **Advance 5 min** or **Resume** to watch execution. [Open Simulation](http://127.0.0.1:3000/#simulation)

## Six workspaces

| Workspace | What to inspect |
| --- | --- |
| **Simulation** | Select an order to see observed travel, its remaining plan, candidate routes, and empty repositioning. Inspect planned and actual milestones or introduce a disruption. |
| **Optimization** | Compare strategies and revisions, inspect the vehicle and dock schedule, and see the fuel and delivery tradeoffs. |
| **Fleet overview** | Select or follow a vehicle and inspect its latest location, speed, fuel, heading, and available sensor readings. |
| **Dispatch** | Create geofence-based tasks and record how operators handle alerts. |
| **Operations** | Review GPS quality, risk factors, alerts, utilization, trips, and source-labeled telemetry trends. |
| **Replay** | Scrub a retained track and inspect synchronized speed, fuel, status, and event markers. |

## System architecture

![FleetGuard architecture showing the simulator, worker, and dashboard connected by four Kafka topics](docs/submission/architecture.png)

| Service | Role |
| --- | --- |
| **Simulator** | Executes a run-scoped plan, publishes raw telemetry, and reports acknowledgements and milestones. |
| **Worker** | Normalizes telemetry, checks data quality, and recalculates feasible plans after changes. |
| **Dashboard** | Reads normalized telemetry and plan snapshots and projects them into the six workspaces. |

## Condense integration

| Kafka topic | Runtime bindings |
| --- | --- |
| Raw telemetry | Simulator `KAFKA_SIMULATION_TELEMETRY_TOPIC` → Worker `KAFKA_INPUT_TOPIC` |
| Normalized telemetry | Worker `KAFKA_OUTPUT_TOPIC` → Dashboard `KAFKA_INPUT_TOPIC` |
| Business and execution events | `KAFKA_OPTIMIZATION_EVENT_TOPIC` carries operator events, execution milestones, and acknowledgements. |
| Planning results | Worker publishes through `KAFKA_OPTIMIZATION_RESULT_TOPIC`. Simulator and Dashboard subscribe. |

The hosted sandbox evidence covers startup of the three services and raw telemetry publication. The complete hosted feedback loop remains to be verified. The local loopback check exercised the Simulator, Worker, and Dashboard with the Kafka protocol.

## Optimization

The optimizer compares fixed-truck and dynamic-assignment strategies with joint routing and scheduling. It evaluates cargo capacity, fuel reserve, route availability, delivery windows, and dock occupancy. It preserves completed milestones and protected commitments while replanning the remaining work. A plan includes resource assignments, estimated fuel use, arrival time, and any blocking constraints.

## Deploy and configure

Build the Simulator, Worker, and Dashboard from `condense/simulator/Dockerfile`, `condense/Dockerfile`, and `cloud/Dockerfile` at the same source revision. Use one `FLEET_SIMULATION_RUN_ID`, four authorized topics, separate consumer groups, and writable state paths. Set the Worker to `FLEET_OPTIMIZATION_MODE=simulation`. The hosted Dashboard uses `FLEET_OPTIMIZATION_TOKEN` for access. Enable `FLEET_SIMULATION_WRITE=1` only where authorized operator events are needed. [Environment variables, staging, and rollback](docs/V3.2-EXECUTION.md)

## Validation and benchmark

![Local validation and benchmark results for FleetGuard v3.2](docs/submission/validation.png)

| Check | Local result |
| --- | --- |
| Regression suite | **115 tests passed**. |
| Unified scenario | Both orders were delivered. The 2% fuel event caused a truck reassignment, and closing the chosen road caused rerouting. |
| Kafka loopback | The dashboard showed all five trucks, a departure, the 2% fuel update, and acknowledgements for revisions 1 and 2. |
| Seeded benchmark | **16 of 24** trials feasible and **35 of 51** deliveries on time, unchanged from the comparison run. In one local paired run, p95 planning latency was **641 ms** for the baseline and **771 ms** for v3.2. |

```sh
python3 -m pip install -r condense/requirements.txt
python3 -m unittest discover -s tests -v
python3 -m scripts.verify_simulation_stream
python3 -m scripts.benchmark --json
```

[Five reproducible experiments and evidence scope](docs/V3.2-EXECUTION.md#verify-and-reproduce) · [48-item verification ledger](docs/V3.2-EXECUTION.zh-CN.md#48-项验收台账) · [Repository hygiene check](docs/submission/SECURITY.md)

## Known limitations

- The built-in vehicles, road geometry, and sensor readings are simulated. The map tiles provide geographic context. Live OpenRouteService HGV routing requires a configured vehicle profile and credentials and has separate verification.
- The benchmark covers 24 seeded trials. It measures this scenario set and local runtime.
- The complete hosted Condense execution loop is pending verification. Use the local demo and loopback test to reproduce the verified behavior.

## License

The project is available under the MIT License. [License](LICENSE) · [Third-party components and sources](docs/submission/THIRD-PARTY.md)
