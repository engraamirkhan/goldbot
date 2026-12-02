- vantage-demo trades again through the signed vantage learning cohort (2026-12-02, branch feat/vantage-cohort;
  docs/research/prereg-amendment-2026-12-01-vantage-learning-cohort.md D3, with the companions D1
  rl-rows-on-variant-accounts and D2 n1a-rl-variant-c; K 0). Config (config/accounts.yaml, a bridge file: deploy in the
  21:00 UTC window or with an owner --now): vantage-demo registers rl-v1's seven vantage arms (RBR15, Z3D, Z5P, Z9D,
  Z10D, S1A, S1B; same spec ids and hashes, icm-probe's per-trade caps) as an ADR 0095 cohort, since 2026-12-02 until
  2027-01-15, GBP 15 per arm for good, GBP 30 per ISO week, 12 fills a day, 3 an hour, 1 open per arm;
  `demo_unlimited: false` pinned. Only RBR15, S1A and S1B send: Z3D, Z5P, Z9D and Z10D are `role: learning` and stay
  refused by N-1a by design, still recorded. RBR15RL and its replay-only control RBRC15 are registered on icm-demo
  (variant B, sole sender) and vantage-demo (variant C, whole family behind its cohort base), `rl_policy` null on every
  account. Engine (trading-safety ruling, required first): `shadow_scoring.gate` returns None for a count-only
  (broker, arm) pair (`self_retrain.count_only_arms`), so no sr-v2 filter decides the vantage cohort's entries; the
  candidate is still scored and logged, `gate_waits` no longer holds it for a vector, and health's gate-eligible count
  leaves those pairs out. New health line `vantage_cohort_end_due` (goldbot/ops/checks/vantage_cohort.py) counts rule 7
  label-free: cohort entries since `since` in london:entry and newyork:entry (both at 50), 50 entries at the quote, or
  the weekly cap bound two ISO weeks running; WARN means the research director sets `until` to that day. The strategy
  board no longer pairs an arm with the other broker's control through its vantage cohort registration (S1A stays
  read against S0). Preflight on the brain 2026-12-02: 0 non-sr-v4 active/shadow self_retrain_models rows for the seven
  on broker vantage (7 sr-v4 shadow rows, which never gate there). Acceptance (D3 section 7): one vantage cohort fill
  and candidate records for all seven by 2026-12-05; >= 50 vantage gold fills by 2026-12-12. Rollback: drop the
  vantage-demo `cohort` block, the seven arm lines and the RBR15RL/RBRC15 lines on icm-demo and vantage-demo, restart.
  Tests: tests/test_shadow_scoring.py (2 count-only), tests/test_demo_learning_cohort.py (3 new, 1 renamed),
  tests/test_vantage_cohort_end_due.py (5), tests/test_rl_serving_review.py (whole family, cap-stopped base, renamed
  variant-account inventory), tests/test_refusals_novel.py, tests/test_trades_ledger.py, and the inventory tests.
- goldbot-deploy.sh tidy, carried in feat/carrier-1202 (fix/deploy-tidy 4cd97665 + 404ad3e0, security GO): the --now
  note is added only after the MT5 pre-stop check passes (I1), and an MT5 switch over an untracked file is refused before
  anything is stopped (I2); tests/test_goldbot_deploy_sh.py. New goldbot/ops/linux/goldbot-deploy.sh sha256 73c13009….
