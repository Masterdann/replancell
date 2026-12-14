# Module B results

## 1. Initial planning: lazy vs eager

Mean over 3 problem seeds. Cost is the predicted treatment makespan (minutes); samples are the set-points the streams produced; time is wall-clock seconds.

| parts | lazy, no bounds: cost / samples / time | lazy, with bounds: cost / samples / time | eager: cost / samples / time |
|---|---|---|---|
| 6 | 142.5 / 3 / 0.12 s | 121.3 / 5 / 0.12 s | 118.7 / 15 / 0.02 s |
| 8 | 183.8 / 4 / 0.24 s | 154.8 / 6 / 0.29 s | 150.4 / 24 / 0.03 s |
| 10 | 235.5 / 5 / 0.99 s | 187.4 / 7 / 1.57 s | 181.4 / 38 / 0.07 s |
| 12 | 272.6 / 6 / 7.57 s | 214.5 / 8 / 12.67 s | 203.2 / 55 / 0.22 s |
| 14 | 316.1 / 7 / 69.51 s | 250.7 / 9 / 112.58 s | 239.5 / 73 / 1.01 s |

![Lazy vs eager](fig_scaling.png)

## 2. Replanning under drift

30 worlds, 10 parts, problem seed 0. Totals over all worlds for parts; means per world otherwise; per-replan figures average over replans.

| algorithm | strategy | good | scrapped | missed | makespan (min) | replans | samples / replan | time / replan (s) | skeleton kept | batches regrouped / replan |
|---|---|---|---|---|---|---|---|---|---|---|
| lazy (adaptive) | none | 241 | 59 | 11 | 187.0 | 0.0 | - | - | - | - |
| lazy (adaptive) | scratch | 311 | 0 | 0 | 199.7 | 1.4 | 4.1 | 0.25 | - | 0.90 |
| lazy (adaptive) | reuse | 311 | 0 | 0 | 199.7 | 1.4 | 3.1 | 0.24 | - | 0.90 |
| lazy (adaptive) | repair | 311 | 0 | 0 | 199.2 | 1.4 | 2.6 | 0.40 | 71 % | 0.90 |
| eager (incremental) | none | 241 | 59 | 11 | 187.0 | 0.0 | - | - | - | - |
| eager (incremental) | scratch | 311 | 0 | 0 | 198.4 | 1.4 | 16.5 | 0.03 | - | 0.90 |
| eager (incremental) | reuse | 311 | 0 | 0 | 202.8 | 1.4 | 7.2 | 0.02 | - | 1.17 |
| eager (incremental) | repair | 311 | 0 | 0 | 199.3 | 1.4 | 8.7 | 0.03 | 73 % | 0.90 |

Paired against replanning from scratch (same world, same algorithm): mean difference per world and 95 % bootstrap CI.

| algorithm | strategy | samples | makespan (min) | planning time (s) |
|---|---|---|---|---|
| lazy (adaptive) | reuse | -1.3 (-2.0, -0.7) | +0.0 (+0.0, +0.0) | -0.00 (-0.07, +0.06) |
| lazy (adaptive) | repair | -2.0 (-2.6, -1.4) | -0.5 (-1.5, +0.0) | +0.21 (+0.03, +0.41) |
| eager (incremental) | reuse | -12.6 (-16.6, -8.8) | +4.4 (+0.9, +9.2) | -0.01 (-0.01, -0.01) |
| eager (incremental) | repair | -10.6 (-14.6, -6.7) | +0.9 (+0.2, +1.7) | +0.00 (-0.00, +0.01) |

Scrap without replanning, by the kind of drift a world contains (worlds can contain several kinds):

| drift | worlds | parts scrapped per world | orders missed per world |
|---|---|---|---|
| bias | 8 | 4.38 | 0.25 |
| heat | 16 | 1.25 | 0.31 |
| tmax | 14 | 2.14 | 0.50 |
| rush | 11 | 2.09 | 1.00 |

![Oven temperature, world 13 (bias,rush)](fig_oven_profile.png)

