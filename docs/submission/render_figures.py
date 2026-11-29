"""Render the two FleetGuard v3.2 submission figures with Matplotlib."""

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Rectangle


OUT = Path(__file__).resolve().parent
W, H, DPI = 1800, 1080, 100
PAPER = "#F5F8F5"
WHITE = "#FFFFFF"
INK = "#17352C"
SECONDARY = "#4B665E"
GREEN = "#195C46"
GREEN_LIGHT = "#E6F0E9"
LINE = "#D6E2D9"
ORANGE = "#8D5A31"
ORANGE_LIGHT = "#F7EEE5"
BLUE = "#315C79"
BLUE_LIGHT = "#E8F0F5"
GRID = "#DCE6E0"
BASELINE = "#8BA89B"
CANDIDATE = "#287B5B"

plt.rcParams.update({"font.family": "DejaVu Sans", "axes.unicode_minus": True})


def sheet():
    fig = plt.figure(figsize=(W / DPI, H / DPI), dpi=DPI, facecolor=PAPER)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set(xlim=(0, W), ylim=(H, 0))
    ax.axis("off")
    return fig, ax


def label(ax, x, y, value, *, size=14, color=INK, weight="normal", align="left", mono=False):
    return ax.text(
        x, y, value, fontsize=size, color=color, weight=weight,
        ha=align, va="top", family="DejaVu Sans Mono" if mono else "DejaVu Sans",
        linespacing=1.35,
    )


def box(ax, x, y, w, h, fill=WHITE, edge=None, radius=15):
    ax.add_patch(FancyBboxPatch(
        (x, y), w, h, boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor=fill, edgecolor=edge or fill, linewidth=1.1 if edge else 0,
    ))


def rule(ax, x1, y1, x2, y2, color=LINE, width=1):
    ax.plot((x1, x2), (y1, y2), color=color, linewidth=width, solid_capstyle="round")


def header(ax, title, subtitle):
    ax.add_patch(Rectangle((0, 0), W, 10, facecolor=GREEN, edgecolor="none"))
    label(ax, 86, 54, "FLEETGUARD  v3.2", size=13, color=GREEN, weight="bold")
    label(ax, 84, 94, title, size=37, weight="bold")
    label(ax, 88, 171, subtitle, size=16, color=SECONDARY)


def save(fig, filename):
    fig.savefig(OUT / filename, dpi=DPI, facecolor=PAPER, metadata={"Title": filename.removesuffix(".png")})
    plt.close(fig)


def service(ax, x, name, lines, accent, surface):
    box(ax, x, 283, 361, 211, surface, radius=13)
    ax.add_patch(Rectangle((x + 22, 307), 26, 5, facecolor=accent, edgecolor="none"))
    label(ax, x + 22, 329, name, size=21, color=accent, weight="bold")
    for i, line in enumerate(lines):
        label(ax, x + 22, 374 + 28 * i, line, size=13, color=INK)


def role(ax, x, y, action, detail):
    colors = {
        "PUBLISH": (GREEN, GREEN_LIGHT),
        "SUBSCRIBE": (BLUE, BLUE_LIGHT),
        "PUBLISH + SUBSCRIBE": (GREEN, GREEN_LIGHT),
        "PUBLISH · OPTIONAL": (ORANGE, ORANGE_LIGHT),
    }
    color, fill = colors[action]
    widths = {"PUBLISH": 98, "SUBSCRIBE": 122, "PUBLISH + SUBSCRIBE": 212, "PUBLISH · OPTIONAL": 181}
    box(ax, x, y + 12, widths[action], 25, fill, radius=6)
    label(ax, x + 8, y + 16, action, size=10.1, color=color, weight="bold")
    label(ax, x, y + 44, detail, size=12.4, color=SECONDARY)



def flow_arrow(ax, x1, y1, x2, y2, color):
    ax.add_patch(FancyArrowPatch(
        (x1, y1), (x2, y2), arrowstyle="-|>", mutation_scale=12,
        linewidth=1.25, color=color, shrinkA=0, shrinkB=0,
    ))


