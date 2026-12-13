"""Plots: Gantt chart of an executed episode."""
from __future__ import annotations

from typing import List, Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from .controller import EpisodeResult  # noqa: E402

# Categorical palette, fixed order (validated reference palette, light mode).
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
TEXT = "#191919"
TEXT2 = "#666666"
GRID = "#e6e6e6"
STRATEGY_COLORS = {
    "no-replan": "#8c8c8c", "always": SERIES[0], "event": SERIES[1],
    "threshold-5": SERIES[2], "threshold-15": SERIES[6],
}


def style_axes(ax) -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=TEXT2, labelsize=9)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def resource_of(action) -> str:
    s, args = action.schema, action.args
    if s in ("move", "load-agv", "unload-agv", "store"):
        return args[0]
    if s in ("load-machine", "unload-machine"):
        return args[0]
    return args[0]


def part_of(action) -> Optional[str]:
    for a in action.args:
        if a.startswith("p") and a[1:].isdigit():
            return a
    return None


def gantt(results: List[EpisodeResult], titles: List[str], path: str) -> None:
    rows = sorted({resource_of(r.action) for res in results for r in res.log},
                  key=lambda x: (x.startswith("agv"), x.startswith("arm"), x))
    parts = sorted({p for res in results for r in res.log if (p := part_of(r.action))},
                   key=lambda x: int(x[1:]))
    pcolor = {p: SERIES[i % len(SERIES)] for i, p in enumerate(parts)}
    tmax = max(res.makespan for res in results) * 1.03
    fig, axes = plt.subplots(len(results), 1, figsize=(11, 1.0 + 0.42 * len(rows) * len(results)),
                             sharex=True, squeeze=False)
    for ax, res, title in zip(axes[:, 0], results, titles):
        y = {r: i for i, r in enumerate(rows)}
        # Breakdown windows.
        downs = {}
        for ev in res.events:
            if ev.kind == "breakdown" and ev.target in y:
                downs.setdefault(ev.target, []).append((ev.time, ev.payload["repair_at"]))
        for m, spans in downs.items():
            for a, b in spans:
                ax.barh(y[m], b - a, left=a, height=0.86, color="none", edgecolor=TEXT2,
                        hatch="////", linewidth=0)
                ax.text(a, y[m] + 0.5, "breakdown", fontsize=7, color=TEXT2, va="bottom")
        for rec in res.log:
            p = part_of(rec.action)
            row = y[resource_of(rec.action)]
            color = pcolor.get(p, "#b3b3b3")
            if rec.action.schema == "move":
                color = "#cfcfcf"
            ax.barh(row, max(rec.end - rec.start, 0.05), left=rec.start, height=0.62,
                    color=color if rec.status == "done" else "white",
                    edgecolor="white" if rec.status == "done" else SERIES[7],
                    linewidth=0.8 if rec.status == "done" else 1.4)
            if rec.action.schema in ("cnc-process", "oven-treat") and rec.end - rec.start > 4:
                ax.text((rec.start + rec.end) / 2, row, p, ha="center", va="center",
                        fontsize=7.5, color="white" if rec.status == "done" else TEXT)
        last_label = -1e9
        for rp in res.replans:
            if rp.adopted:
                ax.axvline(rp.time, color=TEXT, linewidth=1.0, linestyle=(0, (3, 2)))
                if rp.time - last_label > 0.04 * tmax:      # avoid overlapping labels
                    ax.text(rp.time, len(rows) - 0.4, " replan", fontsize=7.5, color=TEXT)
                    last_label = rp.time
        ax.set_yticks(range(len(rows)))
        ax.set_yticklabels(rows)
        ax.invert_yaxis()
        ax.set_xlim(0, tmax)
        style_axes(ax)
        ax.set_title(f"{title}: makespan {res.makespan:.1f} s "
                     f"(nominal {res.nominal_makespan:.1f} s)",
                     loc="left", fontsize=10, color=TEXT)
    axes[-1, 0].set_xlabel("time (s)", color=TEXT2, fontsize=9)
    handles = [plt.Rectangle((0, 0), 1, 1, color=pcolor[p]) for p in parts]
    handles += [plt.Rectangle((0, 0), 1, 1, color="#cfcfcf"),
                plt.Rectangle((0, 0), 1, 1, facecolor="white", edgecolor=SERIES[7]),
                plt.Rectangle((0, 0), 1, 1, facecolor="white", edgecolor=TEXT2, hatch="////")]
    labels = parts + ["AGV travel", "aborted action", "machine down"]
    fig.legend(handles, labels, loc="upper right", ncol=len(labels), fontsize=8, frameon=False)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(path, dpi=150)
    plt.close(fig)
