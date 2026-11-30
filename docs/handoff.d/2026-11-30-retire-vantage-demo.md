- 2026-11-30 G5 retire vantage-demo (ADR 0115, CFO + CTO): `config/accounts.yaml` vantage-demo `enabled: false` (no
  limit changed) and settings `research.self_retrain.retired_brokers: [vantage]`; rollback both + restart.
  `goldbot/ops/jobs.py` `learning_brokers` (enabled accounts with exploration on, minus retired_brokers) is the one
  broker list of the weekly `self_retrain` and the nightly learner. A broker that only has rows is never read (no
  `compute_broker`, journal, snapshot-audit minutes or learner run), has no run row or judged pair, and its active
  models are demoted: "broker retired: no enabled account" when listed, else "broker dropped: not retired by ADR
  (exploration off?)" with a WARN in the job and in health `self_retrain` (`unrun_brokers`); an empty list WARNs
  "learning off". An enabled broker's failed read still holds every broker. Prereg amendment 2026-11-30 (0 K).
  Host order in ADR 0115 section 3 (flat checks, last M1/journal pull + sha manifest, disable the engine unit,
  deploy, VM stop 12-04, delete 12-18). ADR 0063 amendment 1: vantage-live-obs lane ends.
  DEPLOY HOLD: merge is fine; DO NOT deploy to the brain before ADR 0115 section 3 steps 1-3 (after Fri 2026-12-04
  22:00 UTC). A deploy of `enabled: false` stops the vantage engine, tick and M1 feed (all built from
  `enabled_accounts()`), ending the Vantage leg the sr-v3 A8 parity battery needs through 12-02. Steps 3-5 also wait
  for the sr-v3 card note pinning A8's Vantage leg to the step-2 manifest window.
  Not flat at step 1: do not merge/deploy; keep vantage-demo enabled, `/halt vantage-demo`, re-check each cycle until
  flat (a disabled account drops out of health and positions). PR merged only in the window, never auto-merge.
