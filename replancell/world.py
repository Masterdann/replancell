"""Disturbance model: one seeded realization of what goes wrong in the cell.

The realization depends only on (seed, severity), never on the strategy being
evaluated, so every strategy faces exactly the same world (common random
numbers). This is what makes paired comparisons across strategies valid.
"""
from __future__ import annotations

import zlib
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

import numpy as np

from .engine import WorldEvent
from .grounding import Task
from .planner import PlanStep

SEVERITIES: Dict[str, Dict[str, float]] = {
    #            duration noise, P(slowdown) per machine, E[#breakdowns], P(depletion)
    "none":   dict(sigma=0.00, p_slow=0.00, n_break=0.0, p_deplete=0.0),
    "low":    dict(sigma=0.05, p_slow=0.15, n_break=0.5, p_deplete=0.25),
    "medium": dict(sigma=0.10, p_slow=0.30, n_break=1.0, p_deplete=0.50),
    "high":   dict(sigma=0.20, p_slow=0.50, n_break=2.0, p_deplete=0.90),
}
PROCESS_SCHEMAS = ("cnc-process", "oven-treat")


@dataclass
class World:
    seed: int
    severity: str
    sigma: float
    slowdowns: Dict[str, Tuple[float, float]] = field(default_factory=dict)  # m -> (t0, factor)
    events: List[WorldEvent] = field(default_factory=list)
    _count: Dict[Tuple[str, ...], int] = field(default_factory=dict)

    def noise(self, key: Tuple[str, ...]) -> float:
        """Noise depends on the action and how many times it has run, not on
        when it runs, so strategies see the same draws for the same work."""
        n = self._count.get(key, 0)
        self._count[key] = n + 1
        if self.sigma <= 0:
            return 1.0
        h = zlib.crc32(("|".join(key) + f"|{n}|{self.seed}").encode())
        rng = np.random.default_rng(h)
        return float(np.exp(rng.normal(0.0, self.sigma)))

    def slowdown(self, machine: str, start: float) -> float:
        if machine in self.slowdowns:
            t0, factor = self.slowdowns[machine]
            if start >= t0:
                return factor
        return 1.0

    def true_duration(self, nominal_task: Task, step: PlanStep, start: float) -> float:
        a = step.action
        base = nominal_task.by_key[a.key].duration
        d = base * self.noise(a.key)
        if a.schema in PROCESS_SCHEMAS:
            d *= self.slowdown(a.args[0], start)
        return d


def make_world(seed: int, severity: str, horizon: float, machines: List[str],
               parts: List[str]) -> World:
    cfg = SEVERITIES[severity]
    rng = np.random.default_rng([seed, 7919])
    w = World(seed, severity, cfg["sigma"])
    for m in machines:
        if rng.random() < cfg["p_slow"]:
            w.slowdowns[m] = (float(rng.uniform(0, 0.6 * horizon)),
                              float(rng.uniform(1.3, 2.0)))
    n_break = int(rng.poisson(cfg["n_break"]))
    busy: Dict[str, List[Tuple[float, float]]] = {}
    for _ in range(n_break):
        m = machines[int(rng.integers(len(machines)))]
        t = float(rng.uniform(0.05 * horizon, 0.8 * horizon))
        repair = float(rng.uniform(10.0, 25.0))
        if any(a <= t + repair and t <= b for a, b in busy.get(m, [])):
            continue   # do not overlap two breakdowns of the same machine
        busy.setdefault(m, []).append((t, t + repair))
        w.events.append(WorldEvent(t, "breakdown", m, {"repair_at": t + repair}))
        w.events.append(WorldEvent(t + repair, "repair", m))
    if rng.random() < cfg["p_deplete"]:
        p = parts[int(rng.integers(len(parts)))]
        t = float(rng.uniform(0.0, 0.4 * horizon))
        delay = float(rng.uniform(15.0, 30.0))
        w.events.append(WorldEvent(t, "deplete", p, {"restock_at": t + delay}))
        w.events.append(WorldEvent(t + delay, "restock", p))
    w.events.sort(key=lambda e: e.time)
    return w
