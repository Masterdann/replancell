"""Forward-chaining temporal planner (decision-epoch search).

The search state holds the set of true facts, the current time, the actions
that are still executing (with their end times) and the next pending timed
initial literal. Two kinds of successors exist:

  * start(a): start a durative action now, if its at-start and over-all
    conditions hold and it does not break the invariants of running actions;
  * advance: jump to the next event (an action end or a timed literal),
    apply its effects and check at-end conditions and invariants.

This is the same state model used by decision-epoch planners such as
Temporal Fast Downward and SAPA. The search is greedy best-first on the FF
heuristic computed on a time-relaxed version of the task, with ties broken by
the current time so that actions are packed in parallel. Starting actions in
canonical (index) order within one epoch removes permutation symmetries.
"""
from __future__ import annotations

import heapq
import itertools
import time as _time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .grounding import GroundAction, Task

EPS = 1e-6


@dataclass
class PlanStep:
    start: float
    action: GroundAction
    duration: float

    @property
    def end(self) -> float:
        return self.start + self.duration

    def __str__(self) -> str:
        return f"{self.start:8.3f}: {self.action.name} [{self.duration:.3f}]"


@dataclass
class PlanResult:
    plan: Optional[List[PlanStep]]
    makespan: float
    expanded: int
    generated: int
    seconds: float
    status: str               # "solved", "unsolvable", "limit"


def _bits(mask: int) -> List[int]:
    out = []
    i = 0
    while mask:
        if mask & 1:
            out.append(i)
        mask >>= 1
        i += 1
    return out


class FFHeuristic:
    """FF heuristic on the time-relaxed, delete-relaxed task."""

    def __init__(self, task: Task):
        self.task = task
        self.n = len(task.facts)
        self.pre: List[List[int]] = []
        self.add: List[List[int]] = []
        for a in task.actions:
            pre = a.pre_s | a.pre_a | (a.pre_e & ~a.add_s)
            self.pre.append(_bits(pre))
            self.add.append(_bits(a.add_s | a.add_e))
        self.goal = _bits(task.goal)
        # Actions indexed by precondition fact, for an event-driven fixpoint.
        self.by_pre: List[List[int]] = [[] for _ in range(self.n)]
        self.no_pre: List[int] = []
        for i, pre in enumerate(self.pre):
            if not pre:
                self.no_pre.append(i)
            for f in pre:
                self.by_pre[f].append(i)

    def __call__(self, state: int) -> float:
        return self.evaluate(state)[0]

    def evaluate(self, state: int):
        """Return (h_FF, set of actions in the relaxed plan)."""
        INF = float("inf")
        cost = [INF] * self.n
        supporter = [-1] * self.n
        frontier = []
        for f in _bits(state):
            cost[f] = 0
            frontier.append(f)
        missing = [len(p) for p in self.pre]
        act_cost = [0.0] * len(self.pre)
        queue = list(self.no_pre)
        # Unit-cost h_max-style layering (generalized Dijkstra with h_add costs).
        heap: List[Tuple[float, int]] = [(0.0, f) for f in frontier]
        heapq.heapify(heap)
        done = [False] * self.n
        for a in queue:
            for g in self.add[a]:
                if 1.0 < cost[g]:
                    cost[g] = 1.0
                    supporter[g] = a
                    heapq.heappush(heap, (1.0, g))
        while heap:
            c, f = heapq.heappop(heap)
            if done[f] or c > cost[f]:
                continue
            done[f] = True
            for a in self.by_pre[f]:
                missing[a] -= 1
                act_cost[a] += c
                if missing[a] == 0:
                    ca = act_cost[a] + 1.0
                    for g in self.add[a]:
                        if ca < cost[g]:
                            cost[g] = ca
                            supporter[g] = a
                            heapq.heappush(heap, (ca, g))
        # Relaxed plan extraction.
        if any(cost[g] == INF for g in self.goal):
            return INF, set()
        used = set()
        stack = [g for g in self.goal if cost[g] > 0]
        seen = set()
        while stack:
            f = stack.pop()
            if f in seen:
                continue
            seen.add(f)
            a = supporter[f]
            if a < 0 or a in used:
                continue
            used.add(a)
            for p in self.pre[a]:
                if cost[p] > 0 and p not in seen:
                    stack.append(p)
        return float(len(used)), used


