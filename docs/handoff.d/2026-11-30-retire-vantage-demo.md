- 2026-11-30 G5 retire vantage-demo (ADR 0115, CFO + CTO): `config/accounts.yaml` vantage-demo `enabled: false` (no
  limit changed; rollback `enabled: true` + restart). `goldbot/ops/jobs.py` `self_retrain` now runs only the brokers of
  the enabled accounts with exploration on; a broker that only has rows in exploration_obs is retired: never read (no
  `compute_broker`, no journal read for capped days), no run row, no judged pair, its active models demoted "broker
  retired: no enabled account", reported under `retired`. An enabled broker's failed read still holds every broker.
  Its 10 instruments leave demo; vantage store/journal/aux rows are kept. VM stop 12-04 (after its engine is flat),
  delete 12-18 unless a reversal trigger in ADR 0115 fires. ADR 0063 amendment 1: vantage-live-obs lane ends.
