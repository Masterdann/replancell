# Module B: hybrid replanning of the heat-treatment oven with PDDLStream

The core of ReplanCell treats the oven as a black box with a fixed time per
part. This module models it as a **continuous process** and plans it with
[PDDLStream](https://github.com/caelan/pddlstream). PDDLStream combines a
classical planner with *streams*: generators that produce continuous values
(here, oven set-points) together with certified facts about them.

The oven then **drifts** while it runs, and the module asks how to replan a
hybrid plan when the continuous model under it changes. The options are to
plan again from scratch, to reuse the stream results that are still valid, or
to keep the discrete skeleton and re-choose only the continuous values.

![Oven temperature in one world, without and with replanning](results/fig_oven_profile.png)

## The problem

| | |
|---|---|
| **Parts** | Each part must be held at an actual temperature inside its window `[lo, hi]`. Its soak time halves every 30 to 50 °C (an Arrhenius-like law), so hotter is faster but the window caps it. |
| **Oven** | One oven, up to two parts per batch at one set-point. Shared batches need a temperature inside both windows. It heats at 8 °C/min and cools at 3 °C/min, so the order of batches matters. Actual temperature = set-point + thermocouple bias, capped at `t_max`. |
| **Discrete choices** | Which parts share a batch, and the order of batches. |
| **Continuous choices** | The set-point of every batch, sampled by streams (`sample-temp` for one part, `sample-common` for the overlap of two windows). The hottest admissible value comes first, then the coolest, the middle, and random ones. |
| **Cost** | Time: ramps plus soaks plus handling. The oven is a single resource, so plan cost is the treatment makespan. |

Files: [`pddl/domain.pddl`](replancell_hybrid/pddl/domain.pddl),
[`pddl/stream.pddl`](replancell_hybrid/pddl/stream.pddl),
[`oven.py`](replancell_hybrid/oven.py) (physics),
[`planner.py`](replancell_hybrid/planner.py) (PDDLStream problem, the three
replanning modes), [`sim.py`](replancell_hybrid/sim.py) (execution with drift).

## Drift and replanning

Each world draws some of four drifts, at random times in the first 70 % of the
schedule:

| drift | effect | without replanning |
|---|---|---|
| `bias` | the thermocouple reads 8 to 20 °C off | parts sit outside their window, or are taken out under-soaked |
| `heat` | the heating element degrades (×0.4 to 0.7) | longer ramps |
| `tmax` | the oven can no longer reach 250 to 275 °C | hot batches stay too cold |
| `rush` | a new part is ordered | it is never treated |

The supervisor executes the plan batch by batch and learns about each drift at
the next batch: a reference probe measures the bias, and ramps measure the
heating rate. It holds each batch for the soak time its *belief* predicts, so a
wrong belief scraps parts. When it learns something new it replans the
remaining parts in one of three ways:

* **scratch:** a fresh PDDLStream problem.
* **reuse:** set-points sampled earlier are re-checked against the new oven
  model. Those still admissible enter the problem as certified facts, and only
  certificates the drift invalidated are lost.
* **repair:** the remaining discrete skeleton (batches and their order) becomes
  a `PlanConstraints` skeleton with every set-point free, so PDDLStream only
  re-chooses the continuous values. If the skeleton has no solution (a window
  closed, a part was added), it falls back to reuse.

## Results

The full tables are in [results/summary.md](results/summary.md).

### Lazy vs eager stream evaluation

![Lazy vs eager](results/fig_scaling.png)

PDDLStream's **lazy** algorithm (`adaptive`) plans with optimistic placeholders
and calls a stream only when a plan needs it. The **eager** one
(`incremental`) evaluates every stream first.

1. **Out of the box, the lazy algorithm builds poor plans.** It treats every
   ramp and soak it has not sampled yet as free, so it chooses batching and
   order on wrong costs: 316 vs 240 min with 14 parts.
2. **Optimistic cost bounds fix it.** The bounds go through `FunctionInfo(opt_fn=...)`.
   A value not yet sampled still reveals which stream will produce it, hence
   its window. The soak is bounded at the hot end of that window, and the ramp
   by the gap between windows. Both are valid lower bounds. With them the lazy
   plans come within 5 % of the eager ones (251 vs 240 min with 14 parts).
3. **The trade-off is samples against search time.** Lazy samples 9 set-points
   where eager samples 73 (14 parts), but runs the classical planner many times:
   113 s vs 1 s. Lazy pays off once certifying one set-point costs more than
   the search time it adds per sample saved: about 0.3 s with 12 parts and
   1.8 s with 14. A finite-element thermal simulation per candidate would cost
   more than that.

### Replanning under drift

30 worlds, 10 parts (11 with a rush order), both algorithms:

| strategy | good | scrapped | missed |
|---|---|---|---|
| no replanning | 241 | 59 | 11 |
| any replanning strategy | 311 | 0 | 0 |

1. **Replanning is what prevents scrap.** Open-loop execution loses about 2 of
   10 parts per world; with a thermocouple bias it loses 4.4. All three
   replanning strategies treat every part, rush orders included.
2. **Reuse cuts sampling, but with the eager algorithm it can lock in an older,
   worse plan.** Paired against scratch, in the same world:

   | algorithm | strategy | samples per world | makespan | skeleton kept |
   |---|---|---|---|---|
   | eager | reuse | −12.6 (−16.6, −8.8) | **+4.4 min** (+0.9, +9.2) | |
   | eager | repair | −10.6 (−14.6, −6.7) | +0.9 min (+0.2, +1.7) | 73 % |
   | lazy | reuse | −1.3 (−2.0, −0.7) | +0.0 | |
   | lazy | repair | −2.0 (−2.6, −1.4) | −0.5 min (−1.5, +0.0) | 71 % |

   With the eager algorithm, the reused set-points let the first search
   succeed before new, better ones are sampled. The lazy algorithm is immune
   by construction: its optimistic bounds keep promising better set-points, so
   it samples them anyway. That is also why reuse saves it little.
3. **Repair is the best compromise.** It nearly halves sampling, keeps
   makespan within 1 min, and in 71 to 73 % of replans keeps the operators'
   batch plan unchanged. It falls back to full replanning only for structural
   changes (rush orders, closed windows).

## Reproduce

```bash
./setup.sh                         # fetch PDDLStream (pinned) and build FastDownward
./run.sh python -m pytest -q tests # 9 tests
./run.sh python scripts/run_experiment.py   # about 15 minutes on an M-series Mac
./run.sh python scripts/analyze.py
```

The environment comes from [pixi](https://pixi.sh) (conda-forge: Python 3.11,
CMake, compilers). `setup.sh` applies three small patches so PDDLStream's
bundled FastDownward builds with current toolchains: CMake 4's minimum-version
policy, Apple's compiler being called `AppleClang`, and an `optional<T&>`
method that recent clang rejects. `run.sh` works around PDDLStream's refusal of
paths with spaces, and fixes `PYTHONHASHSEED` so runs are reproducible.

## Limitations

* **The oven alone.** The cell's other resources are not part of this problem;
  joining the two (treatment times feeding the core's temporal planner) is the
  next step.
* **Physics is simplified.** Ramps are linear, and a drift takes effect at the
  next phase of a batch, not mid-soak. Drift is learned at the next batch and
  measured exactly; a real probe would add estimation noise.
* **First solution, not optimal.** Each call returns the first plan of
  `max-astar` over the current samples. An anytime mode would trade time for
  quality.
* **Confounded drift breakdown.** Worlds can contain several drifts, so the
  per-kind scrap figures in `summary.md` overlap.
