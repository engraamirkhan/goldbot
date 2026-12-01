- **rl-v1 serving, slice A: the engine side** (H-112, TRACEABILITY R201, still partial; card
  prereg-2026-11-30-rl-v1.md sections 7, 7a, 7c, 9). Nothing trades from this: no account names an `rl_policy`
  variant (Phase B is its own config PR after Stage 0), rl_update publishes nothing until dp-v1 v0 serves, and
  RBR15RL is entry_refused at load until its K row is booked and its control runs.
  - `goldbot/engine/rl_serve.py` `decide` (never raises): demo now, learning and not cohort, the kill latch
    (unreadable = `rl_gate:kill_unread`), KR1/KR2 from the fill ledger (a trip latched before returning), the breaker
    (60 of 200, daily max(3, 30 %), held until a newer posterior passes the pre-serve check), the account-bound
    posterior and dp-v1 PCs (`rl_gate:stale`), Thompson, on vantage the section 7c frozen caps (ADR 0097 `free`
    never lifts them) and `rl_ledger_unread`; the decision row is written before any claim or send. A skip is refused
    `rl_skip:<variant>` with its logged P(send).
  - `exploration._send` routes `rl_policy` rows to it; a take is a `deep_policy` Intent with `size_scale` f after the
    d_cap check (`rl_stop_above_cap`), through the unchanged family claim, `before_send`, `cost_probe._place` and
    `RiskGate.check`. RL is rank 2, has no stop mover and never pyramids.
  - Load: `arms.Arm.rl_policy` (id RL, base_arm, learning, loss cap 130, no runner, never also DP); cohort, growth and
    adds refused; `rl_policy` needs demo AND probe_only; one variant per account.
  - The engine service wires `dp_serve.load` through `services.engine.load_dp_serve` (one adapter).
  - New scheduler job `rl_targets` 21:45 UTC (after rl_update): replay targets of days settled by the 21:00 cutoff.
    It is the only goldbot importer of `rl_reward`, lazily inside `ops/rl_targets.run` (pinned in
    tests/test_entry_refusals.py). Trading-safety sign-off asked; a target enters the update one day after E1's
    earliest (the shadow decisions it needs are written by rl_update at 21:15).
  - Open: RBR15RL only on icm-probe (ADR 0095 cohort_clashes forbids registering RBR15 on icm-demo / vantage-demo,
    while trading-safety M3 needs the base there: ruling needed before Phase B on icm-demo). The RBR* `end_utc`
    2026-12-31 renewal is not done: `end_utc` is hashed, so a renewal cannot keep the config_hash (sr-v4 Q7 vs the
    2026-11-24 amendment); an amendment is drafted for quant + trading-safety signature.
