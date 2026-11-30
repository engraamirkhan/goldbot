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
