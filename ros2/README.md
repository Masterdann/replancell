# Module A: ReplanCell on ROS 2 + PlanSys2

The core of ReplanCell studies *when* to replan in a discrete-event model of
the cell. This module closes the loop on a real robotics stack: the same
domain, problems, disturbances and replanning controller, executed by
**PlanSys2** (ROS 2 Humble) through behaviour trees and action performers.

The question it answers: does the controller keep its benefit when execution
has real dispatch delays, planning takes wall-clock time, and the executor
has its own semantics for replacing a plan while it runs?

## Architecture

```
               ┌───────────────────────── PlanSys2 ─────────────────────────┐
               │ domain expert   problem expert   planner (Kairos)  executor │
               └──────▲───────────────▲──────────────────────────▲─────┬────┘
   replanning problem │      knowledge│                ExecutePlan│     │ /actions_hub
                      │               │ (machine-up, part-at,     │     ▼
┌─────────────────────┴──┐            │  timed repairs)    ┌──────┴──────────────┐
│ replan_supervisor (Py) │            │                    │ cell_performers (C++)│
│  core Controller:      │            │                    │ 24 ActionExecutor-   │
│  triggers, prediction, │            │                    │ Clients, thin proxies│
│  snapshot + TILs,      │            │                    └──────┬──────▲────────┘
│  ReplanCell planner    │            │                    /cell/cmd     │ /cell/done
└──────────▲─────────────┘     ┌──────┴───────────────────────────▼──────┴───────┐
           └── /cell/events ───┤ cell_sim (Py): true durations, breakdowns,      │
                               │ repairs, shortages (core World, same seeds)     │
                               └─────────────────────────────────────────────────┘
```

| Package | Language | Role |
|---|---|---|
| `replancell_performers` | C++ | One executable with 24 `plansys2::ActionExecutorClient` nodes (3 per action type). Each one forwards its action to the cell and reports success or failure when the cell says so. |
| `replancell_ros/cell_sim` | Python | The physical cell. It owns the ground truth that PlanSys2 does not see (`replancell.world`, same seeds as the core experiments). It keeps the PlanSys2 knowledge base in step with the world. |
| `replancell_ros/supervisor` | Python | Monitoring and replanning. It reuses `replancell.controller` unchanged: learned slowdowns, plan prediction, triggers, snapshot problem with timed initial literals, and the acceptance test. |
| `config/plansys2_params.yaml` | | PlanSys2 settings, such as `restore_at_start_effects` for aborted actions. |

## How replanning maps onto PlanSys2

PlanSys2 4.0 (the RoboStack build) can **replace a plan while it runs**.
Running actions that appear in the new plan keep going, and the others are
cancelled with their at-start effects taken back. ReplanCell uses this as
follows.

1. **Consistent snapshot.** The supervisor reads the executor's *replanning
   problem*. That is the state before the at-start effects of the running
   actions, and the execution thread computes it, so it is consistent. The
   running actions are those whose start happened and whose end did not.
   Their starts are applied on top, which is how the core engine represents
   a running action.
2. **Commitment.** In the snapshot problem, the at-end effects of the running
   actions become timed initial literals. They are placed at the expected end,
   using the slowdowns learned so far. The ReplanCell planner solves it.
3. **Replacement.** The new plan starts with the running actions at time 0,
   with what is left of their duration. PlanSys2 recognises them, and its
   trace shows `REPLAN: going on: …`.
4. **Known futures are timed facts.** When a machine breaks down, the cell
   tells the problem expert when it will be repaired, as a timed initial
   literal (`(at 12.5 (machine-up cnc1))`). PlanSys2 applies it by itself when
   it is due and accepts plans that rely on it. Part restocks are handled the
   same way. Plans can therefore schedule work on a machine that is down now.

### What the real loop adds to the model

These problems do not exist in the discrete-event model, where planning is
instantaneous. Here they show up, and each one has a mechanism:

| Problem | Mechanism |
|---|---|
| The executor's feedback lags behind its knowledge base by a few ms, so a mirror built from feedback alone was inconsistent. | Snapshot from the executor's replanning problem, plus a guard against stale feedback (a running action must be startable in that state). |
| The cell moves on while the planner thinks, so the plan arrives stale. | After planning, the snapshot is taken again. If it changed, the supervisor plans again, up to 3 attempts. If the cell is still faster than the planner, it uses **stop-and-replan**: cancel, let PlanSys2 take back the starts, and plan from that stable state. |
| An action starts in the old plan in the milliseconds between the last check and the arrival of the new plan. The executor then waits for its start again. | The supervisor checks, against the cell's own record of running actions, that every running action shows as executing in the new plan. Otherwise it falls back to stop-and-replan. |
| A restock was applied twice, once by the timed fact and once by the simulator. In between, an AGV had loaded the part, so a "phantom" part reappeared in the buffer and every later plan tried to load it. | Once a timed fact is announced, it is the only source of that fact. The cell tolerates PlanSys2's clock firing it a few ms early. |
| Rarely, the executor pairs an action that just started in the old plan with a *pending* one of the new plan and applies its effects wrongly. A part then vanishes from the knowledge base. | **Knowledge resync.** The cell tracks its true state from what physically happened, like sensors. When the supervisor sees an inconsistency (two snapshots in a row with no plan at all, or no plan after a failure), it stops and the cell rewrites PlanSys2's knowledge: true facts plus pending repairs and restocks as timed facts. A test hook (`force_resync_at:=<t>`) exercises this path. |
| The executor can wait forever for a requirement that will not come back. | Watchdog: if nothing executes or changes for 5 s and no repair or restock is awaited, the supervisor stops and replans. |
| After a failure, a part can be trapped in a broken machine. The plan then has to wait for the announced repair, which the heuristic does not see, so the fast search fails. | Rescue portfolio: 10× the search budget, used only when the current plan cannot go on. |
| When an action fails, PlanSys2 aborts the whole plan. | Every strategy replans after a failure. In this module, "no-replan" therefore means *replan only when execution fails*, a stronger baseline than in the core. |

