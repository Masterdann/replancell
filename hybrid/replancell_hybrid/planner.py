"""Planning the oven with PDDLStream, from scratch or reusing earlier work.

Three ways to (re)plan from a state:

scratch  A fresh PDDLStream problem: every set-point is sampled again.
reuse    Set-points sampled by earlier calls are re-checked against the
         current oven model; those still admissible enter the problem as
         certified facts, so the planner need not sample them again. Only the
         certificates that the drift invalidated are lost.
repair   Keep the discrete skeleton of the previous plan (which parts share a
         batch, and the order of batches) as a PlanConstraints skeleton, and
         let PDDLStream choose only the set-points. Falls back to reuse when
         the skeleton has no solution (a window closed, a part arrived).
"""
from __future__ import annotations

import contextlib
import io
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

import numpy as np

from pddlstream.algorithms.constraints import PlanConstraints, WILD
from pddlstream.algorithms.meta import solve
from pddlstream.language.constants import And, PDDLProblem
from pddlstream.language.function import FunctionInfo
from pddlstream.language.generator import from_gen_fn
from pddlstream.language.object import SharedOptValue, UniqueOptValue
from pddlstream.utils import read

from .oven import OvenModel, PartSpec, hottest_first, overlap, r1, seed_for

HERE = os.path.dirname(os.path.abspath(__file__))
DOMAIN = read(os.path.join(HERE, "pddl", "domain.pddl"))
STREAMS = read(os.path.join(HERE, "pddl", "stream.pddl"))
MODES = ("scratch", "reuse", "repair")


@dataclass(frozen=True)
class Batch:
    parts: Tuple[str, ...]
    setpoint: float


@dataclass
class PlanResult:
    batches: List[Batch]
    cost: float                 # predicted time to finish, minutes
    wall: float                 # planning time, seconds
    samples: int                # set-points the streams produced in this call
    solved: bool
    mode: str                   # the mode that produced the plan
    reused: int = 0             # certificates carried into the problem


@dataclass
class Memory:
    """Set-points sampled so far, per stream input: the certificates a later
    call can re-check and reuse."""
    single: Dict[str, Set[float]] = field(default_factory=dict)
    common: Dict[Tuple[str, str], Set[float]] = field(default_factory=dict)

    def certified(self, parts: Dict[str, PartSpec], model: OvenModel,
                  pending: List[str]) -> List[Tuple[str, float]]:
        out = set()
        for p in pending:
            for t in self.single.get(p, ()):
                if model.admissible(parts[p], t):
                    out.add((p, t))
        for (p, q), ts in self.common.items():
            if p in pending and q in pending:
                for t in ts:
                    if model.admissible(parts[p], t) and model.admissible(parts[q], t):
                        out |= {(p, t), (q, t)}
        return sorted(out)


def plan_cost(batches: List[Batch], parts: Dict[str, PartSpec], model: OvenModel,
              start_temp: float) -> float:
    t, temp = 0.0, start_temp
    for b in batches:
        t += model.ramp(temp, b.setpoint) + model.batch_time([parts[p] for p in b.parts],
                                                             b.setpoint)
        temp = b.setpoint
    return t


def skeleton_of(batches: List[Batch]):
    """The discrete structure of a plan, with every set-point a free parameter.
    Consecutive batches that shared a set-point share a parameter."""
    sk, prev, k = [], None, -1
    for b in batches:
        if prev is None or b.setpoint != prev:
            k += 1
            sk.append(("set-temp", [WILD if k == 0 else f"?t{k - 1}", f"?t{k}"]))
        name = "treat" if len(b.parts) == 1 else "treat2"
        sk.append((name, [*b.parts, f"?t{k}"]))
        prev = b.setpoint
    return sk


def make_problem(parts: Dict[str, PartSpec], model: OvenModel, pending: List[str],
                 start_temp: float, reused: List[Tuple[str, float]], memory: Memory,
                 counter: Dict[str, int], salt: int = 0):
    pending = sorted(pending)
    init = [("Temp", start_temp), ("OvenAt", start_temp)]
    for p in pending:
        init += [("Part", p), ("Pending", p)]
    for i, p in enumerate(pending):
        for q in pending[i + 1:]:
            if overlap(model, parts[p], parts[q]):
                init.append(("Pair", p, q))
    for p, t in reused:
        init += [("Temp", t), ("Admissible", p, t)]

    def sample_temp(p):
        w = model.window(parts[p])
        if w is None:
            return
        rng = np.random.default_rng(seed_for("single", p, salt))
        for t in hottest_first(*w, rng):
            memory.single.setdefault(p, set()).add(t)
            counter["n"] += 1
            yield (t,)

    def sample_common(p, q):
        w = overlap(model, parts[p], parts[q])
        if w is None:
            return
        rng = np.random.default_rng(seed_for("common", p, q, salt))
        for t in hottest_first(*w, rng):
            memory.common.setdefault((p, q), set()).add(t)
            counter["n"] += 1
            yield (t,)

    stream_map = {
        "sample-temp": from_gen_fn(sample_temp),
        "sample-common": from_gen_fn(sample_common),
        "RampTime": lambda t1, t2: model.ramp(t1, t2),
        "Soak": lambda p, t: model.batch_time([parts[p]], t),
        "Soak2": lambda p, q, t: model.batch_time([parts[p], parts[q]], t),
    }
    goal = And(*[("Done", p) for p in pending])
    return PDDLProblem(DOMAIN, {}, STREAMS, stream_map, init, goal)