def message_flow(ax):
    nodes = (
        (105, 160, "Simulator", GREEN, GREEN_LIGHT),
        (406, 123, "Raw", SECONDARY, WHITE),
        (725, 142, "Worker", BLUE, BLUE_LIGHT),
        (1087, 238, "Normalized / plans", SECONDARY, WHITE),
        (1527, 168, "Dashboard", ORANGE, ORANGE_LIGHT),
    )
    for x, width, name, color, fill in nodes:
        box(ax, x, 207, width, 34, fill, LINE, 6)
        label(ax, x + width / 2, 215, name, size=11, color=color, weight="bold", align="center")
    for previous, following in zip(nodes, nodes[1:]):
        flow_arrow(ax, previous[0] + previous[1] + 8, 224, following[0] - 8, 224, SECONDARY)
    simulator, _, worker, _, _ = nodes
    simulator_center = simulator[0] + simulator[1] / 2
    worker_center = worker[0] + worker[1] / 2
    rule(ax, worker_center, 242, worker_center, 256, BLUE, 1.25)
    rule(ax, worker_center, 256, simulator_center, 256, BLUE, 1.25)
    flow_arrow(ax, simulator_center, 256, simulator_center, 242, BLUE)
    label(ax, worker_center + 14, 247, "Plan revisions return to Simulator", size=11, color=BLUE)


def architecture():
    fig, ax = sheet()
    header(ax, "Closed-loop fleet architecture",
           "Trusted observations inform the plan. Accepted revisions drive execution.")
    message_flow(ax)
    box(ax, 80, 270, 1640, 695, WHITE, LINE, 21)

    box(ax, 105, 283, 393, 211, GREEN, radius=13)
    label(ax, 127, 305, "Shared scenario", size=23, color=WHITE, weight="bold")
    for i, value in enumerate((
        "Vehicles, shipments, sites and docks", "Same run ID on all three services",
        "Same scenario and clock on Simulator",
        "and Worker",
    )):
        label(ax, 128, 358 + 28 * i, value, size=13, color="#E1F1E8")

    x = (519, 908, 1297)
    service(ax, x[0], "Simulator",
            ("Follows scheduled legs", "Emits GPS, fuel and milestones", "Persists execution and outbox"),
            GREEN, GREEN_LIGHT)
    service(ax, x[1], "Worker",
            ("Validates telemetry and events", "Plans trucks, routes and docks", "Optional ORS HGV and route cache"),
            BLUE, BLUE_LIGHT)
    service(ax, x[2], "Dashboard",
            ("Shows plans and actual progress", "Retains telemetry and latest plan", "Optional token-authorized orders"),
            ORANGE, ORANGE_LIGHT)

    label(ax, 107, 522, "Four Kafka topics", size=20, weight="bold")
    label(ax, 1700, 527, "Example sandbox names", size=12, color=SECONDARY, align="right")
    topics = [
        ("Raw telemetry", "raw",
         [("PUBLISH", "GPS, fuel and execution time"), ("SUBSCRIBE", "Normalize and validate"), None]),
        ("Normalized telemetry", "normalized",
         [None, ("PUBLISH", "Accepted telemetry and quality"), ("SUBSCRIBE", "Fuel, status and tracks")]),
        ("Business and execution", "events",
         [("PUBLISH + SUBSCRIBE", "Send milestones and acks · read changes"),
          ("SUBSCRIBE", "Orders, disruptions and feedback"),
          ("PUBLISH · OPTIONAL", "Authenticated operator events")]),
        ("Planning results", "plans",
         [("SUBSCRIBE", "Apply eligible plan revisions"), ("PUBLISH", "Run ID, revision and plan snapshot"),
          ("SUBSCRIBE", "Compare and inspect decisions")]),
    ]
    for i, (name, topic, entries) in enumerate(topics):
        y = 565 + 92 * i
        box(ax, 105, y, 1590, 83, "#F4F8F5" if i % 2 == 0 else "#F8FAF9", radius=9)
        label(ax, 123, y + 13, name, size=15, weight="bold")
        label(ax, 123, y + 45, f"fleetguard.v32.sandbox.{topic}", size=11.1, mono=True, color=SECONDARY)
        for left, entry in zip(x, entries):
            if entry:
                role(ax, left + 13, y, *entry)

    label(ax, 88, 994, "Local Kafka wire behavior verified", size=14, color=GREEN, weight="bold")
    label(ax, 88, 1022, "Hosted Condense end-to-end and live ORS tests await verification.", size=12, color=SECONDARY)
    label(ax, 1710, 1022, "FleetGuard · v3.2", size=12, color=SECONDARY, align="right")
    save(fig, "architecture.png")


