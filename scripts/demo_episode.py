"""Run one disturbed episode with two strategies and draw a Gantt chart.

    python scripts/demo_episode.py --world 1 --severity high
Writes results/gantt_demo.png, the initial PDDL problem and every replanning
problem (results/replan_problems/) so they can be inspected or fed to another
planner such as OPTIC.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from replancell.cell import CellConfig, load_cell_domain, make_problem  # noqa: E402
from replancell.controller import STRATEGIES, initial_plan, run_episode  # noqa: E402
from replancell.pddl import write_problem  # noqa: E402
from replancell.viz import gantt  # noqa: E402
from replancell.world import make_world  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--parts", type=int, default=4)
    ap.add_argument("--problem", type=int, default=0)
    ap.add_argument("--world", type=int, default=1)
    ap.add_argument("--severity", default="high")
    ap.add_argument("--strategies", nargs=2, default=["no-replan", "threshold-5"])
    ap.add_argument("--out", default="results")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    domain = load_cell_domain()
    problem = make_problem(CellConfig(n_parts=args.parts, seed=args.problem))
    with open(os.path.join(args.out, "problem_initial.pddl"), "w") as fh:
        fh.write(write_problem(problem))
    init = initial_plan(domain, problem)
    print(f"Initial plan: {len(init[0])} actions, predicted makespan {init[1]:.1f} s")

    machines = sorted(o for o, t in problem.objects.items() if t == "machine")
    parts = sorted(o for o, t in problem.objects.items() if t == "part")
    results = []
    for name in args.strategies:
        world = make_world(args.problem * 1000 + args.world, args.severity, init[1],
                           machines, parts)
        if not results:
            print("World events:")
            for e in world.events:
                print(f"  t={e.time:6.1f}  {e.kind:9s} {e.target}")
            for m, (t0, f) in world.slowdowns.items():
                print(f"  t={t0:6.1f}  slowdown  {m} x{f:.2f}")
        dump = os.path.join(args.out, "replan_problems", name) if name != "no-replan" else None
        res = run_episode(domain, problem, world, STRATEGIES[name], init_plan=init,
                          dump_dir=dump)
        results.append(res)
        print(f"\n[{name}] success={res.success} makespan={res.makespan:.1f} "
              f"(nominal {res.nominal_makespan:.1f})")
        for r in res.replans:
            print(f"  t={r.time:6.1f} {r.reason:10s} adopted={r.adopted!s:5s} "
                  f"latency={1000 * r.latency:6.0f} ms  predicted {r.old_ms:.1f} -> {r.new_ms:.1f}  "
                  f"plan distance {r.distance}")
    path = os.path.join(args.out, "gantt_demo.png")
    gantt(results, args.strategies, path)
    print(f"\nGantt chart -> {path}")


if __name__ == "__main__":
    main()
