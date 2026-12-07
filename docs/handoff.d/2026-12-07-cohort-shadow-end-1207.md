- Cohort shadow end rule enforced, finding COHORT-SHADOW-END (trading-safety MEDIUM; branch fix/cohort-shadow-end-1207).
  prereg-amendment-2026-11-26-cohort-unlimited.md says "The cohort ends early if that shadow cap is reached 3
  consecutive weeks", but the engine only journalled `exploration_cohort_week_cap_shadow` and nothing read it.
  - `exploration_cohort.refresh` on an unlimited demo account reads the shadow weeks from the account's decisions
    journal once per start (`shadow_weeks`, folder-only read), so a restart keeps the count. It journals each ISO
    week once. When 3 consecutive weeks are reached, every member stops for good with `exploration_cohort_shadow_end`
    and records replay-only, as at `until`. Open positions and their exits are untouched.
  - Fail closed: if the journal is unread (read error, or an engine without `data_root`), cohort sends are refused
    with `cohort_shadow_unread`. This is journalled once as `exploration_cohort_shadow_unread` until a read
    succeeds. `rl_reward` classifies the new reason as operational.
  - Brain on 2026-12-07 (read-only): icm-probe has 0 shadow rows and 0 consecutive weeks at the cap. Worst running
    weekly loss: GBP 34.19 (w/c 11-23), 31.47 (w/c 11-30), 13.52 (w/c 12-07). Deploying this does not end the
    cohort.
