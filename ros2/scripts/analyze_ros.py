#!/usr/bin/env python3
"""Analyse the ROS 2 + PlanSys2 episodes and compare them with the
discrete-event simulation of the core (same problems, same worlds).

    .venv/bin/python ros2/scripts/analyze_ros.py

Reads ros2/results/episodes.jsonl and results/episodes.csv; writes
ros2/results/summary.md, fig_sim_vs_ros.png and gantt_ros.png.
"""
from __future__ import annotations

import csv
import json
import os
import sys
from collections import defaultdict

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from replancell.cell import CellConfig, DYNAMIC, load_cell_domain, make_problem  # noqa: E402
from replancell.controller import EpisodeResult, ReplanRecord  # noqa: E402
from replancell.engine import ExecRecord, WorldEvent  # noqa: E402
from replancell.grounding import ground  # noqa: E402
from replancell.viz import GRID, STRATEGY_COLORS, TEXT, TEXT2, gantt, style_axes  # noqa: E402

ORDER = ["no-replan", "event", "threshold-5", "always"]
RES = os.path.join(ROOT, "ros2", "results")


def load():
    ros = [json.loads(l) for l in open(os.path.join(RES, "episodes.jsonl"))]
    sim = {}
    with open(os.path.join(ROOT, "results", "episodes.csv")) as fh:
        for r in csv.DictReader(fh):
            sim[(int(r["problem_seed"]), int(r["world_seed"]), r["severity"], r["strategy"])] = r
    return ros, sim


def boot_ci(x, n=10000, seed=0):
    x = np.asarray(x, float)
    rng = np.random.default_rng(seed)
    means = x[rng.integers(0, len(x), size=(n, len(x)))].mean(axis=1)
    return x.mean(), np.percentile(means, 2.5), np.percentile(means, 97.5)


