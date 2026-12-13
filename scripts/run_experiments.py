"""Batch experiments: every strategy on the same disturbed worlds.

Example:
    python scripts/run_experiments.py --problems 3 --worlds 30 --workers 8
Writes results/episodes.csv (one row per episode) and results/replans.csv.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from multiprocessing import Pool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from replancell.cell import CellConfig, load_cell_domain, make_problem  # noqa: E402
from replancell.controller import STRATEGIES, initial_plan, run_episode  # noqa: E402
from replancell.world import make_world  # noqa: E402

_DOMAIN = None


def _domain():
    global _DOMAIN
    if _DOMAIN is None:
        _DOMAIN = load_cell_domain()
    return _DOMAIN


def _objects(problem, typ):
    return sorted(o for o, t in problem.objects.items() if t == typ)


def plan_job(args):
    n_parts, pseed = args
    problem = make_problem(CellConfig(n_parts=n_parts, seed=pseed))
    return pseed, initial_plan(_domain(), problem)


def episode_job(args):
    n_parts, pseed, wseed, severity, strat, init = args
    problem = make_problem(CellConfig(n_parts=n_parts, seed=pseed))
    nominal = init[1]
    world = make_world(pseed * 1000 + wseed, severity, nominal,
                       _objects(problem, "machine"), _objects(problem, "part"))
    t0 = time.perf_counter()
    res = run_episode(_domain(), problem, world, STRATEGIES[strat], init_plan=init)
    wall = time.perf_counter() - t0
    lat = [r.latency for r in res.replans]
    adopted = [r for r in res.replans if r.adopted]
    norm = [r.distance / max(1, r.old_len + r.new_len) for r in adopted]
    row = dict(
        problem_seed=pseed, world_seed=wseed, severity=severity, strategy=strat,
        success=int(res.success), makespan=round(res.makespan, 3),
        nominal=round(res.nominal_makespan, 3),
        overhead=round(res.makespan / res.nominal_makespan - 1.0, 5),
        replan_calls=len(res.replans), replans_adopted=len(adopted),
        latency_mean=round(sum(lat) / len(lat), 4) if lat else 0.0,
        latency_max=round(max(lat), 4) if lat else 0.0,
        latency_total=round(sum(lat), 4),
        plan_distance_sum=sum(r.distance for r in adopted),
        plan_distance_norm_mean=round(sum(norm) / len(norm), 4) if norm else 0.0,
        aborted_time=round(res.aborted_time, 3),
        n_world_events=sum(1 for e in res.events if e.kind in ("breakdown", "deplete")),
        wall_seconds=round(wall, 3),
    )
    replans = [dict(problem_seed=pseed, world_seed=wseed, severity=severity, strategy=strat,
                    time=round(r.time, 3), reason=r.reason, adopted=int(r.adopted),
                    latency=round(r.latency, 4), old_ms=round(r.old_ms, 3),
                    new_ms=round(r.new_ms, 3), distance=r.distance,
                    old_len=r.old_len, new_len=r.new_len) for r in res.replans]
    return row, replans


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--parts", type=int, default=4)
    ap.add_argument("--problems", type=int, default=3, help="number of problem instances")
    ap.add_argument("--worlds", type=int, default=30, help="disturbance seeds per problem")
    ap.add_argument("--severities", nargs="+", default=["low", "medium", "high"])
    ap.add_argument("--strategies", nargs="+", default=list(STRATEGIES))
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--out", default="results")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    t0 = time.time()
    with Pool(args.workers) as pool:
        plans = dict(pool.map(plan_job, [(args.parts, p) for p in range(args.problems)]))
        for p, (_, ms, sec) in sorted(plans.items()):
            print(f"problem {p}: nominal makespan {ms:.1f} s (planned in {sec:.1f} s)")
        jobs = [(args.parts, p, w, sev, s, plans[p])
                for p in range(args.problems) for w in range(args.worlds)
                for sev in args.severities for s in args.strategies]
        rows, replan_rows = [], []
        for i, (row, rps) in enumerate(pool.imap_unordered(episode_job, jobs, chunksize=2)):
            rows.append(row)
            replan_rows.extend(rps)
            if (i + 1) % 50 == 0 or i + 1 == len(jobs):
                print(f"  {i + 1}/{len(jobs)} episodes ({time.time() - t0:.0f} s)", flush=True)

    key = lambda r: (r["severity"], r["strategy"], r["problem_seed"], r["world_seed"])
    rows.sort(key=key)
    with open(os.path.join(args.out, "episodes.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    replan_rows.sort(key=lambda r: key(r) + (r["time"],))
    with open(os.path.join(args.out, "replans.csv"), "w", newline="") as fh:
        fields = ["problem_seed", "world_seed", "severity", "strategy", "time", "reason",
                  "adopted", "latency", "old_ms", "new_ms", "distance", "old_len", "new_len"]
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(replan_rows)
    print(f"done: {len(rows)} episodes in {time.time() - t0:.0f} s -> {args.out}/")


if __name__ == "__main__":
    main()
