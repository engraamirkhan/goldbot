- **rl-v1 serving, slice B: posterior store, Thompson decision and daily update** (H-112, TRACEABILITY R200, partial:
  blocked until the dp-v1 v0 trunk is served). Nothing trades from this and nothing is published yet.
  - aux migration 49 `rl_serving`: `rl_posteriors` (one row per daily publish and (account, variant), body + sha256,
    parent, `preserve_ok`), `rl_kill_latch`, `rl_breaker_trips`; all append-only by trigger and never pruned (about
    6 posterior rows a day per broker).
  - `goldbot/research/rl_posterior.py`: what the engine reads. `read_served` refuses a sha mismatch, a corrupt
    body, another account's or variant's body, an unreadable store and a posterior published more than 49 h ago
    (fail closed: `rl_gate:stale`). `thompson`: 256 seeded draws, the Thompson action drawn from the logged p_TS (the
    exact propensity), non-finite = skip with no explore draw, ties go to skip then the smallest f. `killed`: no latch
    row = not killed, unreadable = killed.
  - `goldbot/research/rl_update.py`, scheduler job `rl_update` daily 21:15 UTC: shadow decisions for the variants an
    account does not serve, one ridge per take size with the 2010-17 history prior (tau 0.25), B's ES, the pre-serve
    check (take share > 0.30 or a parity failure keeps the parent), only for enabled demo probe_only accounts. It reads
    replay targets only, never `policy_rewards` or a fill column. Until dp-v1 serves vectors it reports
    `not_started: icm:dp_v1_unserved`.
  - `rl_log.py` (decision log) and `fill_label.py` (`label_fill_r_v2`) split out of `rl_reward.py`, which re-exports
    them; the pin `test_no_engine_or_serving_module_imports_rl_reward` keeps engine and serving code off rl_reward.
  - Open: the replay-target writer (`rl_reward.score_replay`) has no scheduled job (it needs a pin decision by
    trading-safety), and it must run after the day's shadow decisions; the fill gap input is 0 until RL fills exist.
