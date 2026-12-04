import csv
import sqlite3
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

DATABASE = Path.home() / ".local/share/kubeedge-testbed/soak/soak.db"
HOST_COLOURS = {"edge-1": "#257de0", "edge-2": "#f47230", "edge-3": "#00b894"}
COMPONENT_LABELS = {
    "node": "Whole router",
    "edgecore": "EdgeCore",
    "containerd": "containerd",
    "containerd-shim-runc-v2": "containerd shims",
    "edgemesh-agent": "EdgeMesh agent",
    "web": "web",
    "node_exporter": "node exporter",
    "soak": "soak logger (shell)",
}
MEASURES = {"cpu_percent": "CPU use (% of one core)", "memory_mib": "Memory (MiB)"}
PERCENTILES = (5, 25, 50, 75, 95)
KEY = "Bar: median. Line: 5th to 95th percentile of the 5 s samples."
INK = "#191919"
SECONDARY_INK = "#666666"
GRID = "#e7e7e7"
AXIS = "#c2c2c2"

SAMPLES = """
WITH lasting AS (
    SELECT host, pid FROM process GROUP BY host, pid HAVING COUNT(*) > 1
)
SELECT host, process, SUM(cpu_percent), SUM(rss_mib)
FROM footprint JOIN lasting USING (host, pid)
GROUP BY host, process, time_s
HAVING COUNT(cpu_percent) = COUNT(*)
UNION ALL
SELECT host, 'node', cpu_percent, memory_mib
FROM (
    SELECT
        host,
        (user + nice + system + irq + softirq + steal
            - LAG(user + nice + system + irq + softirq + steal) OVER sample)
            / (uptime_s - LAG(uptime_s) OVER sample) AS cpu_percent,
        (mem_total_kb - mem_available_kb) / 1024.0 AS memory_mib
    FROM node
    WINDOW sample AS (PARTITION BY host ORDER BY time_s)
)
WHERE cpu_percent IS NOT NULL
"""


def read_samples():
    samples = {}
    with sqlite3.connect(DATABASE) as connection:
        for host, component, cpu_percent, memory_mib in connection.execute(SAMPLES):
            measures = samples.setdefault((component, host), {measure: [] for measure in MEASURES})
            measures["cpu_percent"].append(cpu_percent)
            measures["memory_mib"].append(memory_mib)
    return samples


def write_table(samples, components, path):
    with path.open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(
            ["component", "host", "samples"]
            + [f"{measure}_p{percentile}" for measure in MEASURES for percentile in PERCENTILES]
        )
        for component in components:
            for host in HOST_COLOURS:
                measures = samples[component, host]
                writer.writerow(
                    [component, host, len(measures["cpu_percent"])]
                    + [
                        f"{value:.2f}"
                        for measure in MEASURES
                        for value in np.percentile(measures[measure], PERCENTILES)
                    ]
                )


def draw_measure(axes, samples, components, measure):
    offsets = np.linspace(0.27, -0.27, len(HOST_COLOURS))
    rows = {component: len(components) - index - (0.35 if component != "node" else 0) for index, component in enumerate(components)}
    longest = 0
    labels = []
    for component in components:
        pooled = []
        reach = 0
        for offset, (host, colour) in zip(offsets, HOST_COLOURS.items()):
            values = samples[component, host][measure]
            pooled.extend(values)
            low, median, high = np.percentile(values, (5, 50, 95))
            row = rows[component] + offset
            axes.barh(row, median, height=0.2, color=colour, zorder=2)
            axes.plot([low, high], [row, row], color=INK, linewidth=0.8, solid_capstyle="butt", zorder=3)
            reach = max(reach, high)
        longest = max(longest, reach)
        labels.append((reach, rows[component], np.median(pooled)))
    for reach, row, median in labels:
        axes.text(reach + 0.02 * longest, row, f"{median:.1f}" if longest < 100 else f"{median:.0f}", va="center", ha="left", fontsize=7.5, color=SECONDARY_INK)
    axes.axhline(rows["node"] - 0.67, color=AXIS, linewidth=0.6)
    axes.set_xlim(0, longest * 1.13)
    axes.set_ylim(min(rows.values()) - 0.6, rows["node"] + 0.6)
    axes.set_xlabel(MEASURES[measure], fontsize=8.5, color=INK)
    axes.set_yticks(list(rows.values()), [COMPONENT_LABELS[component] for component in components], fontsize=8.5, color=INK)
    axes.tick_params(axis="x", labelsize=7.5, colors=SECONDARY_INK, color=AXIS, width=0.6)
    axes.tick_params(axis="y", length=0)
    axes.grid(axis="x", color=GRID, linewidth=0.6)
    axes.set_axisbelow(True)
    for side in ("top", "right", "bottom"):
        axes.spines[side].set_visible(False)
    axes.spines["left"].set_color(AXIS)
    axes.spines["left"].set_linewidth(0.6)


def draw_figure(samples, components, stem):
    figure, (cpu_axes, memory_axes) = plt.subplots(1, 2, figsize=(6.3, 3.9), sharey=True)
    draw_measure(cpu_axes, samples, components, "cpu_percent")
    draw_measure(memory_axes, samples, components, "memory_mib")
    figure.legend(
        handles=[plt.Rectangle((0, 0), 1, 1, color=colour, label=host) for host, colour in HOST_COLOURS.items()],
        loc="upper left",
        bbox_to_anchor=(0.005, 1.0),
        ncols=len(HOST_COLOURS),
        frameon=False,
        fontsize=8.5,
        labelcolor=INK,
        handlelength=1,
        handleheight=0.6,
        columnspacing=1.4,
    )
    figure.text(0.995, 0.965, KEY, ha="right", va="center", fontsize=7.5, color=SECONDARY_INK)
    figure.tight_layout(rect=(0, 0, 1, 0.94), w_pad=1.5)
    figure.savefig(stem.with_suffix(".pdf"))
    figure.savefig(stem.with_suffix(".png"), dpi=300)


def main():
    out_dir = Path(sys.argv[1])
    out_dir.mkdir(parents=True, exist_ok=True)
    samples = read_samples()
    components = list(COMPONENT_LABELS)
    write_table(samples, components, out_dir / "footprint.csv")
    draw_figure(samples, components, out_dir / "footprint")


if __name__ == "__main__":
    main()