def main():
    ros, sim = load()
    nominal_ros = [r for r in ros if r["severity"] == "none"]
    eps = [r for r in ros if r["severity"] != "none"]
    by = defaultdict(dict)
    for r in eps:
        by[r["strategy"]][r["world_seed"]] = r
    strategies = [s for s in ORDER if s in by]
    worlds = sorted(set.intersection(*(set(by[s]) for s in strategies)))
    k = eps[0]["time_scale"]
    lines = ["# ReplanCell on ROS 2 + PlanSys2: results", ""]
    lines.append(f"Problem seed 0 (4 parts), severity high, {len(worlds)} worlds "
                 f"({worlds[0]}-{worlds[-1]}), simulated time x{k:g} wall-clock. "
                 "Makespans in simulated seconds.")
    if nominal_ros:
        n = nominal_ros[0]
        lines.append(f"Undisturbed run on PlanSys2: makespan {n['makespan']:.1f} s "
                     f"vs {n['nominal']:.1f} s predicted by the discrete-event model "
                     f"(+{100 * (n['makespan'] / n['nominal'] - 1):.1f} % of dispatch overhead).")
    lines += ["", "| strategy | success | makespan ROS | makespan DES | overhead ROS | "
              "replan calls | adopted | plan failures | stop-and-replan | planning latency "
              "(wall s, mean) |", "|---|---|---|---|---|---|---|---|---|---|"]
    for s in strategies:
        rs = [by[s][w] for w in worlds if by[s][w]["success"]]      # completed episodes
        ds = [float(sim[(0, w, "high", s)]["makespan"]) for w in worlds if by[s][w]["success"]]
        lat = [r["latency_mean"] for r in rs if r["replan_calls"]]
        lines.append(
            f"| {s} | {len(rs)}/{len(worlds)} "
            f"| {np.mean([r['makespan'] for r in rs]):.1f} | {np.mean(ds):.1f} "
            f"| {100 * np.mean([r['overhead'] for r in rs]):.1f} % "
            f"| {np.mean([r['replan_calls'] for r in rs]):.1f} "
            f"| {np.mean([r['replans_adopted'] for r in rs]):.1f} "
            f"| {np.mean([r['failures'] for r in rs]):.1f} "
            f"| {np.mean([r.get('resyncs', 0) for r in rs]):.1f} "
            f"| {np.mean(lat) if lat else 0:.2f} |")
    failed = [r for r in eps if not r["success"]]
    if failed:
        lines += ["", "Not completed: " + ", ".join(
            f"world {r['world_seed']} {r['strategy']}" for r in failed)
            + " (the PlanSys2 node crashed with a segmentation fault during a plan replacement)."]
    lines += ["", "Paired difference in makespan vs no-replan (same world), mean and 95 % "
              "bootstrap CI, simulated seconds:", "",
              "| strategy | ROS + PlanSys2 | discrete-event model |", "|---|---|---|"]
    for s in strategies:
        if s == "no-replan":
            continue
        ok = [w for w in worlds if by[s][w]["success"] and by["no-replan"][w]["success"]]
        d_ros = [by[s][w]["makespan"] - by["no-replan"][w]["makespan"] for w in ok]
        d_sim = [float(sim[(0, w, "high", s)]["makespan"])
                 - float(sim[(0, w, "high", "no-replan")]["makespan"]) for w in ok]
        a = boot_ci(d_ros)
        b = boot_ci(d_sim)
        lines.append(f"| {s} (n={len(ok)}) | {a[0]:+.1f} ({a[1]:+.1f}, {a[2]:+.1f}) "
                     f"| {b[0]:+.1f} ({b[1]:+.1f}, {b[2]:+.1f}) |")
    groups = {"live replacement only": [], "with stop-and-replan": []}
    for s in strategies:
        if s == "no-replan":
            continue
        for w in worlds:
            r = by[s][w]
            if r["success"] and by["no-replan"][w]["success"]:
                g = "live replacement only" if r.get("resyncs", 0) == 0 else "with stop-and-replan"
                groups[g].append(r["makespan"] - by["no-replan"][w]["makespan"])
    lines += ["", "Replanning episodes split by whether the supervisor had to stop the plan "
              "(observational: stops happen more in some worlds than others):", "",
              "| episodes | n | mean difference vs no-replan | better than no-replan |",
              "|---|---|---|---|"]
    for g, d in groups.items():
        if d:
            lines.append(f"| {g} | {len(d)} | {np.mean(d):+.1f} s | {sum(x < 0 for x in d)}/{len(d)} |")
    xs, ys = [], []
    for s in strategies:
        for w in worlds:
            if not by[s][w]["success"]:
                continue
            xs.append(float(sim[(0, w, "high", s)]["makespan"]))
            ys.append(by[s][w]["makespan"])
    r = np.corrcoef(xs, ys)[0, 1]
    lines += ["", f"Agreement between the two executions over {len(xs)} (world, strategy) "
              f"pairs: Pearson r = {r:.2f}, ROS / DES makespan ratio = "
              f"{np.mean(np.array(ys) / np.array(xs)):.3f} on average.", ""]
    with open(os.path.join(RES, "summary.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))

    # -- figure: DES vs ROS makespan per episode -------------------------- #
    fig, ax = plt.subplots(figsize=(5.6, 5.0))
    lo, hi = min(xs + ys) * 0.95, max(xs + ys) * 1.03
    ax.plot([lo, hi], [lo, hi], color=TEXT2, linewidth=1, linestyle=(0, (3, 2)))
    ax.text(hi, hi, " y = x", color=TEXT2, fontsize=8, va="bottom", ha="right")
    for s in strategies:
        okw = [w for w in worlds if by[s][w]["success"]]
        px = [float(sim[(0, w, "high", s)]["makespan"]) for w in okw]
        py = [by[s][w]["makespan"] for w in okw]
        ax.scatter(px, py, s=46, color=STRATEGY_COLORS[s], edgecolor="white", linewidth=1.5,
                   label=s, zorder=3)
    ax.set_xlim(lo, hi)
    ax.set_ylim(lo, hi)
    ax.set_xlabel("makespan, discrete-event model (s)", color=TEXT2, fontsize=9)
    ax.set_ylabel("makespan, ROS 2 + PlanSys2 (s)", color=TEXT2, fontsize=9)
    style_axes(ax)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_title(f"Same worlds, two executions (r = {r:.2f})", loc="left", fontsize=10,
                 color=TEXT)
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    fig.tight_layout()
    fig.savefig(os.path.join(RES, "fig_sim_vs_ros.png"), dpi=150)
    plt.close(fig)

    # -- Gantt of the executions of one world ----------------------------- #
    world = 1 if 1 in worlds else worlds[0]
    problem = make_problem(CellConfig(n_parts=4, seed=0))
    base = ground(load_cell_domain(), problem, DYNAMIC)
    results, titles = [], []
    for s in ("no-replan", "threshold-5"):
        if s not in by:
            continue
        e = by[s][world]
        res = EpisodeResult(bool(e["success"]), e["makespan"], e["nominal"])
        for t in e["trace"]:
            if "end" not in t:
                continue
            res.log.append(ExecRecord(base.by_key[tuple(t["key"])], t["start"], t["end"],
                                      "done" if t["status"] == "done" else "aborted", t["plan"]))
        res.replans = [ReplanRecord(**{f: rp[f] for f in ReplanRecord.__dataclass_fields__})
                       for rp in e["replans"]]
        res.events = [WorldEvent(**ev) for ev in e["events"]]
        results.append(res)
        titles.append(f"PlanSys2, {s}")
    gantt(results, titles, os.path.join(RES, "gantt_ros.png"))


if __name__ == "__main__":
    main()
