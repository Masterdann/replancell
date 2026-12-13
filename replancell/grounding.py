"""Grounding: turn a PDDL domain + problem into a propositional temporal task.

Facts are numbered and states are Python ints used as bitsets, which keeps the
search and the simulator fast without external dependencies.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Sequence, Set, Tuple

from .pddl import Atom, Domain, Problem, eval_duration, ground_atom


@dataclass
class GroundAction:
    idx: int
    schema: str
    args: Tuple[str, ...]
    duration: float
    pre_s: int          # at start conditions
    pre_a: int          # over all conditions
    pre_e: int          # at end conditions
    add_s: int
    del_s: int
    add_e: int
    del_e: int

    @property
    def name(self) -> str:
        return "(" + " ".join((self.schema,) + self.args) + ")"

    @property
    def key(self) -> Tuple[str, ...]:
        return (self.schema,) + self.args


@dataclass
class Task:
    facts: List[Atom]
    fact_index: Dict[Atom, int]
    actions: List[GroundAction]
    init: int
    goal: int
    tils: List[Tuple[float, int, int]]            # (time, add mask, del mask), sorted
    static: Set[Atom] = field(default_factory=set)
    by_key: Dict[Tuple[str, ...], GroundAction] = field(default_factory=dict)

    def mask(self, atoms: Iterable[Atom]) -> int:
        m = 0
        for a in atoms:
            m |= 1 << self.fact_index[a]
        return m

    def atoms(self, mask: int) -> List[Atom]:
        out = []
        i = 0
        while mask:
            if mask & 1:
                out.append(self.facts[i])
            mask >>= 1
            i += 1
        return out


def _objects_of_type(domain: Domain, problem: Problem, typ: str) -> List[str]:
    return sorted(o for o, t in problem.objects.items() if domain.is_subtype(t, typ))


def static_predicates(domain: Domain, problem: Problem,
                      dynamic: Sequence[str] = ()) -> Set[str]:
    changing = set(dynamic)
    for a in domain.actions:
        for k in ("start", "end"):
            changing.update(x[0] for x in a.add[k])
            changing.update(x[0] for x in a.delete[k])
    changing.update(t.atom[0] for t in problem.tils)
    return set(domain.predicates) - changing


def ground(domain: Domain, problem: Problem, dynamic: Sequence[str] = ()) -> Task:
    """Ground all actions.

    `dynamic` lists predicates that look static to the planner (no action
    changes them) but can be changed by the outside world, e.g. machine-up.
    They are kept in the state instead of being compiled away.
    """
    static_names = static_predicates(domain, problem, dynamic)
    static_true = {a for a in problem.init if a[0] in static_names}

    facts: List[Atom] = []
    index: Dict[Atom, int] = {}

    def fid(atom: Atom) -> int:
        if atom not in index:
            index[atom] = len(facts)
            facts.append(atom)
        return index[atom]

    for a in sorted(problem.init):
        if a[0] not in static_names:
            fid(a)
    for g in problem.goal:
        fid(g)
    for t in problem.tils:
        fid(t.atom)

    def m(atoms: Iterable[Atom]) -> int:
        out = 0
        for a in atoms:
            out |= 1 << fid(a)
        return out

    actions: List[GroundAction] = []
    for schema in domain.actions:
        params = schema.params
        candidates = [_objects_of_type(domain, problem, t) for _, t in params]
        conds_all = schema.cond["start"] + schema.cond["all"] + schema.cond["end"]
        static_conds = [c for c in conds_all if c[0] in static_names]
        # For each static condition, the parameter position after which it is fully bound.
        pos = {v: i for i, (v, _) in enumerate(params)}
        checks: Dict[int, List[Atom]] = {}
        for c in static_conds:
            last = max((pos[x] for x in c[1:] if x.startswith("?")), default=-1)
            checks.setdefault(last, []).append(c)
        early = checks.get(-1, [])
        if any(c not in static_true for c in early):
            continue

        binding: Dict[str, str] = {}

        def rec(i: int) -> None:
            if i == len(params):
                dur = eval_duration(schema.duration, binding, problem.fluents)
                if dur is None or dur < 0:
                    return

                def dyn(lst: List[Atom]) -> int:
                    return m(ground_atom(x, binding) for x in lst if x[0] not in static_names)

                args = tuple(binding[v] for v, _ in params)
                actions.append(GroundAction(
                    idx=len(actions), schema=schema.name, args=args, duration=float(dur),
                    pre_s=dyn(schema.cond["start"]), pre_a=dyn(schema.cond["all"]),
                    pre_e=dyn(schema.cond["end"]),
                    add_s=dyn(schema.add["start"]), del_s=dyn(schema.delete["start"]),
                    add_e=dyn(schema.add["end"]), del_e=dyn(schema.delete["end"])))
                return
            var = params[i][0]
            for obj in candidates[i]:
                binding[var] = obj
                if all(ground_atom(c, binding) in static_true for c in checks.get(i, [])):
                    rec(i + 1)
            binding.pop(var, None)

        rec(0)

    # Relaxed reachability pruning from init plus every positive timed literal.
    reach = m(a for a in problem.init if a[0] not in static_names)
    reach |= m(t.atom for t in problem.tils if t.positive)
    useful = []
    changed = True
    remaining = list(actions)
    while changed:
        changed = False
        rest = []
        for a in remaining:
            pre = a.pre_s | a.pre_a | (a.pre_e & ~a.add_s)
            if pre & reach == pre:
                useful.append(a)
                new = reach | a.add_s | a.add_e
                if new != reach:
                    reach = new
                changed = True
            else:
                rest.append(a)
        remaining = rest
    useful.sort(key=lambda a: a.idx)
    for i, a in enumerate(useful):
        a.idx = i

    init = m(a for a in problem.init if a[0] not in static_names)
    goal = m(problem.goal)
    til_map: Dict[float, List[int]] = {}
    for t in problem.tils:
        entry = til_map.setdefault(t.time, [0, 0])
        if t.positive:
            entry[0] |= 1 << fid(t.atom)
        else:
            entry[1] |= 1 << fid(t.atom)
    tils = sorted((time, v[0], v[1]) for time, v in til_map.items())
    task = Task(facts, index, useful, init, goal, tils, static_true)
    task.by_key = {a.key: a for a in useful}
    return task
