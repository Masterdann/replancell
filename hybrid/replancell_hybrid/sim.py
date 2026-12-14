"""Running the oven while its model drifts, and replanning between batches.

The supervisor executes the plan batch by batch. Before each batch it learns
what changed since the last one (a reference probe measures the bias, ramps
measure the heating rate, the controller reports a lower t_max, orders
arrive) and decides whether to replan, and how.

A part is scrapped when its actual temperature leaves its window or when it
is taken out before its true soak time: the controller holds each batch for
the soak it predicts from its *belief* about the oven, so a wrong belief means
under-treated parts.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Dict, List

import numpy as np

from .oven import AMBIENT, HANDLING, OvenModel, PartSpec, make_oven_problem
from .planner import Batch, Memory, plan

STRATEGIES = ("none", "scratch", "reuse", "repair")
DRIFTS = ("bias", "heat", "tmax", "rush")


@dataclass
class Drift:
    time: float
    kind: str
    value: object


@dataclass
class World:
    seed: int
    drifts: List[Drift]


def make_world(seed: int, horizon: float, n_parts: int) -> World:
    """Each kind of drift happens with probability 1/2 (at least one), at a
    time in the first 70 % of the nominal schedule."""
    rng = np.random.default_rng([seed, 1337])
    kinds = [k for k in DRIFTS if rng.random() < 0.5] or [DRIFTS[int(rng.integers(4))]]
    out = []
    for k in kinds:
        t = float(rng.uniform(0.1, 0.7) * horizon)
        if k == "bias":
            v = float(rng.choice([-1, 1]) * rng.uniform(8.0, 20.0))
        elif k == "heat":
            v = float(rng.uniform(0.4, 0.7))
        elif k == "tmax":
            v = float(rng.uniform(250.0, 275.0))
        else:
            lo = float(rng.uniform(160.0, 240.0))
            v = PartSpec(f"p{n_parts + 1}", round(lo, 1), round(lo + float(rng.uniform(25, 60)), 1),
                         round(float(rng.uniform(30, 60)), 1), round(float(rng.uniform(30, 50)), 1))
        out.append(Drift(round(t, 1), k, v))
    return World(seed, sorted(out, key=lambda d: d.time))


def apply(model: OvenModel, parts: Dict[str, PartSpec], d: Drift) -> OvenModel:
    if d.kind == "bias":
        return replace(model, bias=d.value)
    if d.kind == "heat":
        return replace(model, heat=model.heat * d.value)
    if d.kind == "tmax":
        return replace(model, t_max=d.value)
    parts[d.value.name] = d.value          # a rush order: a new part to treat
    return model


@dataclass
class Episode:
    world: int
    strategy: str
    algorithm: str
    n_parts: int
    good: int = 0
    scrapped: int = 0
    missed: int = 0                 # never treated (ignored order, infeasible)
    makespan: float = 0.0
    planned: float = 0.0            # the initial plan's predicted makespan
    replans: int = 0
    repaired: int = 0               # replans the skeleton repair solved
    samples: int = 0                # stream samples over all replans
    wall: float = 0.0               # planning seconds over all replans
    changed: float = 0.0            # batches regrouped by replans (stability)
    initial_samples: int = 0
    initial_wall: float = 0.0
    drifts: str = ""
    log: List[dict] = field(default_factory=list)
    trace: List[dict] = field(default_factory=list)   # one entry per batch


def run_episode(n_parts: int, problem_seed: int, world_seed: int, strategy: str,
                algorithm: str = "adaptive", max_time: float = 120.0) -> Episode:
    prob = make_oven_problem(n_parts, problem_seed)
    parts = dict(prob.parts)
    truth = belief = prob.model
    memory = Memory()
    initial = plan(parts, belief, list(parts), AMBIENT, "scratch", memory,
                   algorithm=algorithm, max_time=max_time)
    world = make_world(world_seed, initial.cost, n_parts)
    ep = Episode(world_seed, strategy, algorithm, n_parts, planned=initial.cost,
                 initial_samples=initial.samples, initial_wall=initial.wall,
                 drifts=",".join(d.kind for d in world.drifts))
    todo: List[Batch] = list(initial.batches)
    pending = set(parts)
    known = 0                       # drifts the supervisor has learned
    applied = 0                     # drifts in the true model so far
    now, temp = 0.0, AMBIENT        # temp: the set-point the oven holds
    belief_parts = dict(parts)

    def advance_truth(t):
        nonlocal truth, applied
        while applied < len(world.drifts) and world.drifts[applied].time <= t:
            truth = apply(truth, parts, world.drifts[applied])
            applied += 1

    while True:
        # Decision epoch: learn the drifts that happened so far.
        advance_truth(now)
        news = world.drifts[known:applied]
        if news:
            for d in news:
                if d.kind == "rush":
                    pending.add(d.value.name)        # ordered, whether or not planned
                if strategy != "none":               # "none" runs the plan open-loop
                    belief = apply(belief, belief_parts, d)
            known = applied
            if strategy != "none":
                feasible = sorted(p for p in pending if belief.window(belief_parts[p]))
                mode = "scratch" if strategy == "scratch" else strategy
                res = plan(belief_parts, belief, feasible, temp, mode, memory, previous=todo,
                           algorithm=algorithm, max_time=max_time, salt=ep.replans + 1)
                ep.replans += 1
                ep.repaired += res.mode == "repair"
                ep.samples += res.samples
                ep.wall += res.wall
                old = {b.parts for b in todo}
                if res.solved:
                    ep.changed += sum(b.parts not in old for b in res.batches)
                    todo = res.batches
                ep.log.append({"t": round(now, 1), "news": [d.kind for d in news],
                               "mode": res.mode, "solved": res.solved,
                               "cost": round(res.cost, 1), "samples": res.samples,
                               "wall": round(res.wall, 3)})
        if not todo:
            break
        b = todo.pop(0)
        if any(p not in pending for p in b.parts):
            continue
        # Ramp with the true rates; the oven stops at its true t_max.
        t_ramp, from_actual = now, truth.actual(temp)
        now += truth.ramp(temp, b.setpoint)
        temp = b.setpoint
        advance_truth(now)
        actual = truth.actual(b.setpoint)
        hold = belief.batch_time([belief_parts[p] for p in b.parts], b.setpoint) - HANDLING
        ok = []
        for p in b.parts:
            spec = parts[p]
            ok.append(bool(spec.ok(actual) and hold >= spec.soak(actual) - 1e-6))
            ep.good += ok[-1]
            ep.scrapped += not ok[-1]
            pending.discard(p)
        ep.trace.append({"ramp": round(t_ramp, 2), "start": round(now, 2),
                         "end": round(now + hold + HANDLING, 2), "from": round(from_actual, 1),
                         "setpoint": b.setpoint, "actual": round(actual, 1),
                         "parts": list(b.parts), "ok": ok,
                         "windows": [[parts[p].lo, parts[p].hi] for p in b.parts]})
        now += hold + HANDLING
    ep.missed = len(pending)
    ep.makespan = round(now, 2)
    return ep


def summary(ep: Episode) -> dict:
    d = asdict(ep)
    d.pop("log")
    d.pop("trace")
    return d
