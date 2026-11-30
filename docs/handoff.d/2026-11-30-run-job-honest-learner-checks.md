- 2026-11-30 run-job and honest learner checks (CTO red-team item 2, R194). `python -m goldbot.ops.run run-job
  <name> [--slot ISO] [--force-rerun]` (run on the brain from /opt/goldbot as the service user) runs one scheduled
  job now through the scheduler's run record; a per-job flock (state/.job-<fn>.lock) keeps it and the service from
  running one job at once (busy: refused, never waited for), and the scheduler now saves only the jobs it changed,
  so its heartbeat never overwrites a run-job record. Refused: unknown job, time off schedule, future or older slot,
  a slot that succeeded (unless forced). Health: learning:exploration_weights is judged against nightly_costs (its
  real writer, Mon-Fri 23:10) and every learner's clock counts from its job's slots, so the Monday "no output 2.1 d"
  WARN goes and a long weekend never FAILs a weekday job; watch:drift_watch WARNs "blind: PSI not computed for
  <model>" while drift_watch lists a model without PSI. First use: `run-job self_retrain` for vantage after #564.
