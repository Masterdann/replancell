"""Run Module B's experiments and write results/*.csv and results/traces.json.

1. Scaling: initial planning with the lazy (adaptive) and eager (incremental)
   algorithms, with and without optimistic cost bounds, for 6 to 14 parts.
2. Replanning: 30 worlds of oven drift x 4 strategies x 2 algorithms.
"""
import argparse
import csv
import json
import os
import sys
import time

from replancell_hybrid.oven import AMBIENT, make_oven_problem
from replancell_hybrid.planner import Memory, plan
from replancell_hybrid.sim import STRATEGIES, run_episode, summary

OUT = os.path.join(os.environ.get("REPLANCELL_HYBRID", "."), "results")


def worlds(spec):
    a, _, b = spec.partition("-")
    return range(int(a), int(b or a) + 1)


def scaling(sizes, seeds):
    rows = []
    for n in sizes:
        for seed in seeds:
            pr = make_oven_problem(n, seed)
            for alg, informed in (("adaptive", False), ("adaptive", True), ("incremental", True)):
                r = plan(pr.parts, pr.model, list(pr.parts), AMBIENT, "scratch", Memory(),
                         algorithm=alg, informed=informed, max_time=300)
                rows.append(dict(n_parts=n, seed=seed, algorithm=alg, informed=informed,
                                 solved=r.solved, cost=round(r.cost, 2), samples=r.samples,
                                 wall=round(r.wall, 3)))
                print(rows[-1], flush=True)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worlds", default="0-29")
    ap.add_argument("--parts", type=int, default=10)
    ap.add_argument("--sizes", default="6,8,10,12,14")
    ap.add_argument("--skip-scaling", action="store_true")
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)

    if not a.skip_scaling:
        rows = scaling([int(x) for x in a.sizes.split(",")], range(3))
        with open(os.path.join(OUT, "scaling.csv"), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)

    eps, traces = [], {}
    t0 = time.time()
    for wseed in worlds(a.worlds):
        for alg in ("adaptive", "incremental"):
            for st in STRATEGIES:
                ep = run_episode(a.parts, 0, wseed, st, alg)
                eps.append(summary(ep))
                traces[f"{wseed}-{alg}-{st}"] = {"trace": ep.trace, "log": ep.log}
        print(f"world {wseed} done ({time.time() - t0:.0f}s)", flush=True)
    with open(os.path.join(OUT, "episodes.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(eps[0]))
        w.writeheader()
        w.writerows(eps)
    with open(os.path.join(OUT, "traces.json"), "w") as f:
        json.dump(traces, f)


if __name__ == "__main__":
    sys.exit(main())
