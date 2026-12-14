# ReplanCell: dynamic temporal replanning for a disturbed manufacturing cell

ReplanCell is a closed-loop system that **plans** a small manufacturing cell with
a PDDL temporal planner, **executes** the plan in a discrete-event simulator that
injects disturbances, **monitors** execution and **replans online** when a
trigger policy decides it is worth it. A batch-experiment harness then measures
the trade-off between schedule quality and replanning effort, using paired
statistics over shared disturbance scenarios.

The repository has a common core (this page) and modules built on it:

* **[Module A, ROS 2 + PlanSys2](ros2/README.md):** the same domain, disturbances
  and replanning controller, executed by PlanSys2 through behaviour trees and C++
  action performers. Plans are replaced while they run, and repairs are announced
  to PlanSys2 as timed facts.
* **Module B, PDDLStream** ([hybrid/README.md](hybrid/README.md)): the oven becomes a
  continuous process. Batching and order are discrete choices; set-points are sampled
  by streams. When the oven drifts, the plan is repaired by reusing stream
  certificates or the discrete skeleton.

![Gantt chart of one disturbed episode](results/gantt_demo.png)

*One episode under high disturbances: a raw-material shortage, a slow CNC and
breakdowns of `cnc1` and `oven1`. Top: executing the original plan.
Bottom: threshold-triggered replanning. At t≈34 s the accumulated delays
(including the shortage of `p3`) push the predicted makespan more than 5 %
past the reference. The controller replans, keeps working through both
breakdowns and finishes 17 s earlier (121 s vs 138 s).*

---

## The cell

| Resource | Role |
|---|---|
| `buffer`, `cnc-st`, `oven-st`, `storage` | locations, linked by travel times of 3–6 s |
| `agv1`, `agv2` | carry one part at a time between locations |
| `arm-cnc`, `arm-oven` | fixed arms that load and unload machines |
| `cnc1`, `cnc2` | machining, part-specific durations |
| `oven1` | heat treatment, part-specific durations |

Each part goes `raw → machined → treated → stored`. A 4-part instance needs about
70 durative actions. The domain ([pddl/domain.pddl](pddl/domain.pddl)) uses
PDDL 2.1 durative actions with `at start` / `over all` / `at end` conditions and
numeric functions for durations. Replanning problems also use PDDL 2.2 timed
initial literals. The files are standard PDDL: PlanSys2 loads the same domain unchanged in
Module A.

## Architecture

```
                 ┌───────────────────────────────────────────────┐
  PDDL domain ──►│ grounding.py   typed grounding, bitset states │
  PDDL problem ─►│ planner.py     temporal planner (see below)   │
                 │ engine.py      action elimination (post-proc.) │
                 └──────────────────────┬────────────────────────┘
                                        │ plan
 world.py (seeded disturbances)         ▼
  duration noise, machine slowdowns,  engine.py: discrete-event executor
  breakdowns + repairs,      ───────► dispatch, invariants, abort + rollback
  material shortages + restock          │ tick reports
                                        ▼
                         controller.py: monitor + trigger + replanner
                           • learns machine slowdowns online
                           • predicts the current plan's finish (engine clone)
                           • trigger policy: when to replan?
                           • snapshot → new PDDL problem → plan → adopt?
```

