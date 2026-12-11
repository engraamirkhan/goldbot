- Learning-job output contract, review round 1 (SRE, trading-safety): `learning_jobs` is its own health check (told
  on Telegram, NOTIFY_ON_WARN) and `feedback_loop` is back to its old writers, so a standing learning-jobs FAIL never
  hides a later feedback_loop FAIL; the daily `ci-loop` issue carries both. recalibrate's `{}` (no champion or
  challenger) is WARN `not_started no champion/challenger`, not an immediate FAIL; only results carrying
  `output_contract` are judged, so a pre-contract result does not fire on the first pass after deploy. The scheduler
  calls the job alone in its try and marks the result in a separate one (a NaN count reads 0; a failed mark keeps
  the run ok). A nightly_costs run for a market-closed UTC day (weekend, CME metals holiday incl. 24-25 Dec) does not
  advance the streak. RUNBOOK "Learning jobs": known gap until G3 2027-01-15 vs a new failure, self_retrain FAIL on
  its third weekly WARN, deploy-day alerts.
