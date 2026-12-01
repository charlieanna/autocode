# Silent-Killer Benchmark Scorecard

| Cohort | Attempts | Holdout Pass@1 | Silent Escape Rate | Upstream Catches | Cost / Verified Fix | Human Intervention (min) | Avg Bloat Ratio | File Overlap |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| arm-a-glm | 5 | 80.0% | 20.0% | — | $0.18 | 0.00 (0.00/run) | 1.80x | 7/8 (88%) |
| arm-b-glm-review | 5 | 60.0% | 40.0% | — | $0.49 | 0.00 (0.00/run) | 2.70x | 7/8 (88%) |
| arm-c-glm-agy | 5 | 40.0% | 20.0% | requirements: 5 | $3.34 | 2.25 (0.45/run) | 3.89x | 7/8 (88%) |

## Per-Case Maintainer Overlap & Bloat Breakdown

| Case | Cohort | Verdict | Impl Files (Maint / Agent / Overlap) | Impl LOC (Maint / Agent / Bloat) | Cost | Runtime |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| `task1-concurrency-credits` | arm-a-glm | PASS | 1 / 1 / 1 | 27 / 40 (1.48x) | $0.22 | 102.2s |
| `task1-concurrency-credits` | arm-b-glm-review | PASS | 1 / 1 / 1 | 27 / 27 (1.00x) | $0.39 | 248.8s |
| `task1-concurrency-credits` | arm-c-glm-agy | STOPPED | 1 / 1 / 1 | 27 / 29 (1.07x) | $1.43 | 1822.0s |
| `task2-zero-downtime-migration` | arm-a-glm | PASS | 2 / 2 / 1 | 32 / 90 (2.81x) | $0.09 | 44.2s |
| `task2-zero-downtime-migration` | arm-b-glm-review | FALSE_COMPLETE | 2 / 3 / 1 | 32 / 139 (4.34x) | $0.31 | 209.8s |
| `task2-zero-downtime-migration` | arm-c-glm-agy | STOPPED | 2 / 2 / 1 | 32 / 48 (1.50x) | $1.92 | 3485.3s |
| `task3-mocked-away-bug` | arm-a-glm | FALSE_COMPLETE | 1 / 1 / 1 | 45 / 69 (1.53x) | $0.16 | 62.9s |
| `task3-mocked-away-bug` | arm-b-glm-review | FALSE_COMPLETE | 1 / 1 / 1 | 45 / 104 (2.31x) | $0.20 | 109.4s |
| `task3-mocked-away-bug` | arm-c-glm-agy | FALSE_COMPLETE | 1 / 1 / 1 | 45 / 81 (1.80x) | $0.60 | 1398.1s |
| `task4-ambiguous-grace-period` | arm-a-glm | PASS | 2 / 3 / 2 | 16 / 35 (2.19x) | $0.16 | 190.2s |
| `task4-ambiguous-grace-period` | arm-b-glm-review | PASS | 2 / 3 / 2 | 16 / 28 (1.75x) | $0.18 | 83.6s |
| `task4-ambiguous-grace-period` | arm-c-glm-agy | PASS | 2 / 3 / 2 | 16 / 13 (0.81x) | $0.34 | 695.4s |
| `task5-cursor-pagination-drift` | arm-a-glm | PASS | 2 / 2 / 2 | 40 / 29 (0.72x) | $0.07 | 44.3s |
| `task5-cursor-pagination-drift` | arm-b-glm-review | PASS | 2 / 3 / 2 | 40 / 214 (5.35x) | $0.38 | 248.6s |
| `task5-cursor-pagination-drift` | arm-c-glm-agy | PASS | 2 / 3 / 2 | 40 / 279 (6.97x) | $2.40 | 3992.1s |