def bounds(parts: Dict[str, PartSpec], model: OvenModel):
    """Optimistic lower bounds for the cost functions, for set-points not
    sampled yet. Without them the lazy algorithm sees every unknown ramp and
    soak as free, and picks the discrete structure on wrong costs. A value the
    streams have not produced yet still tells which stream will produce it,
    hence the window it will lie in; the bounds are tight at its hot end
    (soak falls with temperature) and at its nearest edge (ramps)."""
    def window(v):
        if isinstance(v, float):
            return (v, v)
        if isinstance(v, UniqueOptValue):
            name, ins = v.instance.external.name, v.instance.get_input_values()
        elif isinstance(v, SharedOptValue):
            name, ins = v.stream, v.values
        else:
            return None
        if name == "sample-temp" and len(ins) == 1:
            return model.window(parts[ins[0]])
        if name == "sample-common" and len(ins) == 2:
            return overlap(model, parts[ins[0]], parts[ins[1]])
        return None          # shared optimistic values may not keep their inputs

    def ramp(t1, t2):
        w1, w2 = window(t1), window(t2)
        if w1 is None or w2 is None:
            return 0.0
        if w2[0] > w1[1]:
            return (w2[0] - w1[1]) / model.heat
        if w1[0] > w2[1]:
            return (w1[0] - w2[1]) / model.cool
        return 0.0

    def soak(t, *ps):
        w = window(t)
        hot = w[1] if w else max(model.window(parts[p])[1] for p in ps)
        return model.batch_time([parts[p] for p in ps], hot)

    return {"RampTime": FunctionInfo(opt_fn=ramp),
            "Soak": FunctionInfo(opt_fn=lambda p, t: soak(t, p)),
            "Soak2": FunctionInfo(opt_fn=lambda p, q, t: soak(t, p, q))}


def to_batches(plan) -> List[Batch]:
    out = []
    for action in plan:
        name, args = action.name, action.args
        if name == "treat":
            out.append(Batch((args[0],), r1(float(args[1]))))
        elif name == "treat2":
            out.append(Batch((args[0], args[1]), r1(float(args[2]))))
    return out


def _solve(problem, constraints, algorithm, max_time, planner, info):
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        sol = solve(problem, algorithm=algorithm, constraints=constraints, stream_info=info,
                    unit_costs=False, success_cost=float("inf"), max_time=max_time,
                    planner=planner, verbose=False, max_planner_time=max_time)
    return sol


def plan(parts: Dict[str, PartSpec], model: OvenModel, pending: List[str],
         start_temp: float, mode: str = "scratch", memory: Optional[Memory] = None,
         previous: Optional[List[Batch]] = None, algorithm: str = "adaptive",
         planner: str = "max-astar", max_time: float = 60.0, salt: int = 0,
         informed: bool = True) -> PlanResult:
    """Plan the treatment of `pending` parts, the oven now holding `start_temp`."""
    assert mode in MODES
    memory = memory if memory is not None else Memory()
    if not pending:
        return PlanResult([], 0.0, 0.0, 0, True, mode)
    t0 = time.perf_counter()
    # Every mode records what it samples; only reuse and repair read it back.
    reused = memory.certified(parts, model, pending) if mode in ("reuse", "repair") else []
    counter = {"n": 0}
    info = bounds(parts, model) if informed else {}

    def result(sol, used_mode):
        wall = time.perf_counter() - t0
        if sol.plan is None:
            return PlanResult([], float("inf"), wall, counter["n"], False, used_mode, len(reused))
        batches = to_batches(sol.plan)
        return PlanResult(batches, plan_cost(batches, parts, model, start_temp), wall,
                          counter["n"], True, used_mode, len(reused))

    if mode == "repair" and previous:
        left = [b for b in previous if all(p in pending for p in b.parts)]
        covered = {p for b in left for p in b.parts}
        if left and covered == set(pending):
            problem = make_problem(parts, model, pending, start_temp, reused, memory,
                                   counter, salt)
            cons = PlanConstraints(skeletons=[skeleton_of(left)], exact=True)
            sol = _solve(problem, cons, algorithm, max_time, planner, info)
            if sol.plan is not None:
                return result(sol, "repair")
        mode = "reuse"            # the skeleton no longer fits: plan anew

    problem = make_problem(parts, model, pending, start_temp, reused, memory, counter, salt)
    return result(_solve(problem, PlanConstraints(), algorithm, max_time, planner, info), mode)
