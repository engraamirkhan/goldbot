# Amendment (0 K, signed with changes 2026-12-01): N-1a lets rl-v1's `<ARM>RL` row through on vantage-demo only

Status: **signed with changes 2026-12-01 (quant C1-C13, trading-safety R1-R4, N1-N3, V1-V5; applied).** In force with the code PR that follows. Written before any vantage row of the
rl-v1 arms is read (card §7b), before Phase B.

Amends prereg-2026-11-07-n3-har.md §6 (N-1a, "gold learning arms on ICM only") and its refusal
`goldbot/engine/refusals_novel.py` `learning_icm_only`. Companion to
prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md.

## 1. Why N-1a exists (read from its sources)

prereg-2026-11-07-n3-har.md §6 gives two grounds and calls the rule a guard with EV about zero:
- **(a) Killed arms stay dead.** Z6V, Z7V, LCZ6V, LCZ7V and ZCV were retired on vantage on 2026-11-06 under the signed
  A5 kill (net < 0 on history). The guard stops a future registration from bringing them back.
- **(b) The cost case is execution, not the quote.** The quoted gold round trip is 0.40 bps on both brokers (ICM 0.20
  + 2 × 0.099; Vantage 0.27 + 2 × 0.066). The fill-level evidence favours ICM: ICM was tighter in 65 % of same-minute
  pairs, and Vantage entry slip ran +$0.055..0.135. For an arm whose purpose is to learn an edge, a fill costs less
  at ICM and teaches the same lesson, so ICM wins outright. Vantage execution has cost real money: probes lost
  −GBP 65.8 on 306 fills, 22.9 % of the account's loss (prereg-amendment-2026-11-07-kill-only.md §4, as cited in
  config/accounts.yaml).

## 2. Why variant C is the exception the guard did not cover

C does not learn an edge that ICM could teach more cheaply. Card §8: "vantage gives a distinct execution regime ...
That is the only route in this card to learning whether the policy's value survives a change of broker. ... its role
is to measure the gap and the kill side, not to carry a verdict." The quantity C measures is vantage's execution
itself, which no ICM fill can supply. That is new mechanism evidence beyond ground (b). Ground (b) also still holds in
spirit: C's cost is priced and capped in advance by §7c, which `free` never lifts:
- 0.01 lot only, one open per arm;
- at most 20 fills a day, 3 an hour and 4 per arm a day;
- GBP 15 per arm since activation, and GBP 35 per ISO week;
- KR1 and KR2 latched per (account, variant).

In Phase B (RBR15RL only) the bound is £15 for good, plus any slippage through a stop. The £35 a week applies once
Phase C adds arms. With the vantage cohort in force, vantage-demo's capped worst case is GBP 65 per ISO week (cohort
30 + section 7c 35) and GBP 60 in all across RBR15, S1A, S1B and RBR15RL, inside the account's GBP 200 day. Ground
(a) is untouched: RBR15RL is not a killed vantage arm. RBR15's rule was
never traded on vantage.

**Size of the measurement.** In Phase B expect single-digit vantage RL fills before the £15 arm cap. The read is
descriptive (card §6.2, §9 M7). It proves C's serving path and kill side on a second broker, and it does not by itself
answer whether value carries across brokers.

## 3. Decision

`learning_icm_only` keeps refusing every in-scope signal on a non-ICM engine, **except** when all of these hold:

1. `arm.spec.rl_policy` is true (an rl-v1 `<ARM>RL` row);
2. `eng.cfg.account_id == RL_VARIANT_ACCOUNT["C"]` (vantage-demo);
3. `eng.cfg.broker_name == "vantage"`;
4. `eng.cfg.mode == "demo"` and `eng.cfg.probe_only`;
5. `arm.arm_id not in SCOPE_CONTROLS`.

The rule is unchanged for everything else:
- every other gold learning arm on vantage-demo, including Z3D, Z5P, Z9D and Z10D (see the cohort draft);
- every LC* twin, and every other `SCOPE_CONTROLS` member, RBRC15 included (replay-only, never sends);
- every arm on vantage-247 or any other non-ICM account.

