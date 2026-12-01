- Loss attribution 2026-12-01, two engine bugs (RBR15 on icm-probe, 2026-11-30 10:45 UTC: zero-height red box, $0.02
  target, broker retcode 10016). (1) `engine/entry_refusals.py` adds `degenerate_box` (a box rule's
  `Pending.box_height` <= 0 or NaN), `stop_below_min` and `target_below_min` (a distance under max(the broker's
  stops level, `MIN_BRACKET_POINTS` 10) x point, from the decision cycle's `symbol_info`; unreadable terms refuse as
  `refusal_error:stop_below_min`). They are appended after the pre-registered refusals and run before the RiskGate,
  shadow-logged as blocked candidates, never STATIC. There is no reward:risk filter (that is H-a). Owner text is in
  `api/entry_status.py` and `telegram/labs.py`, and rl_reward classes them `skip`. (2) A definite broker reject at send
  now writes its `exploration_trades` row void (`ExplorationRecord.void` = `send_rejected:<retcode>`, `void_utc`,
  `closed` column `VOID_CLOSED` = 2), never open. An ambiguous (-1) send keeps its row open for the look-up, and
  `record_close` clears a void. The engine readers (cohort read, learning loss, realised loss, rl-v1 KR ledger,
  pending charges, open risk) already skipped the phantom shape (no fill, no position); tests now pin that. One-off
  repair of the old rows (dry run unless `--apply`): `scripts/void_rejected_rows_2026_12_01.py <account> --reason
  TEXT`, which goes through `exploration.void_send` with `repair_rejected:<retcode>:<reason>`. It does not need the
  engine stopped and has not been run on the brain.
