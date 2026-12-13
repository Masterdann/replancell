import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from replancell.cell import DYNAMIC, CellConfig, load_cell_domain, make_problem  # noqa: E402
from replancell.controller import (STRATEGIES, Controller, initial_plan,  # noqa: E402
                                   plan_problem, run_episode)
from replancell.engine import Engine, WorldEvent, eliminate_redundant  # noqa: E402
from replancell.grounding import ground  # noqa: E402
from replancell.pddl import parse_problem, write_problem  # noqa: E402
from replancell.planner import TemporalPlanner  # noqa: E402
from replancell.world import make_world  # noqa: E402


@pytest.fixture(scope="module")
def domain():
    return load_cell_domain()


def nominal(step, now):
    return step.duration


def test_problem_roundtrip(domain):
    p = make_problem(CellConfig(n_parts=3, seed=1))
    q = parse_problem(write_problem(p))
    assert q.init == p.init and q.goal == p.goal and q.fluents == p.fluents
    assert q.objects == p.objects


@pytest.mark.parametrize("n_parts", [1, 2, 3])
def test_plan_executes_to_goal(domain, n_parts):
    task = ground(domain, make_problem(CellConfig(n_parts=n_parts)), DYNAMIC)
    res = TemporalPlanner(task, weight_time=0.1).solve()
    assert res.status == "solved"
    ok, ms = Engine(task, task.init, 0.0, res.plan, [], nominal).run()
    assert ok
    # Action elimination keeps the plan executable and never makes it longer.
    ae = eliminate_redundant(task, task.init, res.plan)
    ok2, ms2 = Engine(task, task.init, 0.0, ae, [], nominal).run()
    assert ok2 and len(ae) <= len(res.plan)


def test_breakdown_aborts_and_rolls_back(domain):
    problem = make_problem(CellConfig(n_parts=1, n_cnc=1))
    task = ground(domain, problem, DYNAMIC)
    res = TemporalPlanner(task, weight_time=0.1).solve()
    proc = next(s for s in res.plan if s.action.schema == "cnc-process")
    t_fail = proc.start + 1.0
    events = [WorldEvent(t_fail, "breakdown", "cnc1", {"repair_at": t_fail + 10}),
              WorldEvent(t_fail + 10, "repair", "cnc1")]
    eng = Engine(task, task.init, 0.0, res.plan, events, nominal)
    ok, ms = eng.run()
    statuses = [(r.action.schema, r.status) for r in eng.log]
    assert ("cnc-process", "aborted") in statuses
    assert ok, "the aborted step is retried after the repair"
    retried = [r for r in eng.log if r.action.schema == "cnc-process" and r.status == "done"]
    assert retried and retried[0].start >= t_fail + 10 - 1e-6


def test_replan_from_mid_execution_snapshot(domain):
    problem = make_problem(CellConfig(n_parts=2))
    base = ground(domain, problem, DYNAMIC)
    ctl = Controller(domain, problem, base, STRATEGIES["event"])
    steps, ms, _ = initial_plan(domain, problem)
    from replancell.planner import PlanStep
    plan = [PlanStep(t, base.by_key[k], d) for t, k, d in steps]
    eng = Engine(base, base.init, 0.0, plan, [], ctl.expected, ctl.expected)
    eng.dispatch()
    for _ in range(12):
        eng.tick()
    assert eng.running, "snapshot should include committed (running) actions"
    snap = ctl.snapshot_problem(eng)
    assert snap.tils, "running actions become timed initial literals"
    out = plan_problem(domain, snap, base, lambda st: ctl.predict(eng, [
        PlanStep(eng.now + s.start, s.action, s.duration) for s in st]))
    assert out.steps is not None
    eng.pending = [PlanStep(eng.now + s.start, s.action, s.duration) for s in out.steps]
    ok, _ = eng.run()
    assert ok


def test_episode_is_reproducible(domain):
    problem = make_problem(CellConfig(n_parts=3, seed=2))
    init = initial_plan(domain, problem)
    machines = sorted(o for o, t in problem.objects.items() if t == "machine")
    parts = sorted(o for o, t in problem.objects.items() if t == "part")
    out = []
    for _ in range(2):
        w = make_world(5, "high", init[1], machines, parts)
        r = run_episode(domain, problem, w, STRATEGIES["threshold-5"], init_plan=init)
        out.append((r.success, round(r.makespan, 6), [x.adopted for x in r.replans]))
    assert out[0] == out[1]