### Temporal planner ([replancell/planner.py](replancell/planner.py))
A forward-chaining **decision-epoch** planner, the same state model used by
Temporal Fast Downward and SAPA. A state holds the true facts, the current time,
the running actions with their end times and the pending timed literals.
Successors either *start* an applicable action (at-start and over-all conditions
must hold, and it must not break a running action's invariant) or *advance* to
the next event (action end or timed literal). The search is greedy best-first on
the **FF heuristic** over the delete- and time-relaxed task, plus a time-weight
term. It prefers **helpful actions** (actions of the relaxed plan) and keeps the
other successors as a completeness fallback. A small portfolio of time weights
runs with *expansion* limits, not time limits, so results are reproducible. The
plans are then shortened by **action elimination** (Nakhost & Müller).

Why a custom planner: OPTIC and TAMER have no native build for Apple Silicon,
and the RoboStack build of POPF crashes there on any domain. A self-contained
planner also makes the replanning loop easy to instrument (node counts,
latency). The domain stays plain PDDL. In Module A, the planner bundled with
PlanSys2 (Kairos) solves it in 0.1 s, but its plans are about twice as long
(203 s vs 107 s for 4 parts).

### Executor ([replancell/engine.py](replancell/engine.py))
A pending step starts as soon as its conditions hold, as long as it does not
delete a fact needed by an *earlier* pending step. Shared resources therefore keep
the order the plan intended, while independent steps run early. This is close to
how PlanSys2 executes dependency-ordered plans. When a world event breaks an
`over all` condition (for example, a machine fails mid-process), the action is
**aborted and its at-start effects are rolled back**, so the state stays
consistent, and the step is queued for retry.

### Replanning controller ([replancell/controller.py](replancell/controller.py))
At every decision point (an action ends, or a world event happens):

1. **Learn:** update a per-machine slowdown estimate from observed durations.
2. **Predict:** clone the engine and run the current plan forward with expected
   durations and only the events known so far (announced repairs and restocks).
   The output is a predicted makespan, or "plan invalid".
3. **Trigger:** the policy decides whether to replan (strategies below).
4. **Snapshot → PDDL:** build a new problem from the current state. Facts true
   now become `:init`. **Running actions are committed**: their at-end effects
   become timed initial literals at their expected end. Known repairs and
   restocks become timed literals too. Durations use the learned estimates.
   (`scripts/demo_episode.py` writes these problems to disk.)
5. **Plan, post-process, adopt:** the new plan is adopted only if it is
   predicted to beat continuing with the current one. This hysteresis keeps the
   plan from changing without benefit.

| Strategy | Replans when… |
|---|---|
| `no-replan` | never. The executor only waits and retries (baseline). |
| `event` | a breakdown, a shortage or an aborted action occurs |
| `threshold-15` / `threshold-5` | the predicted makespan exceeds the reference by >15 % / >5 %, or the plan is invalid |
| `always` | any action deviates by >1 s from its expected duration, or any event occurs |

### Disturbances ([replancell/world.py](replancell/world.py))
Each world is a seeded draw that depends only on the seed and the severity,
**never on the strategy**. All strategies therefore face the same world (common
random numbers), which allows paired comparisons. Duration noise is keyed on
(action, occurrence), not on time, so the same work gets the same noise.

| Severity | duration noise σ (log) | P(machine slowdown ×1.3–2.0) | E[# breakdowns] (10–25 s repair) | P(material shortage) |
|---|---|---|---|---|
| low | 0.05 | 0.15 | 0.5 | 0.25 |
| medium | 0.10 | 0.30 | 1.0 | 0.50 |
| high | 0.20 | 0.50 | 2.0 | 0.90 |

## Metrics
* **Makespan overhead**: executed makespan / nominal (undisturbed) makespan − 1.
* **Replanning latency**: wall-clock time per replanning call (grounding,
  search, action elimination and prediction of candidates).
* **Replan calls / adopted replans**: how often the trigger fires and how often
  a new plan is actually adopted.
* **Plan stability**: the multiset distance |old remaining actions Δ new plan|
  per adopted replan, normalized by the total number of actions (Fox et al., 2006).
* **Success**: all parts stored within 6× the nominal makespan.

## Results

**Setup:** 3 problem instances (4 parts each, nominal makespan 104–117 s) ×
30 disturbance seeds × 3 severities × 5 strategies = 1,350 episodes, all
deterministic. Full tables are in [results/summary.md](results/summary.md) and
raw data in [results/episodes.csv](results/episodes.csv) and
[results/replans.csv](results/replans.csv). All strategies stored every part in
every episode (100 % success).

![Makespan overhead](results/fig_overhead.png)

**Paired difference in overhead vs `no-replan`** (percentage points, 95 %
bootstrap CI over the 90 worlds of each severity, pairs resampled):

| severity | event | threshold-15 | threshold-5 | always |
|---|---|---|---|---|
| low | −2.8 (−3.9, −1.8) | −1.4 (−2.3, −0.5) | −3.0 (−4.3, −1.8) | −5.7 (−7.2, −4.2) |
| medium | −5.3 (−6.8, −3.9) | −2.5 (−3.8, −1.4) | −5.3 (−6.8, −3.9) | −9.0 (−10.8, −7.3) |
| high | −7.9 (−10.4, −5.4) | −5.0 (−7.1, −3.2) | −7.5 (−9.7, −5.4) | −13.8 (−16.3, −11.5) |

![Trade-off](results/fig_tradeoff.png)

**What the experiments show**

1. **Replanning pays off, and more as disturbances grow.** Every strategy beats
   `no-replan` at every severity (all CIs exclude 0). Under high disturbances,
   `always` cuts the overhead from 27.5 % to 13.6 %.
2. **The trigger sets the cost.** `threshold-5` matches `event` in quality
   (−7.5 vs −7.9 pp under high disturbances) with about 35 % less planning time
   (3.2 vs 5.0 s per episode). `always` is the best schedule but spends 16 s of
   planning per episode on 12.4 calls. Compared with `threshold-5`, it buys
   6.4 pp (4.4, 8.4) for 12.9 s (11.6, 14.2) more planning per episode.
3. **Most replans are not adopted.** Under high disturbances `always` calls the
   planner 12.4 times per episode but adopts only 1.8 new plans. The predictive
   acceptance check prevents changing the plan when the new one is no better.
   This is cheap protection against over-replanning and plan churn.
4. **Replanning can hurt.** Under high disturbances, `event` is worse than
   `no-replan` in 13 of 90 worlds. A new plan that is optimal for what is known
   now can be hit by an unforeseen breakdown that the old plan would have
   avoided by luck. This variance argues for keeping the stability term.
5. **Each adopted replan changes about 21–31 % of the remaining actions**
   (normalized multiset distance). Adding a stability penalty to the planner is
   a natural next step.
6. **Latency.** Median about 1 s per call and p95 about 3–4.6 s (pure Python,
   with 8 episodes in parallel on one laptop). This is acceptable for a cell
   whose operations last 1–15 s, but it is the bottleneck for `always`.

![Latency](results/fig_latency.png)

## Reproduce

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q tests                      # 7 tests, ~1 min
.venv/bin/python scripts/demo_episode.py --world 1 --severity high
.venv/bin/python scripts/run_experiments.py --problems 3 --worlds 30 --workers 8
.venv/bin/python scripts/analyze.py --in results
```

Python ≥ 3.9. The only dependencies are numpy and matplotlib.

## Layout
```
pddl/domain.pddl           PDDL 2.1 domain of the cell
replancell/pddl.py         PDDL parser and problem writer
replancell/grounding.py    grounding to bitset tasks
replancell/planner.py      decision-epoch temporal planner (GBFS + FF + helpful actions)
replancell/engine.py       discrete-event executor, abort/rollback, action elimination
replancell/world.py        seeded disturbance model
replancell/controller.py   monitor, triggers, snapshot -> PDDL, closed loop
replancell/viz.py          Gantt charts
scripts/                   demo, batch experiments, statistical analysis
tests/                     unit and integration tests
results/                   CSVs, summary.md, figures
ros2/                      Module A: ROS 2 + PlanSys2 workspace (see ros2/README.md)
hybrid/                    Module B: PDDLStream, hybrid replanning of the oven (see hybrid/README.md)
```

## Limitations and next steps
* The planner is satisficing, not makespan-optimal. Some of the replanning gain
  can come from the replanner finding a better schedule than the initial plan,
  not only from reacting to disturbances (a few episodes finish *below* the
  nominal makespan). A makespan-optimal planner would separate the two effects.
* Latencies were measured while 8 episodes ran in parallel, so they are pessimistic.
* Timing uses the controller's predictions. Planning latency is measured but not
  charged to simulated time, since the cell keeps running while the planner thinks.
* **Module A** is done ([ros2/README.md](ros2/README.md)). It also measures what this
  model leaves out: dispatch delays, and plans that go stale while the planner thinks.
* **Module B** is done ([hybrid/README.md](hybrid/README.md)). It covers the oven
  station alone; joining it with the cell plan (the oven's treatment times feeding
  the temporal planner) is the natural next step.
