"""Monitoring, replanning triggers and closed-loop execution.

The controller watches the simulated cell. At every decision point it
  1. updates its duration model (observed slowdown of each machine),
  2. predicts how the current plan will finish (clone of the engine run with
     expected durations and only the events it already knows about),
  3. asks the trigger policy whether to replan,
  4. if so, builds a new PDDL problem from a consistent snapshot of the cell:
       - facts that are true now,
       - running actions are committed: their at-end effects become timed
         initial literals at their expected end time,
       - known future events (repairs, restocks) become timed literals,
       - durations use the learned slowdown estimates,
     plans, post-processes the plan and adopts it if it is predicted to be
     better than continuing with the current one.
"""
from __future__ import annotations

import time as _time
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .cell import DYNAMIC
from .engine import Engine, Running, TickReport, WorldEvent, eliminate_redundant
from .grounding import Task, ground
from .pddl import Domain, Problem, TimedLiteral
from .planner import PlanStep, TemporalPlanner
from .world import PROCESS_SCHEMAS, World

# (time weight, expansion limit). Expansion limits instead of wall-clock limits
# keep every run reproducible: the same snapshot always yields the same plan.
PORTFOLIO = ((0.2, 4000), (0.05, 4000))
# The initial plan is computed once per problem (offline), so it gets more search.
INITIAL_PORTFOLIO = ((0.3, 40000), (0.2, 40000), (0.1, 10000), (0.05, 10000))


# ---------------------------------------------------------------------- #
# Planning wrapper
# ---------------------------------------------------------------------- #
@dataclass
class PlanOutcome:
    steps: Optional[List[PlanStep]]
    predicted_makespan: float
    seconds: float
    expanded: int


def plan_problem(domain: Domain, problem: Problem, base: Task,
                 predict_fn, portfolio=PORTFOLIO) -> PlanOutcome:
    """Ground, search with a small portfolio, eliminate redundant actions and
    keep the candidate with the best predicted makespan.

    `predict_fn(steps) -> (ok, makespan)` evaluates a plan in the base task.
    """
    t0 = _time.perf_counter()
    task = ground(domain, problem, DYNAMIC)
    til_adds = 0
    for _, add, _ in task.tils:
        til_adds |= add
    best: Tuple[float, Optional[List[PlanStep]]] = (float("inf"), None)
    expanded = 0
    for weight, limit in portfolio:
        res = TemporalPlanner(task, weight_time=weight, max_expansions=limit,
                              time_limit=60.0).solve()
        expanded += res.expanded
        if res.plan is None:
            continue
        for cand in (eliminate_redundant(task, task.init, res.plan, til_adds), res.plan):
            mapped = [PlanStep(s.start, base.by_key[s.action.key], s.duration) for s in cand]
            ok, ms = predict_fn(mapped)
            if ok and ms < best[0]:
                best = (ms, mapped)
                break
    return PlanOutcome(best[1], best[0], _time.perf_counter() - t0, expanded)


# ---------------------------------------------------------------------- #
# Trigger policies
# ---------------------------------------------------------------------- #
@dataclass
class Strategy:
    name: str
    mode: str                  # none | always | event | threshold
    tau: float = 0.1           # relative makespan slack for "threshold"
    tol: float = 1.0           # seconds of deviation that count as a deviation
    accept_if_better: bool = True
    cooldown: float = 0.0      # minimum simulated time between replans


STRATEGIES = {
    "no-replan": Strategy("no-replan", "none"),
    "always": Strategy("always", "always"),
    "event": Strategy("event", "event"),
    "threshold-5": Strategy("threshold-5", "threshold", tau=0.05),
    "threshold-15": Strategy("threshold-15", "threshold", tau=0.15),
}


# ---------------------------------------------------------------------- #
# Episode
# ---------------------------------------------------------------------- #
@dataclass
class ReplanRecord:
    time: float
    reason: str
    adopted: bool
    latency: float
    old_ms: float
    new_ms: float
    distance: int              # |old remaining actions Δ new actions| (multiset)
    old_len: int
    new_len: int


@dataclass
class EpisodeResult:
    success: bool
    makespan: float
    nominal_makespan: float
    replans: List[ReplanRecord] = field(default_factory=list)
    log: list = field(default_factory=list)
    initial_latency: float = 0.0
    aborted_time: float = 0.0
    events: List[WorldEvent] = field(default_factory=list)


