# FleetGuard v3.2 validation results

The results below were measured with the built-in scenario and pinned source. The Condense hosted environment has a separate acceptance gate.

![Regression, scenario, Kafka loopback and paired optimization results](validation.png)

| Check | Result and measurement scope |
| --- | --- |
| Regression | 115 automated tests passed, including the 85 tests carried forward from v3.1. GitHub Actions validated the application, two Kafka verifiers and all three container builds. |
| Normal execution | Five simulated trucks and eight sites. Both orders delivered on time. ORDER_002 delivered at minute 154, ten minutes early. ORDER_001 delivered at its deadline at minute 161. |
| Dynamic events | At 2% fuel, the outbound assignment moved from TRUCK_003 to TRUCK_004. Closing A-B-ECO before departure selected A-B-FAST. The 4,500 kg order received a feasible plan within the search budget. The 25,000 kg order returned a payload diagnostic. |
| Kafka round trip | Actual application clients used the Kafka wire protocol against a local embedded broker. Five trucks, a departure, a 2% fuel observation and acknowledgements for revisions 1 and 2 reached the local Dashboard. A recorded loopback took about seven seconds. |
| Stability | At 1×, the simulation advanced 300 seconds during 302.16 seconds of wall time. Five vehicles and a feasible plan remained available. |
| Paired benchmark | In 24 fixed synthetic solver trials, both versions found 16 complete feasible schedules and delivered 35 of 51 requested orders on time. In the paired local run, p95 solve time was about 641 ms for v3.1 and 771 ms for v3.2. |
| Hosted acceptance | Startup and raw telemetry were observed in the sandbox. A complete current-run plan, acknowledgement and moving telemetry displayed by the hosted v3.2 Dashboard are pending verification. The timing results above are local. |

Run `python -m unittest discover -s tests -v`, `python -m scripts.verify_simulation_stream` and `python -m scripts.benchmark --json` after installing `condense/requirements.txt`. [Reproduction details](../V3.2-EXECUTION.md#verify-and-reproduce) · [Application baseline CI](https://github.com/benjaden77/fleetguard-condense-mvp/actions/runs/46254072891)
