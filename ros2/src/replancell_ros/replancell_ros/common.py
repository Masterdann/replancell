"""Shared setup for the ROS nodes: the same problem, world and initial plan the
discrete-event experiments of the core use, so ROS runs are comparable to them."""
from __future__ import annotations

import json
import os
from typing import List, Tuple

from replancell.cell import CellConfig, DOMAIN_PATH, DYNAMIC, load_cell_domain, make_problem
from replancell.controller import initial_plan
from replancell.grounding import Task, ground
from replancell.pddl import Domain, Problem
from replancell.world import World, make_world

CACHE_DIR = os.environ.get(
    "REPLANCELL_CACHE", os.path.join(os.path.expanduser("~"), ".cache", "replancell"))

Key = Tuple[str, ...]


def objects_of(problem: Problem, typ: str) -> List[str]:
    return sorted(o for o, t in problem.objects.items() if t == typ)


def setup(n_parts: int, problem_seed: int):
    """Domain, problem, grounded task and the (cached) initial plan."""
    domain: Domain = load_cell_domain()
    problem: Problem = make_problem(CellConfig(n_parts=n_parts, seed=problem_seed))
    base: Task = ground(domain, problem, DYNAMIC)
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, f"initial-{n_parts}p-s{problem_seed}.json")
    if os.path.exists(path):
        with open(path) as fh:
            d = json.load(fh)
        init = ([(t, tuple(k), dur) for t, k, dur in d["steps"]], d["makespan"], d["seconds"])
    else:
        init = initial_plan(domain, problem)
        with open(path, "w") as fh:
            json.dump({"steps": [(t, list(k), dur) for t, k, dur in init[0]],
                       "makespan": init[1], "seconds": init[2]}, fh)
    return domain, problem, base, init


def world_for(problem: Problem, problem_seed: int, world_seed: int, severity: str,
              nominal: float) -> World:
    """Same seeding as scripts/run_experiments.py."""
    return make_world(problem_seed * 1000 + world_seed, severity, nominal,
                      objects_of(problem, "machine"), objects_of(problem, "part"))


def key_of(action: str, args) -> Key:
    return (action, *args)


def parse_item(text: str) -> Key:
    """'(move agv1 storage buffer)' -> ('move', 'agv1', 'storage', 'buffer')."""
    return tuple(text.strip().strip("()").split())


__all__ = ["setup", "world_for", "key_of", "parse_item", "objects_of", "DOMAIN_PATH"]