class Controller:
    def __init__(self, domain: Domain, problem: Problem, base: Task, strategy: Strategy):
        self.domain = domain
        self.problem = problem
        self.base = base
        self.strategy = strategy
        self.factor: Dict[str, float] = {}           # learned slowdown per machine
        self.known: List[WorldEvent] = []            # future events we know about
        self.reference_ms = 0.0                      # predicted makespan of adopted plan
        self.last_replan = -1e9
        self.dump_dir: Optional[str] = None          # write replanning problems here

    # -- duration model ---------------------------------------------------- #
    def expected(self, step: PlanStep, now: float) -> float:
        a = step.action
        d = self.base.by_key[a.key].duration
        if a.schema in PROCESS_SCHEMAS:
            d *= self.factor.get(a.args[0], 1.0)
        return d

    def observe(self, rep: TickReport) -> None:
        for r, status in rep.ended:
            a = r.step.action
            if status == "done" and a.schema in PROCESS_SCHEMAS:
                m = a.args[0]
                ratio = (rep.time - r.start) / self.base.by_key[a.key].duration
                old = self.factor.get(m, 1.0)
                self.factor[m] = 0.5 * old + 0.5 * ratio
        for ev in rep.world:
            if ev.kind == "breakdown":
                self.known.append(WorldEvent(ev.payload["repair_at"], "repair", ev.target))
            elif ev.kind == "deplete":
                self.known.append(WorldEvent(ev.payload["restock_at"], "restock", ev.target))
        now = rep.time
        self.known = [e for e in self.known if e.time > now + 1e-9]

    # -- prediction -------------------------------------------------------- #
    def predict(self, eng: Engine, steps: Optional[List[PlanStep]] = None) -> Tuple[bool, float]:
        sim = eng.clone()
        if steps is not None:
            sim.pending = list(steps)
        sim.events = sorted(self.known, key=lambda e: e.time)
        sim.duration_fn = self.expected
        sim.expected_fn = self.expected
        for r in sim.running:
            # The controller only knows the expected end; overrunning actions
            # are assumed to finish shortly.
            r.actual_end = max(r.expected_end, sim.now + 1.0)
        return sim.run(horizon=sim.now + 10_000)

    # -- snapshot -> PDDL problem ----------------------------------------- #
    def snapshot_problem(self, eng: Engine) -> Problem:
        p = self.problem.copy()
        now = eng.now
        p.name = f"{self.problem.name}-replan-t{int(now)}"
        p.init = set(self.base.static) | set(self.base.atoms(eng.facts))
        for (fname, *args), v in list(p.fluents.items()):
            if fname == "process-time":
                p.fluents[(fname, *args)] = round(v * self.factor.get(args[0], 1.0), 3)
        tils: List[TimedLiteral] = []
        for r in eng.running:
            dt = max(r.expected_end - now, 1.0) if r.expected_end <= now else r.expected_end - now
            a = r.step.action
            for atom in self.base.atoms(a.del_e):
                tils.append(TimedLiteral(dt, atom, False))
            for atom in self.base.atoms(a.add_e):
                tils.append(TimedLiteral(dt, atom, True))
        for ev in self.known:
            dt = ev.time - now
            if ev.kind == "repair":
                tils.append(TimedLiteral(dt, ("machine-up", ev.target), True))
            elif ev.kind == "restock" and ev.target in eng.depleted:
                tils.append(TimedLiteral(dt, ("part-at", ev.target, "buffer"), True))
        p.tils = tils
        return p

    # -- trigger ------------------------------------------------------------ #
    def should_replan(self, rep: TickReport, pred_ok: bool, pred_ms: float) -> Optional[str]:
        s = self.strategy
        if s.mode == "none":
            return None
        if rep.time - self.last_replan < s.cooldown:
            return None
        if not pred_ok:
            return "invalid"
        aborted = any(st in ("aborted", "failed") for _, st in rep.ended)
        world = any(ev.kind in ("breakdown", "deplete") for ev in rep.world)
        if s.mode == "event":
            return "event" if (aborted or world) else None
        if s.mode == "always":
            if aborted or world:
                return "event"
            for r, st in rep.ended:
                if abs(rep.time - r.expected_end) > s.tol:
                    return "deviation"
            return None
        if s.mode == "threshold":
            if pred_ms > self.reference_ms * (1.0 + s.tau):
                return "threshold"
            return None
        raise ValueError(s.mode)

    def replan(self, eng: Engine, reason: str, cur_ok: bool, cur_ms: float,
               portfolio=PORTFOLIO) -> ReplanRecord:
        problem = self.snapshot_problem(eng)
        if self.dump_dir:
            import os
            from .pddl import write_problem
            os.makedirs(self.dump_dir, exist_ok=True)
            with open(os.path.join(self.dump_dir, f"{problem.name}.pddl"), "w") as fh:
                fh.write(write_problem(problem))
        out = plan_problem(self.domain, problem, self.base,
                           lambda steps: self.predict(eng, [
                               PlanStep(eng.now + s.start, s.action, s.duration) for s in steps]),
                           portfolio=portfolio)
        old = Counter(s.action.key for s in eng.pending)
        new_steps = [PlanStep(eng.now + s.start, s.action, s.duration) for s in (out.steps or [])]
        new = Counter(s.action.key for s in new_steps)
        dist = sum(((old - new) + (new - old)).values())
        adopt = out.steps is not None and (
            not cur_ok or not self.strategy.accept_if_better
            or out.predicted_makespan < cur_ms - 0.5)
        if adopt:
            eng.pending = new_steps
            eng.plan_id += 1
            self.reference_ms = out.predicted_makespan
        else:
            self.reference_ms = cur_ms if cur_ok else self.reference_ms
        self.last_replan = eng.now
        return ReplanRecord(eng.now, reason, adopt, out.seconds, cur_ms,
                            out.predicted_makespan, dist if adopt else 0,
                            sum(old.values()), sum(new.values()))


