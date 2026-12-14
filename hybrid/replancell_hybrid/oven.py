"""Physical model of the heat-treatment oven.

Times are in minutes and temperatures in degrees Celsius.

A part must be held at an *actual* temperature inside its window [lo, hi].
Its soak time falls with temperature, halving every `halving` degrees (an
Arrhenius-like law), so hotter is faster but the window caps it. The oven
holds up to two parts per batch, at one set-point: a shared batch needs a
temperature inside both windows. Moving between set-points takes time, and
cooling is slower than heating, so the order of batches matters.

The oven's actual temperature is the set-point plus a thermocouple bias, and
it cannot exceed t_max. Bias, heating rate and t_max can drift while the cell
runs: that is what makes replanning necessary.
"""
from __future__ import annotations

import zlib
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Tuple

import numpy as np

MARGIN = 3.0          # degrees kept from each window edge, for robustness
HANDLING = 3.0        # minutes to load and unload a batch
AMBIENT = 25.0


@dataclass(frozen=True)
class PartSpec:
    name: str
    lo: float             # admissible actual temperature
    hi: float
    soak_ref: float       # minutes at lo
    halving: float        # degrees per halving of the soak time

    def soak(self, actual: float) -> float:
        return self.soak_ref * 2.0 ** (-(actual - self.lo) / self.halving)

    def ok(self, actual: float, margin: float = 0.0) -> bool:
        return self.lo + margin - 1e-9 <= actual <= self.hi - margin + 1e-9


@dataclass(frozen=True)
class OvenModel:
    heat: float = 8.0     # degrees per minute
    cool: float = 3.0
    bias: float = 0.0     # actual = set-point + bias
    t_max: float = 300.0  # highest set-point the oven can hold

    def ramp(self, t1: float, t2: float) -> float:
        t1, t2 = min(t1, self.t_max), min(t2, self.t_max)
        return (t2 - t1) / self.heat if t2 >= t1 else (t1 - t2) / self.cool

    def actual(self, setpoint: float) -> float:
        return min(setpoint, self.t_max) + self.bias

    # What the planner may use: set-points it can hold, with the margin.
    def admissible(self, part: PartSpec, sp: float) -> bool:
        return sp <= self.t_max + 1e-9 and part.ok(self.actual(sp), MARGIN)

    def window(self, part: PartSpec) -> Optional[Tuple[float, float]]:
        """Set-points admissible for a part, or None."""
        lo = part.lo + MARGIN - self.bias
        hi = min(part.hi - MARGIN - self.bias, self.t_max)
        return (lo, hi) if lo <= hi + 1e-9 else None

    def batch_time(self, parts: List[PartSpec], sp: float) -> float:
        a = self.actual(sp)
        return HANDLING + max(p.soak(a) for p in parts)


@dataclass
class OvenProblem:
    parts: Dict[str, PartSpec]
    model: OvenModel


def make_oven_problem(n_parts: int, seed: int) -> OvenProblem:
    """Parts with overlapping but different windows, so that batching and
    ordering trade off against each other."""
    rng = np.random.default_rng([seed, 4241])
    parts = {}
    for i in range(n_parts):
        lo = float(rng.uniform(160.0, 240.0))
        width = float(rng.uniform(25.0, 60.0))
        parts[f"p{i + 1}"] = PartSpec(f"p{i + 1}", round(lo, 1), round(lo + width, 1),
                                      round(float(rng.uniform(30.0, 60.0)), 1),
                                      round(float(rng.uniform(30.0, 50.0)), 1))
    return OvenProblem(parts, OvenModel())


def overlap(model: OvenModel, a: PartSpec, b: PartSpec) -> Optional[Tuple[float, float]]:
    wa, wb = model.window(a), model.window(b)
    if wa is None or wb is None:
        return None
    lo, hi = max(wa[0], wb[0]), min(wa[1], wb[1])
    return (lo, hi) if lo <= hi + 1e-9 else None


def with_drift(model: OvenModel, **changes) -> OvenModel:
    return replace(model, **changes)


def r1(x: float) -> float:
    """Set-points are commanded with 0.1 degree resolution."""
    return round(x + 1e-9, 1)


def hottest_first(lo: float, hi: float, rng: np.random.Generator):
    """Candidate set-points in a window: the hottest (shortest soak) first,
    then the coolest (cheapest to reach from below or cool down to), then the
    middle, then random ones."""
    yield r1(hi)
    if hi - lo > 0.05:
        yield r1(lo)
    if hi - lo > 1.0:
        yield r1((lo + hi) / 2)
    while True:
        yield r1(float(rng.uniform(lo, hi)))


def seed_for(*keys) -> int:
    """A stable seed from any keys (Python's hash() changes between runs)."""
    return zlib.crc32("|".join(map(str, keys)).encode())


__all__ = ["PartSpec", "OvenModel", "OvenProblem", "make_oven_problem", "overlap",
           "with_drift", "hottest_first", "r1", "seed_for", "MARGIN", "HANDLING", "AMBIENT"]
