- rl-v1 account amendments 2026-12-01, code (rl-rows-on-variant-accounts, n1a-rl-variant-c, vantage-learning-cohort;
  quant C1, C2, C7, trading-safety R3, V1, V2, N1, N2). No config change: accounts.yaml and exploration_arms.yaml
  registrations follow in their own PR. (1) `arm_lifecycle.decided` never reads an `rl_policy` row (KR1-KR5 are its only
  kills); the engine's learning read of an RL row counts its own account only (`exploration_learning.read_accounts`);
  sr-v2 control rows and the lifecycle twin count each event (broker, arm, decision close, side) once
  (`exploration_data.one_per_event`). (2) `ops.accounts.shared_arm_problems` (raised by `load_accounts`) lets one id
  onto several exploration accounts only for `SHARED_RL_ARMS` on variant accounts or the frozen `COHORT_SHARED` pair
  {icm-probe, vantage-demo} with the seven rl-v1 vantage arms; `cohort_clashes` allows that pair only;
  `Account._cohort_fenced` refuses a non-icm cohort with `demo_unlimited`; `exploration.config_for` refuses a
  `SHARED_RL_ARMS` id that is neither an RL row nor its named replay-only control. (3) N-1a lets RBR15RL through on
  vantage-demo only (`refusals_novel.rl_variant_c`: rl_policy True, vantage-demo, vantage, demo, probe_only, not a
  scope control); `rl_reward.time_mask` carries the row's account and rl_policy. (4) sr-v2 reads the vantage pairs of
  `rl_update.ARMS["vantage"]` with counts only and never judges them while a vantage cohort names them or an account
  serves C (`self_retrain.count_only_arms`). (5) `rl_reward.fill_check` / `rl_fill_gaps`: the section 6.2 fill check
  counts distinct event keys and clusters its SE by event key; the Hajek gap estimator (feat/rl-v1-gap) must do the same.