InitialPlan = Tuple[List[Tuple[float, Tuple[str, ...], float]], float, float]


def initial_plan(domain: Domain, problem: Problem) -> InitialPlan:
    """Plan the undisturbed problem. Returns (steps as plain tuples, predicted
    makespan, planning seconds) so it can be shared across processes."""
    base = ground(domain, problem, DYNAMIC)
    ctl = Controller(domain, problem, base, STRATEGIES["no-replan"])
    nominal_engine = Engine(base, base.init, 0.0, [], [], ctl.expected, ctl.expected)
    out = plan_problem(domain, problem, base, lambda steps: ctl.predict(nominal_engine, steps),
                       portfolio=INITIAL_PORTFOLIO)
    if out.steps is None:
        raise RuntimeError("initial problem unsolvable")
    steps = [(s.start, s.action.key, s.duration) for s in out.steps]
    return steps, out.predicted_makespan, out.seconds


def run_episode(domain: Domain, problem: Problem, world: World, strategy: Strategy,
                init_plan: Optional[InitialPlan] = None,
                horizon_factor: float = 6.0, dump_dir: Optional[str] = None) -> EpisodeResult:
    base = ground(domain, problem, DYNAMIC)
    ctl = Controller(domain, problem, base, strategy)
    ctl.dump_dir = dump_dir
    if init_plan is None:
        init_plan = initial_plan(domain, problem)
    raw_steps, nominal_ms, init_seconds = init_plan
    steps = [PlanStep(t, base.by_key[k], d) for t, k, d in raw_steps]
    ctl.reference_ms = nominal_ms

    eng = Engine(base, base.init, 0.0, steps, list(world.events),
                 duration_fn=lambda s, t: world.true_duration(base, s, t),
                 expected_fn=ctl.expected)
    result = EpisodeResult(False, 0.0, nominal_ms, initial_latency=init_seconds,
                           events=list(world.events))
    horizon = nominal_ms * horizon_factor
    eng.dispatch()
    while not eng.done() and eng.now <= horizon:
        rep = eng.tick()
        if rep is None:
            # Nothing running and no events left, but steps remain: stuck.
            if strategy.mode == "none":
                break
            cur_ok, cur_ms = False, float("inf")
            rec = ctl.replan(eng, "stuck", cur_ok, cur_ms)
            result.replans.append(rec)
            if not rec.adopted:
                break
            eng.dispatch()
            continue
        ctl.observe(rep)
        if not (rep.ended or rep.world):
            continue
        if strategy.mode == "none":
            continue
        cur_ok, cur_ms = ctl.predict(eng)
        reason = ctl.should_replan(rep, cur_ok, cur_ms)
        if reason is not None:
            result.replans.append(ctl.replan(eng, reason, cur_ok, cur_ms))
            eng.dispatch()
    result.success = eng.done() and eng.goal_reached()
    result.makespan = eng.now
    result.log = eng.log
    result.aborted_time = sum(r.end - r.start for r in eng.log if r.status != "done")
    return result
