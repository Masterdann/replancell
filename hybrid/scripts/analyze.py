"""Summarise Module B's results: results/summary.md and two figures."""
import csv
import json
import os
from collections import defaultdict

import numpy as np
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from replancell.viz import GRID, SERIES, TEXT, TEXT2, style_axes  # noqa: E402

HERE = os.environ.get("REPLANCELL_HYBRID") or os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))
RES = os.path.join(HERE, "results")
STRATS = ["none", "scratch", "reuse", "repair"]
ALGS = ["adaptive", "incremental"]
ALG_NAME = {"adaptive": "lazy (adaptive)", "incremental": "eager (incremental)"}
STATUS_BAD = "#d03b3b"         # status colour, always with a marker and a label


def load(name):
    with open(os.path.join(RES, name)) as f:
        return list(csv.DictReader(f))


def boot_ci(x, n=10000, seed=0):
    x = np.asarray(x, float)
    rng = np.random.default_rng(seed)
    means = x[rng.integers(0, len(x), size=(n, len(x)))].mean(axis=1)
    return x.mean(), np.percentile(means, 2.5), np.percentile(means, 97.5)


def num(r, k):
    return float(r[k])


# --------------------------------------------------------------------------- #
def scaling_section(lines):
    rows = load("scaling.csv")
    cfgs = [("adaptive", "False", "lazy, no bounds"), ("adaptive", "True", "lazy, with bounds"),
            ("incremental", "True", "eager")]
    sizes = sorted({int(r["n_parts"]) for r in rows})
    agg = {}
    for alg, inf, _ in cfgs:
        for n in sizes:
            rs = [r for r in rows if r["algorithm"] == alg and r["informed"] == inf
                  and int(r["n_parts"]) == n and r["solved"] == "True"]
            agg[(alg, inf, n)] = (np.mean([num(r, "cost") for r in rs]),
                                  np.mean([num(r, "samples") for r in rs]),
                                  np.mean([num(r, "wall") for r in rs]), len(rs))
    lines += ["## 1. Initial planning: lazy vs eager", "",
              "Mean over 3 problem seeds. Cost is the predicted treatment makespan (minutes); "
              "samples are the set-points the streams produced; time is wall-clock seconds.", "",
              "| parts | " + " | ".join(f"{c[2]}: cost / samples / time" for c in cfgs) + " |",
              "|---|" + "---|" * len(cfgs)]
    for n in sizes:
        cells = []
        for alg, inf, _ in cfgs:
            c, s, w, k = agg[(alg, inf, n)]
            cells.append(f"{c:.1f} / {s:.0f} / {w:.2f} s" + ("" if k == 3 else f" ({k}/3 solved)"))
        lines.append(f"| {n} | " + " | ".join(cells) + " |")

    fig, axes = plt.subplots(1, 3, figsize=(13.5, 3.6))
    colors = [TEXT2, SERIES[0], SERIES[1]]
    styles = ["--", "-", "-"]
    for (alg, inf, name), col, ls in zip(cfgs, colors, styles):
        xs = sizes
        axes[0].plot(xs, [agg[(alg, inf, n)][1] for n in xs], ls, color=col, lw=2,
                     marker="o", ms=5, label=name)
        axes[1].plot(xs, [agg[(alg, inf, n)][2] for n in xs], ls, color=col, lw=2,
                     marker="o", ms=5, label=name)
        axes[2].plot(xs, [agg[(alg, inf, n)][0] for n in xs], ls, color=col, lw=2,
                     marker="o", ms=5, label=name)
    axes[0].set_title("Set-points sampled", loc="left", fontsize=11, color=TEXT)
    axes[1].set_title("Planning time (s, log scale)", loc="left", fontsize=11, color=TEXT)
    axes[1].set_yscale("log")
    axes[2].set_title("Plan makespan (min)", loc="left", fontsize=11, color=TEXT)
    for ax in axes:
        style_axes(ax)
        ax.grid(axis="y", color=GRID, linewidth=0.8)
        ax.set_xlabel("parts", color=TEXT2)
        ax.set_xticks(sizes)
    axes[0].legend(frameon=False, fontsize=9)
    fig.tight_layout()
    fig.savefig(os.path.join(RES, "fig_scaling.png"), dpi=150)
    plt.close(fig)
    lines += ["", "![Lazy vs eager](fig_scaling.png)", ""]
    return agg, sizes