Passing N-1a does not let the row send. Serving needs the account's `rl_policy: C` (the Phase B config PR) and every
R201 gate:
- the card's quant signature (met 2026-11-30);
- the §7b acceptance before 2026-12-31: `coverage_1d` > 0 on 5 days and ≥ 30 rewarded rows;
- vantage slip rows in `sr_v4_cost_inputs`;
- the vantage engine's aux.db exposing icm's `self_retrain_models` and serving-params rows;
- the Hajek fill-gap estimator wired.

Until then `rl_serve` refuses the row (`rl_gate:*`) and the candidate is shadow-scored as today.

## 4. Reasons against ADR 0106 and ADR 0004

- **Survival first:** §7c is stricter than the account's own limits and survives ADR 0097. Real money is untouched
  (R1), and exits are never gated.
- **Consistency:** the carve-out is five predicates on one row type and one account. It is not a broker-wide
  opening, so the killed vantage learning arms can never return through it.
- **Return:** C is not expected to earn money (card §9 expects KR2 to bind in 2-3 months "a stop of serving, not a
  verdict"). It buys a first, descriptive measurement toward ADR 0106 aim 7 before any policy is trusted on a second broker: do
  backtest and replay results carry over to live execution? Without the carve-out, C can only be a shadow variant on
  the icm cells, and ADR 0116's backstop retires vantage on 2026-12-31.

## 5. K

**0.** N-1a was registered at K +0 (a routing guard). C is a trial row already counted in rl-v1's K 3. No read is
added.

## 6. Code that follows (separate PR after the signatures; not in this change)

`refusals_novel.learning_icm_only`:
`eng.cfg.broker_name != LEARNING_BROKER and in_scope(eng, arm) and not _rl_variant_c(eng, arm)`. `_rl_variant_c`
holds the five predicates of §3 and imports `RL_VARIANT_ACCOUNT` from `goldbot.ops.accounts`. The module docstring
gains the carve-out and this file's name.

`_rl_variant_c` reads `getattr(arm.spec, "rl_policy", False) is True` and `getattr(eng.cfg, "account_id", None)`, so
a missing fact refuses. `rl_reward.ArmFacts` gains `rl_policy`, and `time_mask` passes the row's `account_id` and
`rl_policy` in its stand-ins.

## 7. Tests that change

| Test | Change |
|---|---|
| `tests/test_refusals_novel.py::test_gold_learning_entries_run_on_icm_only` | unchanged: LEARN and LCZ3D stay refused on vantage and vantage247 |
| `tests/test_refusals_novel.py::test_the_icm_routing_guard_leaves_vantage_strategy_arms_and_controls_alone` | unchanged |
| `tests/test_refusals_novel.py::test_no_active_gold_learning_arm_or_learning_control_is_registered_on_a_non_icm_account` | skips a row with `rl_policy: true` on vantage-demo only. Any other active gold learning row on a non-ICM account still fails |
| new `tests/test_refusals_novel.py::test_an_rl_row_passes_n1a_on_vantage_demo_only` | an RL row is not refused on (vantage, vantage-demo, demo, probe_only). It is refused on vantage247, on a vantage engine with another account id, off demo or off probe_only, and with a missing `rl_policy` or `account_id`. A non-RL learning arm on vantage-demo is still refused |
| new `tests/test_refusals_novel.py::test_scope_controls_stay_refused_on_vantage_demo` | RBRC15 and LCZ3D are refused on vantage-demo |
| `tests/test_refusals_novel.py::test_the_shipped_refusals_add_the_icm_guard_then_har_unavailable_then_har_low_range` | unchanged (order of the refusals) |
| new `tests/test_rl_reward.py::test_time_mask_agrees_with_the_engine_on_n1a_for_vantage_demo_rl_rows` | the replay mask and the engine agree on the carve-out (trading-safety N1) |

## 8. Signatures

- quant-reviewer 2026-12-01 (signed with changes C1-C13, applied)
- trading-safety-reviewer 2026-12-01 (signed with changes R1-R4, N1-N3, V1-V5, applied)
- research-director 2026-12-01 (drafted; changes applied verbatim; signed)