class TemporalPlanner:
    def __init__(self, task: Task, max_expansions: int = 200_000,
                 time_limit: float = 30.0, weight_time: float = 0.1,
                 penalty: float = 100.0):
        self.task = task
        self.h = FFHeuristic(task)
        self.max_expansions = max_expansions
        self.time_limit = time_limit
        self.weight_time = weight_time
        self.penalty = penalty

    # -- state helpers ---------------------------------------------------- #
    def _relaxed_state(self, facts: int, running: Tuple, til_i: int) -> int:
        acts = self.task.actions
        s = facts
        for _, ai in running:
            s |= acts[ai].add_e
        for _, add, _ in self.task.tils[til_i:]:
            s |= add
        return s

    def _advance(self, facts: int, t: float, running: Tuple, til_i: int):
        """Jump to the next event; return the new state or None if invalid."""
        acts = self.task.actions
        tils = self.task.tils
        t_next = float("inf")
        if running:
            t_next = running[0][0]
        if til_i < len(tils):
            t_next = min(t_next, tils[til_i][0])
        if t_next == float("inf"):
            return None
        still = []
        for end, ai in running:
            if end <= t_next + EPS:
                a = acts[ai]
                if facts & a.pre_e != a.pre_e:
                    return None
                facts = (facts & ~a.del_e) | a.add_e
            else:
                still.append((end, ai))
        while til_i < len(tils) and tils[til_i][0] <= t_next + EPS:
            _, add, dele = tils[til_i]
            facts = (facts & ~dele) | add
            til_i += 1
        for _, ai in still:
            a = acts[ai]
            if facts & a.pre_a != a.pre_a:
                return None
        return facts, t_next, tuple(still), til_i

    # -- search ------------------------------------------------------------ #
    def solve(self, init: Optional[int] = None) -> PlanResult:
        task = self.task
        acts = task.actions
        goal = task.goal
        t0 = _time.perf_counter()
        facts0 = task.init if init is None else init
        start_state = (facts0, 0.0, (), 0, -1)
        counter = itertools.count()
        h0, rp0 = self.h.evaluate(self._relaxed_state(facts0, (), 0))
        if h0 == float("inf"):
            return PlanResult(None, 0.0, 0, 0, _time.perf_counter() - t0, "unsolvable")
        # parent links: node id -> (parent id, started action or None, time)
        parents: Dict[int, Tuple[Optional[int], Optional[int], float]] = {}
        best_t: Dict[Tuple, float] = {}
        expanded = generated = 0

        def key(facts, t, running, til_i):
            return (facts, til_i, tuple((round(e - t, 6), ai) for e, ai in running))

        node_id = itertools.count()
        root = next(node_id)
        parents[root] = (None, None, 0.0)
        helpful_of: Dict[int, set] = {root: rp0}
        open_list = [(h0, 0.0, next(counter), start_state, root)]
        best_t[key(facts0, 0.0, (), 0)] = 0.0

        while open_list:
            if expanded >= self.max_expansions or _time.perf_counter() - t0 > self.time_limit:
                return PlanResult(None, 0.0, expanded, generated,
                                  _time.perf_counter() - t0, "limit")
            _, _, _, state, nid = heapq.heappop(open_list)
            facts, t, running, til_i, last = state
            expanded += 1
            if facts & goal == goal and not running:
                plan = self._extract(nid, parents)
                return PlanResult(plan, t, expanded, generated,
                                  _time.perf_counter() - t0, "solved")

            succs = []
            running_ids = {ai for _, ai in running}
            # Start actions.
            for a in acts:
                if a.idx in running_ids:
                    continue
                if facts & a.pre_s != a.pre_s:
                    continue
                new = (facts & ~a.del_s) | a.add_s
                if new & a.pre_a != a.pre_a:
                    continue
                if any(new & acts[ai].pre_a != acts[ai].pre_a for _, ai in running):
                    continue
                if a.duration <= EPS:
                    # Instantaneous: apply end effects at once.
                    if new & a.pre_e != a.pre_e:
                        continue
                    new = (new & ~a.del_e) | a.add_e
                    nr = running
                else:
                    nr = tuple(sorted(running + ((t + a.duration, a.idx),)))
                succs.append(((new, t, nr, til_i, a.idx), a.idx))
            # Advance time.
            if running or til_i < len(task.tils):
                adv = self._advance(facts, t, running, til_i)
                if adv is not None:
                    nf, nt, nr, ntil = adv
                    succs.append(((nf, nt, nr, ntil, -1), None))

            helpful = helpful_of.pop(nid, set())
            for st, started in succs:
                f2, t2, r2, til2, _ = st
                k = key(f2, t2, r2, til2)
                if k in best_t and best_t[k] <= t2 + EPS:
                    continue
                best_t[k] = t2
                h2, rp = self.h.evaluate(self._relaxed_state(f2, r2, til2))
                if h2 == float("inf"):
                    continue
                generated += 1
                cid = next(node_id)
                parents[cid] = (nid, started, t2)
                helpful_of[cid] = rp
                # Preferred successors: advancing time, or starting an action
                # that belongs to the parent's relaxed plan (FF helpful actions).
                # Other successors stay in the queue as a completeness fallback.
                penalty = 0.0 if started is None or started in helpful else self.penalty
                prio = h2 + self.weight_time * t2 + penalty
                heapq.heappush(open_list, (prio, -len(r2), next(counter), st, cid))

        return PlanResult(None, 0.0, expanded, generated, _time.perf_counter() - t0,
                          "unsolvable")

    def _extract(self, nid: int, parents) -> List[PlanStep]:
        steps: List[PlanStep] = []
        while nid is not None:
            parent, started, t = parents[nid]
            if started is not None:
                a = self.task.actions[started]
                steps.append(PlanStep(t, a, a.duration))
            nid = parent
        steps.reverse()
        return steps


def plan(task: Task, **kw) -> PlanResult:
    return TemporalPlanner(task, **kw).solve()
