# FleetGuard

**English** · [简体中文](README.zh-CN.md)

FleetGuard is a fleet control center for trusted vehicle tracking, dispatch, and fuel-aware intermodal planning. Version 3.1 extends the published [v3.0](https://github.com/benjaden77/fleetguard-condense-mvp/tree/v3.0) release and uses English throughout the application.

## Try the v3.2 simulation candidate

The unified scenario connects five simulated trucks, joint planning, and execution feedback. Follow the [v3.2 execution and deployment plan](docs/V3.2-EXECUTION.md) to start it or verify an isolated Condense deployment. The [v3.1 release](https://github.com/benjaden77/fleetguard-condense-mvp/tree/v3.1) remains available.

## Run the demo

Use Python 3.12 or later.

~~~sh
python server.py
~~~

Open <http://127.0.0.1:3000/>. The demo supplies simulated telemetry and a separate planning scenario with five vehicles, two orders, and a transfer hub. The data-source labels distinguish reported samples, scenario inputs, and model estimates.

| Workspace | What to try |
| --- | --- |
| **Optimization** | Choose an order and inspect a route. Compare the current plan with a baseline or a prior revision. Change a strategy metric, read the vehicle, cargo, and dock Gantt chart, then submit an inbound delay or low-fuel event. The dashboard shows the reassignment and ETA difference. |
| **Fleet overview** | Select a truck. Inspect its last report, fuel, speed, engine, electrical, and tire readings. Follow it on the map or fit the entire fleet. Use the road-alignment switch when verified candidate geometry is available. |
| **Operations** | Check six operating KPIs, risk contributions, alerts, and trip statistics. Switch the vehicle, time window, and health metric. Hover or focus a chart point to get the actual sample and time. |
| **Dispatch** | Create a task between configured geofences, open its details, and examine the stages based on observed arrival and departure. |
| **Replay** | Select a vehicle and time range and load its track. Scrub the playback time to inspect synchronized state, speed, and fuel. Select an event to jump to its observed location on the track. |

## Configure orders and sites

In Optimization, select **New site** to add a warehouse, transfer hub, destination, or staging point. A hub has up to eight docks with load, unload, or dual roles. Submit a **Vehicle update** to stage the inbound truck at a newly configured origin. Select **New order** and enter the origin, hub, destination, inbound truck, cargo weight, release time, and delivery deadline. The solver recomputes the search over the configured network. In the demo, new route pairs use labeled straight-line estimates unless an external provider is configured.

Local and worker business events use the same planning service. Send an authenticated POST to `/api/optimization/events` for a writable local runtime, or publish to the configured Kafka business topic using an authorized producer. Each event needs an `eventId`. The new site type is `site_configured`. Shipments use `shipment_created`, and vehicle staging uses `vehicle_updated` with `siteId`. Absolute timestamps use Unix seconds or ISO 8601 with an offset. Set `FLEET_OPTIMIZATION_STATE_PATH` to a writable file path to preserve the scenario, idempotency receipts, plans, and locks across restarts.

Under Operations, **Configure a geofence or route corridor** adds rules in the local demo. Live local editing requires `FLEET_GEOGRAPHY_PATH` and the configured dispatch authorization. Circle geofences and route corridors can be added in the editor. Existing or polygon rules can be supplied via `FLEET_INTELLIGENCE_CONFIG_JSON`. Route deviation uses trusted fixes and the configured corridor half-width. The cloud gateway continues to restrict access to its allowed routes.

## Use real roads and telemetry

Set `FLEET_ROUTE_PROVIDER=ors` and provide `FLEET_ORS_API_KEY` on the planning runtime. Set `FLEET_OPTIMIZATION_MODE=live` and supply `FLEET_OPTIMIZATION_SCENARIO` or `FLEET_OPTIMIZATION_SCENARIO_JSON` for a live planning scenario. Supply a conservative `vehicleProfile` for the vehicles assigned to the scenario. For a usable provider route, include length, width, height, gross weight, axle load, the hazmat flag, and a positive modeled fuel rate in `fuelLitersPer100Km`. Site coordinates are sent to the provider. Local tests use a controlled provider response. A live request needs a HeiGIT account key. [OpenRouteService HGV routing options](https://giscience.github.io/openrouteservice/api-reference/endpoints/directions/routing-options)

The fleet map can show a separate road-aligned display point for accurate, unambiguous fixes near an OpenRouteService candidate. Reported coordinates remain available, and GPS checks, geofences, and trips still use the reported fixes. Road fuel uses recent, trusted same-direction telemetry grouped by vehicle type and UTC time bucket. The map identifies estimated L/100 km, telemetry coverage, and fallback models. The API includes sampled route sections where evidence exists.

In a live plan, trusted telemetry from configured vehicle IDs updates fuel and the ETA of an already-started inbound leg. When fuel remaining crosses the plan's reserve requirement, the solver can reassign the trip. Resource availability and explicit site assignments come from business events. The default demo keeps telemetry and its fixed planning clock separate.

## Deploy with Condense

~~~sh
docker build -f condense/Dockerfile -t fleetguard-transform:v3.1 .
docker build -f cloud/Dockerfile -t fleetguard-dashboard:v3.1 .
~~~

Use four distinct, authorized Kafka topics and separate worker and dashboard consumer groups.

| Component | Settings |
| --- | --- |
| Worker | `KAFKA_INPUT_TOPIC` for raw telemetry, `KAFKA_OUTPUT_TOPIC` for normalized telemetry, `KAFKA_OPTIMIZATION_EVENT_TOPIC` for business events, and `KAFKA_OPTIMIZATION_RESULT_TOPIC` for plan snapshots. |
| Dashboard | `KAFKA_INPUT_TOPIC` for normalized telemetry, `KAFKA_OPTIMIZATION_RESULT_TOPIC` for plan snapshots, and `FLEET_OPTIMIZATION_TOKEN` or `FLEET_DISPATCH_TOKEN` for protected workspaces. The hosted plan snapshot is read-only in this dashboard. |
| Both | `KAFKA_BROKERS`, `KAFKA_GROUP_ID`, `KAFKA_USERNAME`, `KAFKA_PASSWORD`, `KAFKA_SASL_MECHANISM`, and optional `KAFKA_CA_BASE64`. `SASL_SSL` is the default security protocol. Set `KAFKA_SECURITY_PROTOCOL=SASL_PLAINTEXT` only if your broker requires SCRAM on an approved private network. |
| Subpath ingress | Set `FLEET_PUBLIC_BASE_PATH=/condense/fleet` on the serving gateway and open that URL with a trailing slash. Assets and API calls work with the configured prefix. |
| Local front end for an existing deployment | Set `FLEET_CLOUD_URL` to its HTTPS base URL and run `python cloud_view.py`. Available data and writes follow the upstream service's capabilities and permissions. |

Tokens remain in the active page session. Use **Lock workspace** to clear one. Kafka outputs must be acknowledged before the worker commits its input offsets. Transport settings and asset paths are exercised locally in the release tests. [Condense baseline configuration](docs/CONDENSE-P0.md)

## Verify and reproduce

~~~sh
python -m pip install -r condense/requirements.txt
python -m unittest discover -s tests -v
python -m scripts.validate_p0 --vehicles 1000 --samples 20
python -m scripts.benchmark --json
python -m scripts.verify_optimization_stream
~~~

The benchmark scores five strategies on the same 24 seeded trials. The streaming check uses the actual Kafka client, worker, dashboard consumer, and HTTP server with a loopback broker. It verifies the low-fuel plan change and both groups' committed offsets. The v3.1 release includes the shared Kafka transport settings available in this repository. Reproducing the exact separately hosted Worker 3.0.3 build and verifying broker-specific behavior require that deployment's versioned source or image and sandbox access.

The [57-item validation checklist](docs/V3.1-CHECKLIST.md) records the evidence and external verification limits. Code is available under the [MIT License](LICENSE).
