- ADR 0084 point 6 is now wired (quant MED-2, 2026-12-02; fix/cost-refresh-due). No order or exit path changed, and
  no table was rebuilt or published.
  (1) New daily job `cost_refresh_check` (goldbot/ops/cost_refresh.py) at 00:05 UTC Tue-Sat, after each weekday
  nightly_costs. Its window is the 10 Monday-Friday session days (22:00 UTC) before the slot. It runs
  `cost_of_record.refresh_due` on that window's replayed fills against the v3 table in force. It also compares v1's
  broker x session cells with what a screen charges for them. It only reads: aux.db `mode=ro`, the bars through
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
  (5) Quant GO-with-changes on dd029008, C1-C9, all applied:
  - **C1:** a cell is judged only on 30+ fills over 5+ session days. Thinner cells are listed as `thin`, never due
    (`cost_of_record.refresh_review`). This is recorded as a dated ADR 0084 amendment.
  - **C2:** the v1 charge is `ArmCosts.charged_round_trip_usd`, i.e. max(frozen 0.23, ci90 hi), so the result key is
    now `charge_usd`.
  - **C3:** the v1 result carries `definitions`. `read_frames(stop_legs=)` defaults to the current behaviour, and the
    check passes `stop_legs=True` explicitly.
  - **C4:** only OSError, sqlite3.Error, ValueError and YAMLError are a `skipped`; anything else fails the job.
  - **C5:** a window that starts before the table's measurement window ended is skipped.
  - **C6:** v1 session cells with 30+ fills, and the trusted overshoot, are each checked against their own charge.
  - **C7:** a result whose slot is more than 4 days old reads "can't check: last run <date>".
  - **C8:** the v3 window moves back, up to 10 session days, to whole days the bars cover, and reports its span.
  - **C9:** CME metals full closures are not session days. The [lo, hi) send-time boundary is tested.
