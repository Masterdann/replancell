"""Minimal PDDL 2.1/2.2 parser and writer.

Supported subset (enough for temporal planning domains such as ReplanCell):
  * :typing, :durative-actions
  * conditions: conjunctions of positive atoms under at start / over all / at end
  * effects: positive or negated atoms under at start / at end
  * durations: (= ?duration <number>) or (= ?duration (<function> <args>)),
    where functions are static numeric fluents given in :init
  * problems: :objects, :init (atoms, (= (f args) v), timed initial literals
    (at <t> <literal>)), :goal as a conjunction of positive atoms
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, Union

Atom = Tuple[str, ...]          # ("agv-at", "?v", "?l") or ("agv-at", "agv1", "buffer")
SExpr = Union[str, list]


# --------------------------------------------------------------------------- #
# S-expressions
# --------------------------------------------------------------------------- #
def tokenize(text: str) -> List[str]:
    lines = [ln.split(";", 1)[0] for ln in text.lower().splitlines()]
    text = "\n".join(lines).replace("(", " ( ").replace(")", " ) ")
    return text.split()


def parse_sexpr(text: str) -> SExpr:
    tokens = tokenize(text)
    stack: List[list] = [[]]
    for tok in tokens:
        if tok == "(":
            stack.append([])
        elif tok == ")":
            if len(stack) < 2:
                raise ValueError("unbalanced parentheses")
            done = stack.pop()
            stack[-1].append(done)
        else:
            stack[-1].append(tok)
    if len(stack) != 1 or len(stack[0]) != 1:
        raise ValueError("unbalanced parentheses or several top-level expressions")
    return stack[0][0]


def parse_typed_list(items: List[str], default: str = "object") -> List[Tuple[str, str]]:
    """'a b - t c - u d' -> [(a,t),(b,t),(c,u),(d,object)]"""
    out: List[Tuple[str, str]] = []
    pending: List[str] = []
    i = 0
    while i < len(items):
        tok = items[i]
        if tok == "-":
            typ = items[i + 1]
            out.extend((name, typ) for name in pending)
            pending = []
            i += 2
        else:
            pending.append(tok)
            i += 1
    out.extend((name, default) for name in pending)
    return out


# --------------------------------------------------------------------------- #
# Domain
# --------------------------------------------------------------------------- #
@dataclass
class DurativeAction:
    name: str
    params: List[Tuple[str, str]]
    duration: Union[float, Atom]                       # number or function term
    cond: Dict[str, List[Atom]]                        # keys: start, all, end
    add: Dict[str, List[Atom]]                         # keys: start, end
    delete: Dict[str, List[Atom]]                      # keys: start, end


@dataclass
class Domain:
    name: str
    types: Dict[str, str]                              # type -> parent
    predicates: Dict[str, List[Tuple[str, str]]]
    functions: Dict[str, List[Tuple[str, str]]]
    actions: List[DurativeAction]

    def is_subtype(self, t: str, ancestor: str) -> bool:
        while True:
            if t == ancestor:
                return True
            if t not in self.types or self.types[t] == t:
                return ancestor == "object"
            t = self.types[t]


def _atom(expr: SExpr) -> Atom:
    if not isinstance(expr, list) or not expr or not isinstance(expr[0], str):
        raise ValueError(f"expected atom, got {expr!r}")
    return tuple(expr)


def _conjuncts(expr: SExpr) -> List[SExpr]:
    if isinstance(expr, list) and expr and expr[0] == "and":
        return expr[1:]
    if expr == [] or expr is None:
        return []
    return [expr]


_TIME_KEY = {("at", "start"): "start", ("over", "all"): "all", ("at", "end"): "end"}


def _parse_action(expr: list) -> DurativeAction:
    name = expr[1]
    fields = {expr[i]: expr[i + 1] for i in range(2, len(expr) - 1, 2)}
    params = parse_typed_list(fields.get(":parameters", []))
    dur = fields[":duration"]
    if not (isinstance(dur, list) and dur[0] == "=" and dur[1] == "?duration"):
        raise ValueError(f"{name}: only (= ?duration ...) durations are supported")
    dval = dur[2]
    duration: Union[float, Atom] = float(dval) if isinstance(dval, str) else _atom(dval)

    cond: Dict[str, List[Atom]] = {"start": [], "all": [], "end": []}
    for c in _conjuncts(fields.get(":condition", [])):
        key = _TIME_KEY[(c[0], c[1])]
        lit = c[2]
        if lit[0] == "not":
            raise ValueError(f"{name}: negative conditions are not supported")
        cond[key].append(_atom(lit))

    add: Dict[str, List[Atom]] = {"start": [], "end": []}
    delete: Dict[str, List[Atom]] = {"start": [], "end": []}
    for e in _conjuncts(fields.get(":effect", [])):
        key = _TIME_KEY[(e[0], e[1])]
        if key == "all":
            raise ValueError(f"{name}: 'over all' effects are not valid")
        lit = e[2]
        if lit[0] == "not":
            delete[key].append(_atom(lit[1]))
        else:
            add[key].append(_atom(lit))
    return DurativeAction(name, params, duration, cond, add, delete)


def parse_domain(text: str) -> Domain:
    expr = parse_sexpr(text)
    assert expr[0] == "define"
    name = expr[1][1]
    types: Dict[str, str] = {}
    predicates: Dict[str, List[Tuple[str, str]]] = {}
    functions: Dict[str, List[Tuple[str, str]]] = {}
    actions: List[DurativeAction] = []
    for section in expr[2:]:
        head = section[0]
        if head == ":types":
            for t, parent in parse_typed_list(section[1:]):
                types[t] = parent
        elif head == ":predicates":
            for p in section[1:]:
                predicates[p[0]] = parse_typed_list(p[1:])
        elif head == ":functions":
            for f in section[1:]:
                if isinstance(f, list):
                    functions[f[0]] = parse_typed_list(f[1:])
        elif head == ":durative-action":
            actions.append(_parse_action(section))
        elif head == ":action":
            raise ValueError("instantaneous actions are not supported; use durative actions")
    return Domain(name, types, predicates, functions, actions)


# --------------------------------------------------------------------------- #
# Problem
# --------------------------------------------------------------------------- #
@dataclass
class TimedLiteral:
    time: float
    atom: Atom
    positive: bool = True


@dataclass
class Problem:
    name: str
    domain: str
    objects: Dict[str, str]                           # object -> type
    init: set                                         # set of ground atoms
    fluents: Dict[Atom, float]                        # ("travel-time","a","b") -> 3.0
    goal: List[Atom]
    tils: List[TimedLiteral] = field(default_factory=list)

    def copy(self) -> "Problem":
        return Problem(self.name, self.domain, dict(self.objects), set(self.init),
                       dict(self.fluents), list(self.goal), list(self.tils))


def parse_problem(text: str) -> Problem:
    expr = parse_sexpr(text)
    name = expr[1][1]
    domain = ""
    objects: Dict[str, str] = {}
    init: set = set()
    fluents: Dict[Atom, float] = {}
    tils: List[TimedLiteral] = []
    goal: List[Atom] = []
    for section in expr[2:]:
        head = section[0]
        if head == ":domain":
            domain = section[1]
        elif head == ":objects":
            objects.update(dict(parse_typed_list(section[1:])))
        elif head == ":init":
            for item in section[1:]:
                if item[0] == "=":
                    fluents[_atom(item[1])] = float(item[2])
                elif item[0] == "at" and len(item) == 3 and isinstance(item[2], list):
                    lit = item[2]
                    if lit[0] == "not":
                        tils.append(TimedLiteral(float(item[1]), _atom(lit[1]), False))
                    else:
                        tils.append(TimedLiteral(float(item[1]), _atom(lit), True))
                else:
                    init.add(_atom(item))
        elif head == ":goal":
            for g in _conjuncts(section[1]):
                goal.append(_atom(g))
    return Problem(name, domain, objects, init, fluents, goal, tils)


def _fmt_atom(a: Atom) -> str:
    return "(" + " ".join(a) + ")"


def _fmt_num(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".") if x != int(x) else str(int(x))


def write_problem(p: Problem) -> str:
    """Serialize a problem as PDDL (usable by OPTIC/POPF/PlanSys2)."""
    by_type: Dict[str, List[str]] = {}
    for obj, typ in p.objects.items():
        by_type.setdefault(typ, []).append(obj)
    lines = [f"(define (problem {p.name})", f"  (:domain {p.domain})", "  (:objects"]
    for typ in sorted(by_type):
        lines.append(f"    {' '.join(sorted(by_type[typ]))} - {typ}")
    lines.append("  )")
    lines.append("  (:init")
    for a in sorted(p.init):
        lines.append(f"    {_fmt_atom(a)}")
    for f, v in sorted(p.fluents.items()):
        lines.append(f"    (= {_fmt_atom(f)} {_fmt_num(v)})")
    for til in sorted(p.tils, key=lambda t: (t.time, t.atom)):
        lit = _fmt_atom(til.atom) if til.positive else f"(not {_fmt_atom(til.atom)})"
        lines.append(f"    (at {_fmt_num(til.time)} {lit})")
    lines.append("  )")
    lines.append("  (:goal (and")
    for g in p.goal:
        lines.append(f"    {_fmt_atom(g)}")
    lines.append("  ))")
    lines.append(")")
    return "\n".join(lines) + "\n"


def load_domain(path: str) -> Domain:
    with open(path) as fh:
        return parse_domain(fh.read())


def load_problem(path: str) -> Problem:
    with open(path) as fh:
        return parse_problem(fh.read())


def ground_atom(atom: Atom, binding: Dict[str, str]) -> Atom:
    return tuple(binding.get(x, x) for x in atom)


def eval_duration(dur: Union[float, Atom], binding: Dict[str, str],
                  fluents: Dict[Atom, float]) -> Optional[float]:
    if isinstance(dur, float):
        return dur
    key = ground_atom(dur, binding)
    return fluents.get(key)
