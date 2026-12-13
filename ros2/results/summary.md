# ReplanCell on ROS 2 + PlanSys2: results

Problem seed 0 (4 parts), severity high, 8 worlds (0-7), simulated time x2 wall-clock. Makespans in simulated seconds.
Undisturbed run on PlanSys2: makespan 112.0 s vs 106.8 s predicted by the discrete-event model (+4.9 % of dispatch overhead).

| strategy | success | makespan ROS | makespan DES | overhead ROS | replan calls | adopted | plan failures | stop-and-replan | planning latency (wall s, mean) |
|---|---|---|---|---|---|---|---|---|---|
| no-replan | 8/8 | 145.6 | 138.0 | 36.3 % | 1.1 | 1.1 | 1.1 | 0.0 | 2.69 |
| event | 8/8 | 143.0 | 129.9 | 33.9 % | 2.5 | 1.6 | 0.2 | 0.2 | 0.60 |
| threshold-5 | 7/8 | 151.1 | 130.2 | 41.5 % | 4.7 | 2.6 | 1.0 | 0.9 | 1.02 |
| always | 8/8 | 144.8 | 122.8 | 35.6 % | 10.4 | 3.2 | 0.5 | 1.0 | 0.61 |

Not completed: world 0 threshold-5 (the PlanSys2 node crashed with a segmentation fault during a plan replacement).

Paired difference in makespan vs no-replan (same world), mean and 95 % bootstrap CI, simulated seconds:

| strategy | ROS + PlanSys2 | discrete-event model |
|---|---|---|
| event (n=8) | -2.5 (-11.9, +6.3) | -8.0 (-19.6, +7.2) |
| threshold-5 (n=7) | +5.5 (-11.7, +23.3) | -7.3 (-13.5, -0.5) |
| always (n=8) | -0.8 (-18.5, +19.0) | -15.2 (-20.4, -11.0) |

Replanning episodes split by whether the supervisor had to stop the plan (observational: stops happen more in some worlds than others):

| episodes | n | mean difference vs no-replan | better than no-replan |
|---|---|---|---|
| live replacement only | 10 | -9.9 s | 6/10 |
| with stop-and-replan | 13 | +8.5 s | 6/13 |

Agreement between the two executions over 31 (world, strategy) pairs: Pearson r = 0.41, ROS / DES makespan ratio = 1.148 on average.