def metric(ax, x, value, caption, detail):
    box(ax, x, 229, 392, 148, WHITE, LINE, 13)
    label(ax, x + 23, 247, value, size=32, color=GREEN, weight="bold")
    label(ax, x + 25, 306, caption, size=16, weight="bold")
    label(ax, x + 25, 342, detail, size=12.4, color=SECONDARY)


def comparison(ax, x, title, rows, axis_max, ticks, unit):
    y = 497
    width = 528
    box(ax, x, y, width, 306, WHITE, LINE, 13)
    label(ax, x + 23, y + 23, title, size=19, weight="bold")
    left, right = x + 25, x + width - 29
    span = right - left
    for tick in ticks:
        position = left + span * tick / axis_max
        rule(ax, position, y + 104, position, y + 246, GRID, .8)
        alignment = "left" if tick == 0 else "right" if tick == axis_max else "center"
        label(ax, position, y + 260, f"{tick}{unit}", size=10.7, color=SECONDARY, align=alignment)
    for i, (value, display) in enumerate(rows):
        top = y + 75 + 83 * i
        label(ax, left, top, ("v3.1", "v3.2")[i], size=13, color=SECONDARY, weight="bold")
        label(ax, right, top, display, size=13, weight="bold", align="right")
        bar = span * value / axis_max
        box(ax, left, top + 29, bar, 25, (BASELINE, CANDIDATE)[i], radius=4)


def validation():
    fig, ax = sheet()
    header(ax, "Local validation evidence",
           "Regression coverage, simulated delivery and a paired benchmark")
    metric(ax, 88, "115", "Regression tests passed", "85 v3.1 tests preserved")
    metric(ax, 498, "5", "Simulated trucks", "Shared fleet state")
    metric(ax, 908, "8", "Configured sites", "One hub in the normal fixture")
    metric(ax, 1318, "2/2", "Deliveries on time", "Normal two-order scenario")

    label(ax, 87, 416, "Paired benchmark", size=23, weight="bold")
    label(ax, 88, 456, "Joint planner · same 24 seeded, synthetic local trials for both versions",
          size=13, color=SECONDARY)

    feasible = 16 / 24 * 100
    coverage = 35 / 51 * 100
    comparison(ax, 88, "Complete feasible schedules", [(feasible, f"16/24 · {feasible:.1f}%")] * 2,
               100, (0, 25, 50, 75, 100), "%")
    comparison(ax, 635, "On-time order coverage", [(coverage, f"35/51 · {coverage:.1f}%")] * 2,
               100, (0, 25, 50, 75, 100), "%")
    comparison(ax, 1182, "Planning latency (p95)", [(641, "641 ms"), (771, "771 ms")],
               800, (0, 200, 400, 600, 800), " ms")

    box(ax, 88, 834, 1622, 117, GREEN_LIGHT, radius=13)
    label(ax, 111, 850, "Kafka execution loop", size=17, color=GREEN, weight="bold")
    label(ax, 111, 884, "Actual clients with an embedded local broker", size=12.5, color=SECONDARY)
    rule(ax, 624, 850, 624, 930, "#BED3C5")
    label(ax, 650, 860, "First departure", size=15, weight="bold")
    label(ax, 650, 895, "Observed in telemetry", size=12, color=SECONDARY)
    label(ax, 957, 860, "2% fuel reading", size=15, weight="bold")
    label(ax, 957, 895, "Triggered a revised plan", size=12, color=SECONDARY)
    label(ax, 1280, 860, "Revisions 1 and 2", size=15, weight="bold")
    label(ax, 1280, 895, "Acknowledged by the Simulator", size=12, color=SECONDARY)

    label(ax, 88, 990, "Hosted verification pending", size=14, color=ORANGE, weight="bold")
    label(ax, 88, 1020, "Live Condense end-to-end, workspace permissions and live ORS", size=12, color=SECONDARY)
    label(ax, 1710, 1020, "FleetGuard · v3.2", size=12, color=SECONDARY, align="right")
    save(fig, "validation.png")


if __name__ == "__main__":
    architecture()
    validation()
