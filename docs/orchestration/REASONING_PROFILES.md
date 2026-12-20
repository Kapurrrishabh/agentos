# Reasoning Profiles

`backend/app/orchestration/reasoning.py` defines four execution-strategy profiles controlling call budgets, delegation depth, context size, and verification depth (without claiming to expose private model chain-of-thought):

| Profile | Max Calls | Depth | Research Queries | Context Budget | Review Policy | Opt-In |
| --- | --- | --- | --- | --- | --- | --- |
| `QUICK` | 2 | 1 | 1 | 1200 tok | `light_self_check` | No |
| `BALANCED` *(default)* | 6 | 2 | 3 | 2500 tok | `tests_and_targeted_review` | No |
| `DEEP` | 12 | 3 | 5 | 4000 tok | `independent_senior_review_and_full_tests` | No |
| `MAXIMUM` | 20 | 3 | 8 | 6000 tok | `multi_pass_independent_senior_review_and_extra_verification` | **Yes** (`explicit_maximum_opt_in=True`) |

All profiles enforce `max_coding_workers=1`, `max_inference_workers=1` (8 GB Mac), and `max_paid_spend_usd=0.0` by default.
