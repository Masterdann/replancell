"""Discrete-event execution engine.

One engine serves three purposes:
  * the "real" simulated factory (true durations, all world events);
  * prediction inside the controller (expected durations, known events only);
  * plan compression after planning (nominal durations, no disturbances).

Dispatch policy (similar in spirit to PlanSys2's dependency-driven executor):
a pending step starts as soon as (1) its at-start and over-all conditions hold,
(2) starting it does not break the invariants of running actions, and (3) it
does not interfere with any earlier pending step, i.e. it does not delete a
fact that an earlier, not-yet-started step needs. Rule (3) keeps the plan's
intended order for shared resources while letting independent steps run early.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from .grounding import GroundAction, Task
from .planner import EPS, PlanStep


@dataclass
class WorldEvent:
    time: float
    kind: str            # breakdown | repair | deplete | restock
    target: str          # machine or part name
    payload: Dict = field(default_factory=dict)


@dataclass
class Running:
    step: PlanStep
    start: float
    expected_end: float
    actual_end: float


@dataclass
class ExecRecord:
    action: GroundAction
    start: float
    end: float
    status: str          # done | aborted
    plan_id: int


@dataclass
class TickReport:
    time: float
    ended: List[Tuple[Running, str]] = field(default_factory=list)   # (run, done|aborted|failed)
    world: List[WorldEvent] = field(default_factory=list)
    started: List[Running] = field(default_factory=list)


DurationFn = Callable[[PlanStep, float], float]


class Engine:
    def __init__(self, task: Task, facts: int, now: float, steps: List[PlanStep],
                 events: List[WorldEvent], duration_fn: DurationFn,
                 expected_fn: Optional[DurationFn] = None,
                 running: Optional[List[Running]] = None):
        self.task = task
        self.facts = facts
        self.now = now
        self.pending: List[PlanStep] = list(steps)
        self.events = sorted(events, key=lambda e: e.time)
        self.duration_fn = duration_fn
        self.expected_fn = expected_fn or (lambda s, t: s.duration)
        self.running: List[Running] = list(running or [])
        self.log: List[ExecRecord] = []
        self.depleted: set = set()     # parts removed from the buffer by depletion
        self.plan_id = 0

    # ------------------------------------------------------------------ #
    def clone(self) -> "Engine":
        e = copy.copy(self)
        e.pending = list(self.pending)
        e.events = list(self.events)
        e.running = [copy.copy(r) for r in self.running]
        e.log = []
        e.depleted = set(self.depleted)
        return e

    def fact(self, *atom: str) -> int:
        idx = self.task.fact_index.get(tuple(atom))
        return 0 if idx is None else 1 << idx

    def done(self) -> bool:
        return not self.pending and not self.running

    def goal_reached(self) -> bool:
        return self.facts & self.task.goal == self.task.goal

    def next_time(self) -> float:
        t = float("inf")
        if self.running:
            t = min(r.actual_end for r in self.running)
        if self.events:
            t = min(t, self.events[0].time)
        return t

    # ------------------------------------------------------------------ #
    def _apply_world(self, ev: WorldEvent) -> None:
        if ev.kind == "breakdown":
            self.facts &= ~self.fact("machine-up", ev.target)
        elif ev.kind == "repair":
            self.facts |= self.fact("machine-up", ev.target)
        elif ev.kind == "deplete":
            f = self.fact("part-at", ev.target, "buffer")
            if self.facts & f:
                self.facts &= ~f
                self.depleted.add(ev.target)
        elif ev.kind == "restock":
            if ev.target in self.depleted:
                self.facts |= self.fact("part-at", ev.target, "buffer")
                self.depleted.discard(ev.target)

    def _rollback(self, r: Running) -> None:
        """Abort a running action: undo its at-start effects."""
        a = r.step.action
        self.facts = (self.facts & ~a.add_s) | a.del_s

    def _can_start(self, a: GroundAction, earlier: List[PlanStep]) -> bool:
        f = self.facts
        if f & a.pre_s != a.pre_s:
            return False
        new = (f & ~a.del_s) | a.add_s
        if new & a.pre_a != a.pre_a:
            return False
        for r in self.running:
            ra = r.step.action
            if ra is a:
                return False
            if new & ra.pre_a != ra.pre_a:
                return False
        for s in earlier:
            if a.del_s & (s.action.pre_s | s.action.pre_a):
                return False
        return True

    def dispatch(self, report: Optional[TickReport] = None) -> None:
        progress = True
        while progress:
            progress = False
            earlier: List[PlanStep] = []
            for i, s in enumerate(self.pending):
                if self._can_start(s.action, earlier):
                    a = s.action
                    self.facts = (self.facts & ~a.del_s) | a.add_s
                    exp = self.expected_fn(s, self.now)
                    act = self.duration_fn(s, self.now)
                    r = Running(s, self.now, self.now + exp, self.now + act)
                    self.running.append(r)
                    del self.pending[i]
                    if report is not None:
                        report.started.append(r)
                    progress = True
                    break
                earlier.append(s)

    def tick(self) -> Optional[TickReport]:
        """Advance to the next event time and process it. None if nothing can happen."""
        t = self.next_time()
        if t == float("inf"):
            return None
        self.now = max(self.now, t)
        rep = TickReport(self.now)
        # 1) action ends
        ending = [r for r in self.running if r.actual_end <= self.now + EPS]
        self.running = [r for r in self.running if r.actual_end > self.now + EPS]
        for r in ending:
            a = r.step.action
            if self.facts & a.pre_e != a.pre_e:
                self._rollback(r)
                self.log.append(ExecRecord(a, r.start, self.now, "failed", self.plan_id))
                rep.ended.append((r, "failed"))
                continue
            self.facts = (self.facts & ~a.del_e) | a.add_e
            self.log.append(ExecRecord(a, r.start, self.now, "done", self.plan_id))
            rep.ended.append((r, "done"))
        # 2) world events
        while self.events and self.events[0].time <= self.now + EPS:
            ev = self.events.pop(0)
            self._apply_world(ev)
            rep.world.append(ev)
        # 3) invariants of running actions (e.g. machine broke while processing)
        still = []
        for r in self.running:
            a = r.step.action
            if self.facts & a.pre_a != a.pre_a:
                self._rollback(r)
                self.log.append(ExecRecord(a, r.start, self.now, "aborted", self.plan_id))
                rep.ended.append((r, "aborted"))
                # Retry later: the aborted step goes back to the front of the queue.
                self.pending.insert(0, r.step)
            else:
                still.append(r)
        self.running = still
        # 4) start whatever is ready
        self.dispatch(rep)
        return rep

    def run(self, horizon: float = 1e9) -> Tuple[bool, float]:
        """Run to completion. Returns (success, makespan)."""
        self.dispatch()
        while not self.done():
            if self.next_time() > horizon:
                break
            if self.tick() is None:
                break
        ok = self.done() and self.goal_reached()
        return ok, self.now


# ---------------------------------------------------------------------- #
# Plan post-processing
# ---------------------------------------------------------------------- #
def _sequential_valid(task: Task, facts: int, steps: List[PlanStep], tils_mask: int) -> bool:
    """Atomic, start-ordered check used by action elimination."""
    s = facts | tils_mask
    for st in steps:
        a = st.action
        if s & a.pre_s != a.pre_s:
            return False
        s = (s & ~a.del_s) | a.add_s
        if s & (a.pre_a | a.pre_e) != (a.pre_a | a.pre_e):
            return False
        s = (s & ~a.del_e) | a.add_e
    return s & task.goal == task.goal


def eliminate_redundant(task: Task, facts: int, steps: List[PlanStep],
                        tils_mask: int = 0) -> List[PlanStep]:
    """Greedy action elimination (Nakhost & Mueller style): drop a step, and
    every later step that becomes inapplicable, if the goal is still reached."""
    steps = list(steps)
    i = 0
    while i < len(steps):
        trial = steps[:i]
        s = facts | tils_mask
        for st in trial:
            a = st.action
            s = (s & ~a.del_s) | a.add_s
            s = (s & ~a.del_e) | a.add_e
        for st in steps[i + 1:]:
            a = st.action
            if s & a.pre_s == a.pre_s and (((s & ~a.del_s) | a.add_s) & (a.pre_a | a.pre_e)) \
                    == (a.pre_a | a.pre_e):
                trial.append(st)
                s = (s & ~a.del_s) | a.add_s
                s = (s & ~a.del_e) | a.add_e
        if s & task.goal == task.goal and len(trial) < len(steps) \
                and _sequential_valid(task, facts, trial, tils_mask):
            steps = trial
        else:
            i += 1
    return steps