# --------------------------------------------------------------------------- #
def replanning_section(lines):
    eps = load("episodes.csv")
    by = {(r["strategy"], r["algorithm"], int(r["world"])): r for r in eps}
    worlds = sorted({int(r["world"]) for r in eps})
    lines += ["## 2. Replanning under drift", "",
              f"{len(worlds)} worlds, 10 parts, problem seed 0. Totals over all worlds for parts; "
              "means per world otherwise; per-replan figures average over replans.", "",
              "| algorithm | strategy | good | scrapped | missed | makespan (min) | replans | "
              "samples / replan | time / replan (s) | skeleton kept | batches regrouped / replan |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    stats = {}
    for alg in ALGS:
        for st in STRATS:
            rs = [by[(st, alg, w)] for w in worlds]
            rep = sum(num(r, "replans") for r in rs)
            stats[(alg, st)] = dict(
                good=sum(num(r, "good") for r in rs), scrap=sum(num(r, "scrapped") for r in rs),
                missed=sum(num(r, "missed") for r in rs),
                ms=np.mean([num(r, "makespan") for r in rs]), rep=rep / len(rs),
                spr=sum(num(r, "samples") for r in rs) / rep if rep else 0,
                wpr=sum(num(r, "wall") for r in rs) / rep if rep else 0,
                kept=sum(num(r, "repaired") for r in rs) / rep if rep else 0,
                chg=sum(num(r, "changed") for r in rs) / rep if rep else 0)
            s = stats[(alg, st)]
            per = (f"{s['spr']:.1f} | {s['wpr']:.2f} | "
                   + (f"{100 * s['kept']:.0f} %" if st == "repair" else "-")
                   + f" | {s['chg']:.2f}") if st != "none" else "- | - | - | -"
            lines.append(f"| {ALG_NAME[alg]} | {st} | {s['good']:.0f} | {s['scrap']:.0f} | "
                         f"{s['missed']:.0f} | {s['ms']:.1f} | {s['rep']:.1f} | {per} |")

    lines += ["", "Paired against replanning from scratch (same world, same algorithm): "
              "mean difference per world and 95 % bootstrap CI.", "",
              "| algorithm | strategy | samples | makespan (min) | planning time (s) |",
              "|---|---|---|---|---|"]
    paired = {}
    for alg in ALGS:
        for st in ("reuse", "repair"):
            ws = [w for w in worlds if num(by[("scratch", alg, w)], "replans") > 0]
            cells = []
            for k in ("samples", "makespan", "wall"):
                d = [num(by[(st, alg, w)], k) - num(by[("scratch", alg, w)], k) for w in ws]
                m, lo, hi = boot_ci(d)
                paired[(alg, st, k)] = (m, lo, hi)
                fmt = "{:+.2f}" if k == "wall" else "{:+.1f}"
                cells.append(f"{fmt.format(m)} ({fmt.format(lo)}, {fmt.format(hi)})")
            lines.append(f"| {ALG_NAME[alg]} | {st} | " + " | ".join(cells) + " |")

    lines += ["", "Scrap without replanning, by the kind of drift a world contains "
              "(worlds can contain several kinds):", "",
              "| drift | worlds | parts scrapped per world | orders missed per world |",
              "|---|---|---|---|"]
    for k in ("bias", "heat", "tmax", "rush"):
        rs = [by[("none", "incremental", w)] for w in worlds
              if k in by[("none", "incremental", w)]["drifts"].split(",")]
        if rs:
            lines.append(f"| {k} | {len(rs)} | {np.mean([num(r, 'scrapped') for r in rs]):.2f} | "
                         f"{np.mean([num(r, 'missed') for r in rs]):.2f} |")
    return stats, paired, by, worlds


# --------------------------------------------------------------------------- #
def profile_figure(by, worlds, world=None):
    with open(os.path.join(RES, "traces.json")) as f:
        traces = json.load(f)
    if world is None:   # the world where open-loop execution scraps the most
        world = max(worlds, key=lambda w: (num(by[("none", "incremental", w)], "scrapped"), -w))
    drifts = by[("none", "incremental", world)]["drifts"]
    from replancell_hybrid.sim import make_world      # same world as the episodes
    plan_ms = num(by[("none", "incremental", world)], "planned")
    ws = make_world(world, plan_ms, 10).drifts
    panels = [("none", "No replanning (open loop)"), ("repair", "Replanning, skeleton repair")]
    tmax = max(max(b["end"] for b in traces[f"{world}-incremental-{s}"]["trace"]) for s, _ in panels)
    fig, axes = plt.subplots(2, 1, figsize=(11, 6.2), sharex=True, sharey=True)
    for ax, (st, title) in zip(axes, panels):
        tr = traces[f"{world}-incremental-{st}"]["trace"]
        prev_end, prev_temp = 0.0, tr[0]["from"]
        for b in tr:
            if b["ramp"] > prev_end:
                ax.plot([prev_end, b["ramp"]], [prev_temp, prev_temp], color=TEXT2, lw=1.5)
            ax.plot([b["ramp"], b["start"]], [b["from"], b["actual"]], color=TEXT2, lw=1.5)
            ax.plot([b["start"], b["end"]], [b["actual"], b["actual"]], color=SERIES[0], lw=2.5,
                    solid_capstyle="butt")
            lo = max(w[0] for w in b["windows"])
            hi = min(w[1] for w in b["windows"])
            if lo <= hi:
                ax.fill_between([b["start"], b["end"]], lo, hi, color=SERIES[0], alpha=0.12,
                                lw=0)
            else:   # two windows that do not overlap any more: show both
                for w in b["windows"]:
                    ax.fill_between([b["start"], b["end"]], w[0], w[1], color=SERIES[0],
                                    alpha=0.08, lw=0)
            label = "+".join(b["parts"])
            mid = (b["start"] + b["end"]) / 2
            bad = [p for p, ok in zip(b["parts"], b["ok"]) if not ok]
            ax.text(mid, max(b["actual"], hi) + 4, label, ha="center", va="bottom",
                    fontsize=7.5, color=TEXT)
            if bad:
                ax.plot(mid, b["actual"], marker="x", ms=9, mew=2.2, color=STATUS_BAD)
                ax.text(mid, min(b["actual"], lo) - 6, "scrap: " + ",".join(bad), ha="center",
                        va="top", fontsize=7.5, color=STATUS_BAD)
            prev_end, prev_temp = b["end"], b["actual"]
        for d in ws:
            ax.axvline(d.time, color=TEXT, lw=1, ls=(0, (3, 2)))
            txt = {"bias": lambda v: f"bias {v:+.0f} °C", "heat": lambda v: f"heating x{v:.2f}",
                   "tmax": lambda v: f"t_max {v:.0f} °C", "rush": lambda v: f"rush order {v.name}"}
            ax.text(d.time + 1, 312, txt[d.kind](d.value), fontsize=8, color=TEXT, va="top")
        style_axes(ax)
        ax.set_title(f"{title}: {sum(sum(b['ok']) for b in tr)} good, "
                     f"{sum(len(b['ok']) - sum(b['ok']) for b in tr)} scrapped, "
                     f"done at {tr[-1]['end']:.0f} min", loc="left", fontsize=11, color=TEXT)
        ax.set_ylabel("actual temperature (°C)", color=TEXT2)
        ax.set_ylim(0, 320)
        ax.set_xlim(0, tmax * 1.02)
    axes[-1].set_xlabel("time (min)", color=TEXT2)
    fig.text(0.01, 0.005, "Blue: soak at the oven's actual temperature; shaded: the admissible "
             "window of the parts in the batch; grey: ramps. Dashed: drifts, learned at the "
             "next batch.", fontsize=8, color=TEXT2)
    fig.tight_layout(rect=(0, 0.02, 1, 1))
    fig.savefig(os.path.join(RES, "fig_oven_profile.png"), dpi=150)
    plt.close(fig)
    return world, drifts


def main():
    lines = ["# Module B results", ""]
    scaling_section(lines)
    stats, paired, by, worlds = replanning_section(lines)
    world, drifts = profile_figure(by, worlds)
    lines += ["", f"![Oven temperature, world {world} ({drifts})](fig_oven_profile.png)", ""]
    with open(os.path.join(RES, "summary.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
