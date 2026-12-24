- Focus de-registration (owner 2026-12-15 "remove anything else from the system"; ADR 0125; ruling
  docs/research/ruling-2026-12-15-focus.md; scorecard 2026-12-18 gap 3): config/accounts.yaml registers only
  box-learn-v1's six rows (BXL15/1H/4H, BXLC15/1H/4H) on icm-probe; icm-demo (49 arms) and vantage-demo (83) keep
  `exploration.enabled` with `arms: {}`; icm-probe lost 105 non-box arms; both learning cohorts are gone. Replay
  rows came from `Exploration.recording` (replay_only rows and cohort members keep their rule running even when
  retired: about 860 rows a day), so no other arm writes `exploration_obs` or sends from the next engine start. No
  engine, RiskGate, exit or kill-switch code changed; pots and daily budgets stay as inert settings until W4. This
  pulls the ruling's "registrations stay until W4" forward. accounts.yaml is a bridge-set file: it ships with a
  bridge restart (round DR, one MT5 box at a time). Restart precondition: 0 open exploration positions for the removed
  ids on all three accounts, because a position whose arm is gone is closed at market as an orphan. Rollback: the arm
  lines and `cohort` blocks from `git show e3d30777:config/accounts.yaml`, then restart. The strategy board labels and pairs
  the de-registered arms' past trades as they ran, from the record config/arm_registrations_pre_focus_1219.yaml
  (goldbot/api/strategy_labels.py `_ran`; without it 34 arms re-paired, Vantage arms against ICM controls). Tests that
  covered cohort, rl-row, learning-pair, instrument and autodisc mechanisms now read the frozen
  tests/fixtures/accounts_pre_focus_1219.yaml (tests/pre_focus.py) until W2/W3 delete them along with their code.
  tests/test_focus_registered_arms.py pins the new set.
