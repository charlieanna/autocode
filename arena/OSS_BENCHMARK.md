# Silent-Killer Benchmark Scorecard

| Cohort | Attempts | Holdout Pass@1 | Silent Escape Rate | Upstream Catches | Cost / Verified Fix | Human Intervention (min) | Avg Bloat Ratio | File Overlap |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| claude-single | 10 | 50.0% | 50.0% | — | $0.03 | 0.00 (0.00/run) | 0.94x | 9/14 (64%) |
| claude-autocode | 10 | 60.0% | 20.0% | plan_reviewer: 7, requirements: 3 | $7.48 | 1.00 (0.10/run) | 0.74x | 9/14 (64%) |

## Per-Case Maintainer Overlap & Bloat Breakdown

| Case | Cohort | Verdict | Impl Files (Maint / Agent / Overlap) | Impl LOC (Maint / Agent / Bloat) | Cost | Runtime |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| `attrs-pr-1593` | claude-autocode | PASS | 2 / 1 / 1 | 5 / 7 (1.40x) | $5.60 | 727.7s |
| `attrs-pr-1593` | claude-single | PASS | 2 / 1 / 1 | 5 / 7 (1.40x) | $0.01 | 54.1s |
| `chi-pr-1029` | claude-autocode | PASS | 1 / 1 / 0 | 8 / 6 (0.75x) | $2.23 | 573.8s |
| `chi-pr-1029` | claude-single | PASS | 1 / 1 / 0 | 8 / 9 (1.12x) | $0.01 | 88.8s |
| `cli-pr-14648` | claude-autocode | FAIL | 1 / 1 / 1 | 27 / 10 (0.37x) | $4.09 | 993.9s |
| `cli-pr-14648` | claude-single | PASS | 1 / 1 / 1 | 27 / 13 (0.48x) | $0.01 | 51.8s |
| `click-pr-3884` | claude-autocode | FALSE_COMPLETE | 1 / 1 / 1 | 25 / 16 (0.64x) | $3.91 | 797.5s |
| `click-pr-3884` | claude-single | FALSE_COMPLETE | 1 / 1 / 1 | 25 / 19 (0.76x) | $0.02 | 59.7s |
| `client-golang-pr-2229` | claude-autocode | PASS | 1 / 1 / 1 | 17 / 4 (0.24x) | $6.46 | 1883.1s |
| `client-golang-pr-2229` | claude-single | PASS | 1 / 1 / 1 | 17 / 8 (0.47x) | $0.01 | 65.7s |
| `cobra-pr-2356` | claude-autocode | PASS | 1 / 1 / 1 | 5 / 2 (0.40x) | $3.15 | 650.5s |
| `cobra-pr-2356` | claude-single | PASS | 1 / 1 / 1 | 5 / 6 (1.20x) | $0.01 | 43.0s |
| `httpx-pr-3187` | claude-autocode | PASS | 1 / 1 / 1 | 36 / 4 (0.11x) | $3.66 | 665.3s |
| `httpx-pr-3187` | claude-single | FALSE_COMPLETE | 1 / 1 / 1 | 36 / 15 (0.42x) | $0.01 | 57.8s |
| `rich-pr-4076` | claude-autocode | STOPPED | 2 / 1 / 0 | 9 / 5 (0.56x) | $7.57 | 2121.2s |
| `rich-pr-4076` | claude-single | FALSE_COMPLETE | 2 / 1 / 0 | 9 / 7 (0.78x) | $0.02 | 82.9s |
| `sqlc-pr-4390` | claude-autocode | FALSE_COMPLETE | 2 / 1 / 1 | 24 / 7 (0.29x) | $2.93 | 904.2s |
| `sqlc-pr-4390` | claude-single | FALSE_COMPLETE | 2 / 1 / 1 | 24 / 8 (0.33x) | $0.01 | 74.0s |
| `tenacity-pr-653` | claude-autocode | PASS | 2 / 2 / 2 | 25 / 38 (1.52x) | $5.27 | 1748.5s |
| `tenacity-pr-653` | claude-single | FALSE_COMPLETE | 2 / 2 / 2 | 25 / 23 (0.92x) | $0.02 | 67.7s |
