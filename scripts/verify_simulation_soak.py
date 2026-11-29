"""Check the 1x simulation clock against five minutes of elapsed time."""

import json
import time

from fleetguard.simulation_runtime import SimulationLoop, simulation_scenario


def main():
    loop = SimulationLoop(simulation_scenario({}), "verification-soak")
    start_clock = loop.clock
    loop.command({"action": "configure", "speed": 1, "paused": False})
    started = time.monotonic()
    polls = 0
    while time.monotonic() - started < 302:
        loop.pump()
        if polls % 20 == 0:
            view = loop.view()
            if len(view["vehicles"]) != 5 or not view["planning"]["plan"]["feasible"]:
                raise RuntimeError("The simulation lost a vehicle or a feasible plan")
        polls += 1
        time.sleep(0.25)
    elapsed = time.monotonic() - started
    advanced = loop.clock - start_clock
    if advanced < 300 or abs(advanced - elapsed) > 3:
        raise RuntimeError(f"The 1x simulation advanced {advanced}s in {elapsed:.2f}s")
    print(json.dumps({
        "elapsedWallSeconds": round(elapsed, 2),
        "simulationSeconds": advanced,
        "polls": polls,
        "vehicles": len(loop.view()["vehicles"]),
        "revision": loop.view()["planning"]["revision"],
    }))


if __name__ == "__main__":
    main()
