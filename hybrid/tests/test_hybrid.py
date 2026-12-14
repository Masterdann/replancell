from dataclasses import replace

import pytest

from replancell_hybrid.oven import AMBIENT, MARGIN, OvenModel, PartSpec, make_oven_problem
from replancell_hybrid.planner import Batch, Memory, plan, plan_cost, skeleton_of
from replancell_hybrid.sim import run_episode


@pytest.fixture(scope="module")
def prob():
    return make_oven_problem(6, 0)


def check(parts, model, pending, res):
    assert res.solved
    treated = [p for b in res.batches for p in b.parts]
    assert sorted(treated) == sorted(pending)          # every part, once
    for b in res.batches:
        assert 1 <= len(b.parts) <= 2
        for p in b.parts:
            assert model.admissible(parts[p], b.setpoint)
    assert res.cost == pytest.approx(plan_cost(res.batches, parts, model, AMBIENT))


@pytest.mark.parametrize("algorithm", ["adaptive", "incremental"])
def test_plans_are_valid(prob, algorithm):
    res = plan(prob.parts, prob.model, list(prob.parts), AMBIENT, algorithm=algorithm)
    check(prob.parts, prob.model, list(prob.parts), res)


def test_bounds_make_lazy_match_eager(prob):
    lazy = plan(prob.parts, prob.model, list(prob.parts), AMBIENT, algorithm="adaptive")
    eager = plan(prob.parts, prob.model, list(prob.parts), AMBIENT, algorithm="incremental")
    assert lazy.cost == pytest.approx(eager.cost)
    assert lazy.samples < eager.samples


def test_soak_falls_with_temperature():
    p = PartSpec("p", 200.0, 240.0, 40.0, 40.0)
    assert p.soak(200.0) == pytest.approx(40.0)
    assert p.soak(240.0) == pytest.approx(20.0)


def test_bias_moves_the_window():
    p = PartSpec("p", 200.0, 240.0, 40.0, 40.0)
    m = OvenModel(bias=10.0)
    lo, hi = m.window(p)
    assert (lo, hi) == pytest.approx((200 + MARGIN - 10, 240 - MARGIN - 10))
    assert not m.admissible(p, hi + 0.5)


def test_reused_certificates_are_rechecked(prob):
    mem = Memory()
    plan(prob.parts, prob.model, list(prob.parts), AMBIENT, memory=mem)
    drifted = replace(prob.model, bias=15.0)
    for p, t in mem.certified(prob.parts, drifted, list(prob.parts)):
        assert drifted.admissible(prob.parts[p], t)
    assert len(mem.certified(prob.parts, drifted, list(prob.parts))) < \
        len(mem.certified(prob.parts, prob.model, list(prob.parts)))


def test_repair_keeps_the_skeleton(prob):
    mem = Memory()
    first = plan(prob.parts, prob.model, list(prob.parts), AMBIENT, memory=mem)
    slower = replace(prob.model, heat=prob.model.heat * 0.5)
    res = plan(prob.parts, slower, list(prob.parts), AMBIENT, "repair", mem,
               previous=first.batches)
    assert res.mode == "repair"
    assert [b.parts for b in res.batches] == [b.parts for b in first.batches]
    check(prob.parts, slower, list(prob.parts), res)


def test_skeleton_shares_setpoints():
    sk = skeleton_of([Batch(("a",), 200.0), Batch(("b", "c"), 200.0), Batch(("d",), 210.0)])
    assert [s[0] for s in sk] == ["set-temp", "treat", "treat2", "set-temp", "treat"]
    assert sk[1][1][-1] == sk[2][1][-1]


def test_replanning_avoids_scrap():
    # World 0 has a thermocouple bias, a t_max drop and a rush order.
    none = run_episode(10, 0, 0, "none", "incremental")
    rep = run_episode(10, 0, 0, "repair", "incremental")
    assert none.scrapped > 0 and none.missed > 0
    assert rep.scrapped == 0 and rep.missed == 0
    assert rep.good == 11