## Results

33 episodes: one undisturbed run plus 8 worlds × 4 strategies, at severity
high on problem 0 (4 parts). They are the same worlds, with the same seeds, as
in the core experiment, so every ROS episode has a discrete-event twin. Full
numbers are in [results/summary.md](results/summary.md).

![Gantt of two PlanSys2 executions of world 1](results/gantt_ros.png)

| strategy | completed | makespan, PlanSys2 | makespan, discrete-event | replan calls | adopted | stop-and-replan |
|---|---|---|---|---|---|---|
| no-replan* | 8/8 | 145.6 s | 138.0 s | 1.1 | 1.1 | 0.0 |
| event | 8/8 | 143.0 s | 129.9 s | 2.5 | 1.6 | 0.2 |
| threshold-5 | 7/8 | 151.1 s | 130.2 s | 4.7 | 2.6 | 0.9 |
| always | 8/8 | 144.8 s | 122.8 s | 10.4 | 3.2 | 1.0 |

\* Here it replans only after execution fails (see above).

**What carries over and what does not**

1. **The pipeline is sound.** 32 of 33 episodes complete. The one that does
   not (world 0, threshold-5) ended because the PlanSys2 node itself crashed
   with a segmentation fault during a plan replacement. Without disturbances,
   PlanSys2 executes the 75-action plan in 112.0 s against the 106.8 s
   predicted by the model. That 4.9 % is the cost of dispatching each action
   through behaviour trees and performers.
2. **The gain from replanning mostly does not carry over.** In the
   discrete-event model, `always` saves 15 s against no-replan (95 % CI −20 to
   −11). On PlanSys2 the paired differences are −2.5 s (event), +5.5 s
   (threshold-5) and −0.8 s (always), and every confidence interval contains 0.
   The two executions agree only weakly episode by episode (r = 0.41).
   Execution in the real stack is 15 % slower on average.
3. **The reason is the cost of switching plans.** Replanning episodes that
   switched plans live, with running actions kept, beat no-replan by 9.9 s on
   average (n = 10). Episodes where the supervisor had to stop the plan were
   8.5 s worse (n = 13). Stopping interrupts running actions, and planning
   latency then delays a stopped cell. This comparison is observational: stops
   are more common in some worlds than in others.
4. **Implication.** With a real executor, a replanning policy has to account
   for the cost of the switch itself, not only for the predicted makespan of
   the new plan. Two directions follow: a planner fast enough that snapshots
   do not go stale (in C++, or with an anytime search), and an acceptance test
   that charges for the actions a stop would interrupt.

![Makespan per episode, discrete-event model vs PlanSys2](results/fig_sim_vs_ros.png)

## Reproduce

The environment is [pixi](https://pixi.sh) with
[RoboStack](https://robostack.github.io). It brings ROS 2 Humble, PlanSys2 4.0,
compilers and colcon, natively on macOS (arm64) and Linux (x86-64, aarch64).
It needs no Docker and no system ROS.

```bash
cd ros2
pixi install                      # ROS 2 Humble + PlanSys2 from RoboStack
./build.sh                        # colcon build of the two packages
./run.sh ros2 launch replancell_ros cell.launch.py severity:=high world_seed:=1 strategy:=threshold-5
python3 scripts/run_batch.py --worlds 0-7 --nominal     # 33 episodes, about 45 min
../.venv/bin/python scripts/analyze_ros.py              # summary.md + figures (core venv)
```

Launch arguments: `strategy` (`no-replan`, `event`, `threshold-5`,
`threshold-15`, `always`), `severity`, `world_seed`, `problem_seed`,
`n_parts`, `time_scale` (simulated seconds per wall-clock second, default 2),
`initial_planner` (`replancell` or `kairos`), `output` (JSONL) and
`dump_dir` (snapshots and plans sent, for debugging).

`build.sh` and `run.sh` work through a space-free symlink when the checkout
path contains spaces, because the ROS 2 setup scripts break on such paths.

## Limitations

- **Time scale.** Episodes run at ×2 to keep the experiment short. Planning
  latency is wall-clock, so it weighs twice as much in simulated time as it
  would on a real cell.
- **Performers are proxies.** There is no motion planning, no grasping and no
  physics simulation. The cell model decides durations and failures, so the
  comparison with the core isolates the execution stack.
- **Sample size.** There are 8 worlds per strategy, against 90 in the core
  experiment. The confidence intervals are correspondingly wide, and the
  analysis of stop-and-replan is observational.
- **PlanSys2 4.0 edge cases.** The node crashed once (1 of 33 episodes). The
  executor also sometimes mishandles an action that starts while a plan is being
  replaced, which the knowledge resync covers. Both would be worth reporting
  upstream with a minimal reproduction.
- **Kairos** (the planner bundled with PlanSys2) solves the 4-part problem in
  about 0.1 s, against 3–9 s for ReplanCell's offline initial plan. Its plan
  has 109 actions and a makespan of about 203 s, against 75 actions and
  107 s, and PlanSys2 executes it in 214 s against 112 s. It can produce the
  initial plan (`initial_planner:=kairos`), but
  replanning always uses the ReplanCell planner, because that is where plan
  quality and committed running actions matter.
