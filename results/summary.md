# ReplanCell: results

90 disturbed worlds per severity (problem instances x disturbance seeds); every strategy faces the same worlds.
Overhead = executed makespan / nominal makespan - 1. CIs: 95% bootstrap over worlds (10,000 resamples).

## Summary per severity and strategy

| severity | strategy | success | overhead % (95% CI) | replan calls | adopted | mean latency (ms) | p95 latency (ms) | planning time / episode (s) | plan distance per adopted replan |
|---|---|---|---|---|---|---|---|---|---|
| low | no-replan | 100% | 8.0 (5.5, 10.8) | 0.0 | 0.0 | 0 | 0 | 0.00 | 0.00 |
| low | event | 100% | 5.1 (2.7, 7.8) | 0.8 | 0.4 | 1840 | 4252 | 1.53 | 0.31 |
| low | threshold-15 | 100% | 6.6 (4.6, 9.0) | 0.2 | 0.1 | 1845 | 3405 | 0.39 | 0.21 |
| low | threshold-5 | 100% | 5.0 (2.9, 7.5) | 0.7 | 0.3 | 1411 | 3084 | 0.94 | 0.28 |
| low | always | 100% | 2.3 (-0.1, 5.0) | 2.1 | 0.7 | 1065 | 3108 | 2.27 | 0.28 |
| medium | no-replan | 100% | 14.2 (11.5, 17.1) | 0.0 | 0.0 | 0 | 0 | 0.00 | 0.00 |
| medium | event | 100% | 9.0 (6.6, 11.5) | 1.6 | 0.6 | 1834 | 3944 | 2.89 | 0.29 |
| medium | threshold-15 | 100% | 11.7 (9.6, 14.1) | 0.5 | 0.2 | 1468 | 3108 | 0.72 | 0.28 |
| medium | threshold-5 | 100% | 8.9 (6.5, 11.4) | 1.3 | 0.5 | 1350 | 3292 | 1.80 | 0.28 |
| medium | always | 100% | 5.3 (2.7, 8.1) | 5.7 | 1.1 | 1099 | 3071 | 6.25 | 0.27 |
| high | no-replan | 100% | 27.5 (23.8, 31.3) | 0.0 | 0.0 | 0 | 0 | 0.00 | 0.00 |
| high | event | 100% | 19.6 (16.2, 23.1) | 2.6 | 1.0 | 1902 | 4637 | 4.99 | 0.29 |
| high | threshold-15 | 100% | 22.4 (19.3, 25.7) | 1.1 | 0.5 | 1460 | 3519 | 1.54 | 0.27 |
| high | threshold-5 | 100% | 20.0 (16.6, 23.5) | 2.4 | 0.8 | 1313 | 3495 | 3.20 | 0.27 |
| high | always | 100% | 13.6 (9.9, 17.6) | 12.4 | 1.8 | 1299 | 3729 | 16.09 | 0.26 |

## Paired bootstrap: overhead difference vs no-replan (percentage points)

Negative = the strategy finishes earlier than never replanning on the same world.

| severity | strategy | mean diff | 95% CI | P(diff < 0) | worlds where it wins / loses |
|---|---|---|---|---|---|
| low | event | -2.82 | (-3.91, -1.81) | 1.000 | 29 / 2 |
| low | threshold-15 | -1.36 | (-2.34, -0.53) | 1.000 | 8 / 1 |
| low | threshold-5 | -2.97 | (-4.28, -1.80) | 1.000 | 21 / 1 |
| low | always | -5.65 | (-7.18, -4.24) | 1.000 | 50 / 2 |
| medium | event | -5.28 | (-6.78, -3.89) | 1.000 | 51 / 2 |
| medium | threshold-15 | -2.49 | (-3.80, -1.36) | 1.000 | 19 / 0 |
| medium | threshold-5 | -5.32 | (-6.81, -3.93) | 1.000 | 42 / 0 |
| medium | always | -8.95 | (-10.80, -7.25) | 1.000 | 70 / 3 |
| high | event | -7.88 | (-10.41, -5.43) | 1.000 | 51 / 13 |
| high | threshold-15 | -5.02 | (-7.11, -3.21) | 1.000 | 32 / 7 |
| high | threshold-5 | -7.48 | (-9.71, -5.40) | 1.000 | 46 / 9 |
| high | always | -13.83 | (-16.33, -11.45) | 1.000 | 75 / 7 |

## Paired bootstrap: threshold-5 vs always

Does replanning on every deviation buy anything over a 5% makespan threshold?

| severity | overhead diff (pp) 95% CI | planning-time diff (s/episode) 95% CI |
|---|---|---|
| low | +2.68 (+1.71, +3.72) | -1.33 (-1.73, -0.97) |
| medium | +3.63 (+2.52, +4.85) | -4.46 (-5.04, -3.89) |
| high | +6.35 (+4.43, +8.38) | -12.90 (-14.24, -11.61) |

