- 2026-11-30 run-job and honest learner checks (CTO red-team item 2, R194). `sudo systemctl start
  --no-block goldbot-run-job@<job>` (oneshot unit, the scheduler's user, directory, environment and write paths, nice
  10, OOMScoreAdjust 500; another
  slot: the systemd-run line in RUNBOOK "Re-running a scheduled job") runs one scheduled job now through the
  scheduler's run record and a per-job flock (state/.job-<fn>.lock) the service also takes. Refused (exit 2): a job off
  the allowlist (tournament, saturday_retrain, research_director: population.json is held by the service;
  recalibrate, drift_watch), --force-rerun of self_retrain/discovery_nightly/monthly_walkforward (no K row), root or a
  user not owning state/aux.db, a directory without the scheduler's aux.db rows, any job lock held (the lock, not a
  stale mid-run record; --concurrent never overrides it), 00:55-04:10 UTC (unless --concurrent), a time off schedule,
  a future/older/succeeded slot. The scheduler saves only the jobs it changed (its heartbeat never overwrites a run-job
  record), defers a job while its own lock is held and, while a run-job runs self_retrain, model_watch and
  drift_watch (`CONFLICTS`, readers of what it rewrites, max_late >= 12 h; logged once per hold), and a lock it cannot
  open WARNs once and shows as health `scheduler:lock`. The status document carries each job's lock key; goldbot-deploy
  treats a "running" record whose lock file exists and is free as stale ("stale run record: <job>", deploy goes on). goldbot-deploy waits while a run-job unit is active or a job lock is
  held (checked again after the scheduler stops), never lists `goldbot-run-job@*` (a failed one stays loaded and
  "static" passed is-enabled: the next deploy re-ran it synchronously), never restarts a oneshot, and with
  --interrupt-jobs stops every run-job first. Clear a failed run: `systemctl reset-failed 'goldbot-run-job@*'`. Health: learning:exploration_weights is judged against nightly_costs (its writer, Mon-Fri 23:10)
  and every learner's clock counts from its job's slots (no Monday "2.1 d" WARN; a long weekend never FAILs a weekday
  job; weekly jobs still FAIL 48 h after due); watch:drift_watch WARNs "blind: PSI not computed for <model>".
  Install the new unit on the brain (`install -m 644 goldbot/ops/linux/systemd/goldbot-run-job@.service
  /etc/systemd/system/ && systemctl daemon-reload`) before first use: brain_bootstrap installs it on a new brain only.
