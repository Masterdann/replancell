"""Problem generator for the ReplanCell manufacturing cell."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List

import numpy as np

from .pddl import Domain, Problem, load_domain

DOMAIN_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "pddl", "domain.pddl")

LOCATIONS = ["buffer", "cnc-st", "oven-st", "storage"]
# Symmetric travel times between locations (seconds).
TRAVEL = {
    ("buffer", "cnc-st"): 3, ("cnc-st", "oven-st"): 3, ("oven-st", "storage"): 3,
    ("buffer", "oven-st"): 5, ("cnc-st", "storage"): 5, ("buffer", "storage"): 6,
}
# Predicates that no action changes but the world can (breakdowns).
DYNAMIC = ("machine-up",)


@dataclass
class CellConfig:
    n_parts: int = 4
    n_agvs: int = 2
    n_cnc: int = 2
    n_ovens: int = 1
    handle_time: float = 2.0
    cnc_time: tuple = (6.0, 12.0)    # uniform range, per part and machine
    oven_time: tuple = (8.0, 14.0)
    seed: int = 0


def load_cell_domain() -> Domain:
    return load_domain(DOMAIN_PATH)


def make_problem(cfg: CellConfig) -> Problem:
    rng = np.random.default_rng(cfg.seed)
    parts = [f"p{i + 1}" for i in range(cfg.n_parts)]
    agvs = [f"agv{i + 1}" for i in range(cfg.n_agvs)]
    cncs = [f"cnc{i + 1}" for i in range(cfg.n_cnc)]
    ovens = [f"oven{i + 1}" for i in range(cfg.n_ovens)]
    arms = ["arm-cnc", "arm-oven"]

    objects: Dict[str, str] = {}
    objects.update({p: "part" for p in parts})
    objects.update({v: "agv" for v in agvs})
    objects.update({m: "machine" for m in cncs + ovens})
    objects.update({a: "arm" for a in arms})
    objects.update({l: "location" for l in LOCATIONS})

    init = set()
    fluents = {}
    for (a, b), d in TRAVEL.items():
        for x, y in ((a, b), (b, a)):
            init.add(("link", x, y))
            fluents[("travel-time", x, y)] = float(d)
    for v in agvs:
        init.add(("agv-at", v, "storage"))
        init.add(("agv-empty", v))
    init.add(("arm-at", "arm-cnc", "cnc-st"))
    init.add(("arm-at", "arm-oven", "oven-st"))
    for a in arms:
        init.add(("arm-free", a))
        fluents[("handle-time", a)] = cfg.handle_time
    init.add(("is-storage", "storage"))
    for m in cncs:
        init |= {("machine-at", m, "cnc-st"), ("is-cnc", m)}
    for m in ovens:
        init |= {("machine-at", m, "oven-st"), ("is-oven", m)}
    for m in cncs + ovens:
        init |= {("machine-free", m), ("machine-idle", m), ("machine-up", m)}
    for p in parts:
        init |= {("part-at", p, "buffer"), ("raw", p)}
        for m in cncs:
            fluents[("process-time", m, p)] = round(float(rng.uniform(*cfg.cnc_time)), 1)
        for m in ovens:
            fluents[("process-time", m, p)] = round(float(rng.uniform(*cfg.oven_time)), 1)

    goal: List = []
    for p in parts:
        goal.append(("stored", p))
    return Problem(f"cell-{cfg.n_parts}p-s{cfg.seed}", "replancell", objects, init,
                   fluents, goal)
