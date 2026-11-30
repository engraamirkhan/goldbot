- 2026-11-30 run-job and honest learner checks (CTO red-team item 2, R194). `sudo systemctl start
  goldbot-run-job@<job>` (oneshot unit, the scheduler's user, directory, environment and write paths, nice 10; another
  slot: the systemd-run line in RUNBOOK "Re-running a scheduled job") runs one scheduled job now through the
  scheduler's run record and a per-job flock (state/.job-<fn>.lock) the service also takes. Refused (exit 2): a job off
  the allowlist (tournament, saturday_retrain, research_director: population.json is held by the service;
  recalibrate, drift_watch), --force-rerun of self_retrain/discovery_nightly/monthly_walkforward (no K row), root or a
  user not owning state/aux.db, a directory without the scheduler's aux.db rows, another job mid-run or 00:55-04:10
  UTC (unless --concurrent), the lock held, a time off schedule, a future/older/succeeded slot. The scheduler saves only
  the jobs it changed (its heartbeat never overwrites a run-job record), logs a held lock once per hold, and a lock it
  cannot open WARNs once and shows as health `scheduler:lock`. goldbot-deploy waits while a run-job unit is active or
  a job lock is held. Health: learning:exploration_weights is judged against nightly_costs (its writer, Mon-Fri 23:10)
  and every learner's clock counts from its job's slots (no Monday "2.1 d" WARN; a long weekend never FAILs a weekday
  job; weekly jobs still FAIL 48 h after due); watch:drift_watch WARNs "blind: PSI not computed for <model>".
  Install the new unit on the brain (`install -m 644 goldbot/ops/linux/systemd/goldbot-run-job@.service
  /etc/systemd/system/ && systemctl daemon-reload`) before first use: brain_bootstrap installs it on a new brain only.
