- ADR 0084 point 6 is now wired (quant MED-2, 2026-12-02; fix/cost-refresh-due). No order or exit path changed, and
  no table was rebuilt or published.
  (1) New daily job `cost_refresh_check` (goldbot/ops/cost_refresh.py) at 00:05 UTC Tue-Sat, after each weekday
  nightly_costs. Its window is the 10 Monday-Friday session days (22:00 UTC) before the slot. It runs
  `cost_of_record.refresh_due` on that window's replayed fills against the v3 table in force. It also compares each
  broker's pooled v1 round trip with v1's `round_trip_ci90[1]`. It only reads: aux.db `mode=ro`, the bars through
  `load_research_bars` (holdout refused). It writes nothing under config/ or state/. Its result is stored in the job
  record only and holds cell names, counts and aggregate USD. A missing aux.db, missing bars or an unreadable table
  is recorded as `skipped`, never as `error`, so it never FAILs the jobs line. It is on the run-job allowlist, like
  the other read-only jobs (RUNBOOK). New settings: `costs.refresh_bars_path` (null means
  `research.discovery.bars_path`) and `scheduler.cost_refresh_check`.
  (2) New health line `costs:refresh_due`, WARN-only and never FAIL. It names the cells due, for example
  `v3 cor-2026-11-15.5: icm/all/all (n 412)` or `v1 cor-2026-10-31.2: icm/all (round trip 0.214 > 0.188)`, together
  with the ".N+1, new file, via PR" remedy. It says ok when nothing is due. It says "can't check" when there is no
  run, the run failed or a half was skipped.
  (3) On the brain, the v3 half will read "can't check" until the research bars are refreshed. Its Dukascopy 1m file
  (`research.discovery.bars_path`) ends 2026-10-18, and no job on the brain extends it. The v1 half needs no bars and
  runs now.
  (4) `jobs.nightly_errors` now also lists `exploration.replay_v2.error` and each account's `classifier_error` (its
  exception type only). Neither appeared in the brain's scheduler journal over the 15 days before 2026-12-02, and
  the last nightly_costs result was clean, so they do not turn health red every night.
