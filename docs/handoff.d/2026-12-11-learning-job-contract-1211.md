- Learning-job output contract (plan 2026-12-11 lane 2, ml-proposal section 5; goldbot/ops/learning_contract.py):
  "a result that publishes 0 / writes 0 rows / changes 0 weights, or has any not_started, is WARN; 3 consecutive
  WARNs or an empty result is FAIL; a job still scheduled after its spec is closed is FAIL". Judged jobs:
  nightly_costs (bandit/broker weights), recalibrate, self_retrain; the geo-v1 fine-tune joins by returning
  `rows_in`, `weights_changed`, `published`, `not_started` and an entry in LEARNING_JOBS. The scheduler stores each
  run's mark (status, what was zero, streak, since) in its result under `output_contract`. Surfaced as the
  `learning_jobs` line of health `feedback_loop` (and the daily `ci-loop` issue) and the findings row
  LEARNING-JOBS-PRODUCE (`learning_jobs_produce`). Expected after deploy: feedback_loop WARN on self_retrain
  (published 0) until a model serves, FAIL from its third such run; recalibrate FAILs at once if it still returns `{}`
  (no champion or challenger).
- rl_shadow, rl_targets and rl_update are unscheduled (rl-v1 closed by dependency 2026-12-05,
  docs/research/prereg-2026-11-30-rl-v1.md): out of JOBS and the scheduler settings, code kept. A closed spec back in
  JOBS fails tests/test_learning_contract.py and health. `rl_chain` is absent while no chain job is scheduled.
