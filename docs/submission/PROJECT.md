# FleetGuard v3.2 project brief

**CONFIGURE 2026 · Fleet Management and Tracking**

FleetGuard is a dispatch workspace for multi-leg freight operations. It combines vehicle location, fuel, orders and dock availability so dispatchers can see the impact of a disruption and choose a feasible response.

## Problem and users

A late inbound truck can leave a second truck waiting, occupy a transfer dock and make delivery late. A vehicle tracker shows the delay. Dispatchers still have to check which orders are affected, which trucks have enough fuel and capacity, and whether another route or dock can keep the shipment on schedule. FleetGuard targets dispatchers and fleet operations leads coordinating warehouse, transfer and final delivery legs.

## Solution

FleetGuard validates location and fuel observations, builds a joint schedule for trucks, routes and transfer docks, and re-evaluates unfinished work when a relevant event arrives. The simulator acknowledges the selected revision, follows its routes and reports actual simulated milestones. The dashboard shows previous and current plans, vehicle trajectories and the difference between estimated and observed progress. The built-in sandbox scenario contains five trucks, eight sites and two orders.

## Role of Condense

The deployment separates the Simulator, Worker and Dashboard. Condense Kafka carries raw telemetry, normalized telemetry, business and execution events, and planning results. The Worker consumes trusted observations and produces run-scoped plan revisions. The Simulator consumes those revisions and returns acknowledgement and execution feedback on the business and execution topic. Dashboard operators can submit events when authenticated writing is enabled. The implementation uses Python 3.12, confluent-kafka, SQLite for local dispatch storage, and Leaflet with OpenStreetMap tiles. [Architecture diagram](architecture.png) · [Environment and deployment runbook](../V3.2-EXECUTION.md)

## Challenges and limits

- Trust checks and separate wall and simulation clocks keep accelerated delivery time distinct from data freshness and response time.
- Stable event IDs and revision protection handle repeated records and retain accepted work when a remaining route or resource changes.
- The optimizer applies a bounded search. It can return a feasible schedule while reporting that the full search space was not exhausted.
- The local test verified execution over the Kafka protocol. The hosted evidence covers startup and raw telemetry publishing. Hosted acknowledgement, subsequent execution milestones and the v3.2 Dashboard projection still require a matching run capture.
- Baseline road geometry and vehicle sensor readings are synthetic. Live HGV routing uses optional OpenRouteService. An offsite vehicle without a verified road connection is excluded from dispatch.

## Next verification

Check that an isolated Condense run shows the same run ID across all three services. Capture a feasible revision, the Simulator acknowledgement, moving telemetry and a milestone visible on the Dashboard. Repeat the low-fuel experiment, then restart one service at a time with its persisted state. Separately validate one live heavy-vehicle route and the road cache.

[Local validation and benchmark](VALIDATION.md) · [Third-party components and sources](THIRD-PARTY.md)
