#!/usr/bin/env python3
"""Run ReplanCell episodes on ROS 2 + PlanSys2, one launch per episode.

    python3 scripts/run_batch.py --worlds 0-7 --strategies no-replan,event,threshold-5,always

Each episode appends one JSON line to <out>/episodes.jsonl; the full launch log
goes to <out>/logs/. Episodes run one at a time: they share the ROS graph.
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parse_range(s):
    out = []
    for part in s.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worlds", default="0-7")
    ap.add_argument("--strategies", default="no-replan,event,threshold-5,always")
    ap.add_argument("--severity", default="high")
    ap.add_argument("--problem-seed", type=int, default=0)
    ap.add_argument("--time-scale", default="2.0")
    ap.add_argument("--nominal", action="store_true", help="also run one undisturbed episode")
    ap.add_argument("--out", default=os.path.join(HERE, "results"))
    ap.add_argument("--domain-id", default="61")
    args = ap.parse_args()
    os.makedirs(os.path.join(args.out, "logs"), exist_ok=True)
    jobs = []
    if args.nominal:
        jobs.append(("none", 0, "no-replan"))
    jobs += [(args.severity, w, s) for w in parse_range(args.worlds)
             for s in args.strategies.split(",")]
    env = dict(os.environ, ROS_DOMAIN_ID=args.domain_id)
    for i, (sev, w, strat) in enumerate(jobs, 1):
        tag = f"{sev}-w{w}-{strat}"
        t = time.time()
        with open(os.path.join(args.out, "logs", tag + ".log"), "w") as log:
            rc = subprocess.call(
                [os.path.join(HERE, "run.sh"), "ros2", "launch", "replancell_ros", "cell.launch.py",
                 f"severity:={sev}", f"world_seed:={w}", f"strategy:={strat}",
                 f"problem_seed:={args.problem_seed}", f"time_scale:={args.time_scale}",
                 f"output:={os.path.join(args.out, 'episodes.jsonl')}"],
                stdout=log, stderr=subprocess.STDOUT, env=env, timeout=1800)
        print(f"[{i}/{len(jobs)}] {tag}: rc={rc} {time.time() - t:.0f}s", flush=True)
        time.sleep(2)     # let the previous graph go away


if __name__ == "__main__":
    sys.exit(main())
