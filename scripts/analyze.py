"""Analyze results/episodes.csv and results/replans.csv.

Paired bootstrap: every strategy ran on the same (problem, world) pairs, so we
compare strategies on per-pair differences and resample pairs.

    python scripts/analyze.py --in results
Writes results/summary.md and results/fig_*.png.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from collections import defaultdict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from replancell.viz import GRID, STRATEGY_COLORS, TEXT, TEXT2, style_axes  # noqa: E402

SEV_ORDER = ["low", "medium", "high"]
STRAT_ORDER = ["no-replan", "event", "threshold-15", "threshold-5", "always"]
B = 10_000


def read(path):
    with open(path) as fh:
        return list(csv.DictReader(fh))


def boot_mean_ci(x, rng):
    x = np.asarray(x, float)
    idx = rng.integers(0, len(x), size=(B, len(x)))
    means = x[idx].mean(axis=1)
    return x.mean(), np.percentile(means, 2.5), np.percentile(means, 97.5), means


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default="results")
    args = ap.parse_args()
    eps = read(os.path.join(args.inp, "episodes.csv"))
    reps = read(os.path.join(args.inp, "replans.csv"))
    rng = np.random.default_rng(0)

    sevs = [s for s in SEV_ORDER if any(r["severity"] == s for r in eps)]
    strats = [s for s in STRAT_ORDER if any(r["strategy"] == s for r in eps)]
    by = defaultdict(dict)   # (sev, strat) -> {(p, w): row}
    for r in eps:
        by[(r["severity"], r["strategy"])][(r["problem_seed"], r["world_seed"])] = r

    lines = ["# ReplanCell: results", ""]
    n_pairs = len(next(iter(by.values())))
    lines.append(f"{n_pairs} disturbed worlds per severity "
                 f"(problem instances x disturbance seeds); every strategy faces the same worlds.")
    lines.append("Overhead = executed makespan / nominal makespan - 1. "
                 "CIs: 95% bootstrap over worlds (10,000 resamples).")
    lines.append("")

    # ---------------- summary table ----------------
    lines.append("## Summary per severity and strategy")
    lines.append("")
    lines.append("| severity | strategy | success | overhead % (95% CI) | replan calls | "
                 "adopted | mean latency (ms) | p95 latency (ms) | planning time / episode (s) | "
                 "plan distance per adopted replan |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    stats = {}
    for sev in sevs:
        for st in strats:
            rows = list(by[(sev, st)].values())
            ov = [100 * float(r["overhead"]) for r in rows]
            m, lo, hi, _ = boot_mean_ci(ov, rng)
            calls = np.mean([int(r["replan_calls"]) for r in rows])
            adopted = np.mean([int(r["replans_adopted"]) for r in rows])
            lat = [1000 * float(x["latency"]) for x in reps
                   if x["severity"] == sev and x["strategy"] == st]
            ptime = np.mean([float(r["latency_total"]) for r in rows])
            dist = [float(r["plan_distance_norm_mean"]) for r in rows
                    if int(r["replans_adopted"]) > 0]
            succ = np.mean([int(r["success"]) for r in rows])
            stats[(sev, st)] = dict(m=m, lo=lo, hi=hi, ptime=ptime, calls=calls,
                                    dist=np.mean(dist) if dist else 0.0)
            lines.append(
                f"| {sev} | {st} | {succ:.0%} | {m:.1f} ({lo:.1f}, {hi:.1f}) | {calls:.1f} | "
                f"{adopted:.1f} | {np.mean(lat) if lat else 0:.0f} | "
                f"{np.percentile(lat, 95) if lat else 0:.0f} | {ptime:.2f} | "
                f"{np.mean(dist) if dist else 0:.2f} |")
    lines.append("")

    # ---------------- paired comparisons ----------------
    lines.append("## Paired bootstrap: overhead difference vs no-replan (percentage points)")
    lines.append("")
    lines.append("Negative = the strategy finishes earlier than never replanning on the same world.")
    lines.append("")
    lines.append("| severity | strategy | mean diff | 95% CI | P(diff < 0) | worlds where it wins / loses |")
    lines.append("|---|---|---|---|---|---|")
    for sev in sevs:
        base = by[(sev, "no-replan")]
        for st in strats:
            if st == "no-replan":
                continue
            cur = by[(sev, st)]
            keys = sorted(set(base) & set(cur))
            d = [100 * (float(cur[k]["overhead"]) - float(base[k]["overhead"])) for k in keys]
            m, lo, hi, means = boot_mean_ci(d, rng)
            wins = sum(x < -1e-9 for x in d)
            losses = sum(x > 1e-9 for x in d)
            lines.append(f"| {sev} | {st} | {m:+.2f} | ({lo:+.2f}, {hi:+.2f}) | "
                         f"{np.mean(means < 0):.3f} | {wins} / {losses} |")
    lines.append("")

    lines.append("## Paired bootstrap: threshold-5 vs always")
    lines.append("")
    lines.append("Does replanning on every deviation buy anything over a 5% makespan threshold?")
    lines.append("")
    lines.append("| severity | overhead diff (pp) 95% CI | planning-time diff (s/episode) 95% CI |")
    lines.append("|---|---|---|")
    if "threshold-5" in strats and "always" in strats:
        for sev in sevs:
            a, b = by[(sev, "threshold-5")], by[(sev, "always")]
            keys = sorted(set(a) & set(b))
            d = [100 * (float(a[k]["overhead"]) - float(b[k]["overhead"])) for k in keys]
            dt = [float(a[k]["latency_total"]) - float(b[k]["latency_total"]) for k in keys]
            m, lo, hi, _ = boot_mean_ci(d, rng)
            m2, lo2, hi2, _ = boot_mean_ci(dt, rng)
            lines.append(f"| {sev} | {m:+.2f} ({lo:+.2f}, {hi:+.2f}) | "
                         f"{m2:+.2f} ({lo2:+.2f}, {hi2:+.2f}) |")
    lines.append("")

    # ---------------- figures ----------------
    # 1) overhead by severity
    fig, ax = plt.subplots(figsize=(8, 3.6))
    width = 0.8 / len(strats)
    for i, st in enumerate(strats):
        xs = np.arange(len(sevs)) + (i - (len(strats) - 1) / 2) * width
        ms = [stats[(s, st)]["m"] for s in sevs]
        err = [[stats[(s, st)]["m"] - stats[(s, st)]["lo"] for s in sevs],
               [stats[(s, st)]["hi"] - stats[(s, st)]["m"] for s in sevs]]
        ax.bar(xs, ms, width * 0.9, color=STRATEGY_COLORS[st], label=st,
               edgecolor="white", linewidth=1)
        ax.errorbar(xs, ms, yerr=err, fmt="none", ecolor=TEXT2, elinewidth=1, capsize=2)
    ax.set_xticks(range(len(sevs)))
    ax.set_xticklabels([f"{s} disturbances" for s in sevs], color=TEXT)
    ax.set_ylabel("makespan overhead (%)", color=TEXT2, fontsize=9)
    ax.axhline(0, color=TEXT2, linewidth=0.8)
    style_axes(ax)
    ax.grid(axis="x", visible=False)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.legend(frameon=False, fontsize=8, ncol=len(strats), loc="upper left")
    ax.set_title("Makespan overhead vs nominal plan (mean, 95% bootstrap CI)",
                 loc="left", fontsize=10, color=TEXT)
    fig.tight_layout()
    fig.savefig(os.path.join(args.inp, "fig_overhead.png"), dpi=150)
    plt.close(fig)

    # 2) trade-off: planning time vs overhead, small multiples per severity
    fig, axes = plt.subplots(1, len(sevs), figsize=(10, 3.4), sharey=True)
    axes = np.atleast_1d(axes)
    for ax, sev in zip(axes, sevs):
        for st in strats:
            s = stats[(sev, st)]
            ax.plot([s["ptime"]], [s["m"]], "o", ms=8, color=STRATEGY_COLORS[st],
                    markeredgecolor="white", markeredgewidth=1.5)
            off = {"event": (6, -11), "threshold-5": (0, -14)}.get(st, (6, 3))
            ha = "center" if st == "threshold-5" else "left"
            ax.annotate(st, (s["ptime"], s["m"]), xytext=off, textcoords="offset points", ha=ha,
                        fontsize=7.5, color=TEXT)
        ax.set_title(f"{sev} disturbances", loc="left", fontsize=10, color=TEXT)
        ax.set_xlabel("planning time per episode (s)", color=TEXT2, fontsize=9)
        style_axes(ax)
        ax.grid(axis="y", color=GRID, linewidth=0.8)
    axes[0].set_ylabel("makespan overhead (%)", color=TEXT2, fontsize=9)
    fig.suptitle("Trade-off: replanning effort vs schedule quality (lower-left is better)",
                 x=0.01, ha="left", fontsize=10, color=TEXT)
    fig.tight_layout()
    fig.savefig(os.path.join(args.inp, "fig_tradeoff.png"), dpi=150)
    plt.close(fig)

    # 3) latency distribution
    fig, ax = plt.subplots(figsize=(7, 3.2))
    rs = [s for s in strats if s != "no-replan"]
    data = [[1000 * float(x["latency"]) for x in reps if x["strategy"] == st] for st in rs]
    bp = ax.boxplot(data, vert=False, showfliers=False, widths=0.5,
                    patch_artist=True, medianprops=dict(color=TEXT, linewidth=1.5))
    ax.set_yticklabels(rs)
    for patch, st in zip(bp["boxes"], rs):
        patch.set_facecolor(STRATEGY_COLORS[st])
        patch.set_edgecolor("white")
    ax.set_xlabel("replanning latency per call (ms): ground + search + post-process",
                  color=TEXT2, fontsize=9)
    style_axes(ax)
    ax.set_title("Replanning latency (all severities, whiskers 1.5 IQR)",
                 loc="left", fontsize=10, color=TEXT)
    fig.tight_layout()
    fig.savefig(os.path.join(args.inp, "fig_latency.png"), dpi=150)
    plt.close(fig)

    with open(os.path.join(args.inp, "summary.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
