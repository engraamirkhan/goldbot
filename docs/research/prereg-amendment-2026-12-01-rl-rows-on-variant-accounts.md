# Amendment (0 K, signed with changes 2026-12-01): the rl-v1 `<ARM>RL` row and its replay-only control on each variant's account

Status: **signed with changes 2026-12-01 (quant C1-C13, trading-safety R1-R4, N1-N3, V1-V5; applied).** In force with the config PR that follows. Written
before any rl-v1 read, before Phase B, with `rl_policy` null on every account.

Amends, for rl-v1 rows only:
- ADR 0043 amendment 2026-10-26, bullet "No arm runs on two hosts (a test asserts disjoint arm sets across enabled
  accounts)", enforced today by `tests/test_demo_learning_host.py::test_no_arm_runs_on_two_enabled_accounts`;
- prereg-2026-11-30-rl-v1.md §4/§7 configuration and R201's status line "RBR15RL registered on icm-probe only".

Companion drafts: prereg-amendment-2026-12-01-n1a-rl-variant-c.md (vantage-demo also needs N-1a amended) and
prereg-amendment-2026-12-01-vantage-learning-cohort.md (what vantage-demo trades before Phase B).

## 1. Why the rule exists (read from its sources)

ADR 0043 amendment 2026-10-26: "No arm runs on two hosts ..., so no arm's evidence is split across accounts or
double-counted, and each arm's candidate and order ids hash its own account." The trading-safety note on a11a65a7
adds that the two learning hosts' exposure is not summed anywhere, accepted on demo. DESIGN.md (sizing) gives the
real-money reason for summing: "two accounts on the same signal give double exposure and zero diversification".

Two protections, then:
- **P1, evidence:** one arm id is one sample. It is never split across accounts and never counted twice.
- **P2, exposure:** one signal does not silently become several positions.

## 2. Why rl-v1 needs one id on three accounts

Card §4 serves one variant per account, frozen in code: A on icm-probe, B on icm-demo, C on vantage-demo
(`goldbot/ops/accounts.py` `RL_VARIANT_ACCOUNT`; `rl_variants_unique`). The variant is the account's `rl_policy`,
not the row. Card §11 `RL_ROW` defines one `<ARM>RL` row per base arm with `rl_policy: true` and an explicit
`base_arm`. A per-account copy (say `RBR15RLB`) would be a new spec row, a new hash and a new learning `k_id`, none of
which the card registered. Reusing the id is the faithful encoding. Today the card cannot be served as signed: B and C
have no row to serve through.

The row's learning block names its control, RBRC15 (`learning.control`, erratum E4). `exploration_learning.start`
refuses a learning arm whose control is not configured on the same account, so RBRC15 has to go wherever RBR15RL
goes. RBRC15 is `control_mode: replay_only` and never reaches `_send`.

## 3. Decision

One arm id may be registered on more than one enabled exploration account **only if every condition holds**:

1. the spec row has `rl_policy: true`, or it is such a row's `learning.control` with `control_mode: replay_only`;
2. every account registering it is a value of `RL_VARIANT_ACCOUNT` (icm-probe, icm-demo, vantage-demo), is
   `mode: demo` and `probe_only`, and registers it once. No fourth account;
3. on each account the M3-amended load conditions hold (prereg-amendment-2026-12-01-rl-row-without-base.md): either
   the RL row is the sole sender, or its base row is present and the family is whole.

Any other arm id on two enabled accounts still fails the test. It is also refused at load by a new validator, so a
config edit can no longer slip past a test that only runs in CI (`ops.accounts.shared_arm_problems`, §8, trading-safety R3).

**P1 is kept.** rl-v1 evidence is keyed (broker, variant). The variant comes from the serving account's `rl_policy`,
so rows of A, B and C never mix. Replay targets, the Δdd path and the OPE hold one row per (event, variant),
de-duplicated by event key (broker, base arm, decision close, side) (erratum E2). KR1, KR2 and the latch are per
(account, variant). Candidate and order ids still hash the account. **New conditions (quant C1, C2):**

- (a) For any broker-level statistic of RL fills (the §6.2 fill check, and the Hajek fill-gap estimator when it is
  built): every RL fill keeps its own logger's propensity (card §6.1 H4), and no fill is dropped by account. Any count
  threshold on a broker's RL fills (the §6.2 fill check's 100) counts distinct event keys, and every CI or SE on them
  (the fill check, ĝap) is clustered by event key. Any future reader of RBRC15's replay rows de-duplicates by event
  key.
- (b) Every per-broker reader of exploration rows de-duplicates a shared id by event key before any count or mean:
  sr-v2's control rows and the arm lifecycle's twin.
- (c) Ledger reads of an `rl_policy` row are per serving account: `exploration_learning.read` and
  `arm_lifecycle._kill`/`_ledger` get `accounts=[account]`.
- (d) `<ARM>RL` rows are not decided by the kill-only arm lifecycle (`arm_lifecycle.decided`). Their kills are card
  §9 KR1-KR5 only. (d) also amends docs/research/arm-lifecycle-2026-11-18.md and is needed before Phase B.

**P2 is kept, with the worst case stated.** On one icm RBR15 event, icm-probe sends at most one order (RBR15 in the
cohort, or RBR15RL for A, never both: one order per candidate per account) and icm-demo at most one (RBR15RL for B).
That is at most two orders of 0.01 lot. An RL order is at most GBP 15 at its stop on every account (the gate's
minimum-lot stop cap includes the arm cap without the demo exception, `RiskGate.max_stop_distance`). The cohort RBR15
order on icm-probe, a `demo_unlimited` account, is bounded only by its frozen `max_stop_usd` 40 (about GBP 32 at 0.01
lot) and the ARM_RUNAWAY family room; icm-demo's caps (`demo_unlimited: false`) all bind. The RL row keeps its
learning cap (GBP 130 per (account, arm)), KR2 (−40 R), the family room and the RiskGate on every account. With the
vantage cohort and N-1a drafts in force, one RBR15 event opens at most three 0.01-lot orders, one per account
(icm-probe, icm-demo, vantage-demo), on two brokers; accepted on demo only. vantage is a different broker and quote, held to the §7c caps. As in the 2026-10-26 trading-safety
note, this is accepted on demo and never on real money: R1 refuses `rl_policy` off demo and probe_only, and the
RiskGate refuses `deep_policy_not_demo`. A cross-account cap was rejected: the M3 amendment already rejected
cross-account load conditions, because reading another account's config or ledger is a new way to fail.

## 4. Reasons against ADR 0106 and ADR 0004

- **Survival first:** all three accounts are demo and probe_only, and real money is untouched. No limit is loosened:
  the double exposure is bounded and named above, and every exit stays ungated.
- **Consistency:** B and C serve through the same frozen rule body and hash as A. A per-account copy would have three
  hashes for one rule.
- **Return:** this claims no profit. The card's frame (§0) is gross +0.038 R, cost 0.074 R and net −0.036 R per
  candidate, and the expected learned policy is mostly "skip". ADR 0004's GBP 50 a day stays a reported figure (ADR
  0106 decision 1). What the rows buy is the card as signed: three learners, one each on all three demo accounts, as
  the owner directed (ADR 0116).

## 5. K

**0.** B and C are trial rows already counted in the card's K 3. Registering the row on the accounts the card names
runs the card. It is not a new trial. RBR15RL's learning `k_id` stays a NOT_TRIAL row (card step 4, R201).

## 6. Config that follows (separate PR after the signatures; not in this change)

- icm-demo `exploration.arms`: `RBR15RL: { style: intraday, max_loss: 15.0 }` and
  `RBRC15: { style: intraday, max_loss: 30.0, control_share: 0.01 }`. icm-demo has no RBR15 (cohort rule 1), so
  RBR15RL is the sole sender there.
- vantage-demo: the same two lines, only once the N-1a draft is signed.
- `rl_policy` stays null everywhere. Phase B is its own PR, under every R201 gate.

## 7. Confirmed blocker

Confirmed blocker (trading-safety, 2026-12-01): refused first at `research/arms.py` `learning_cross_refusals`, then at
`exploration_learning.start`; fixed in both layers, for RL rows only, before Phase B (fix and tests as in the
trading-safety sign-off). Fixed in commit 8396c786 (tests/test_learning_replay_only_control.py, 11 tests), signed by
trading-safety and quant 2026-12-01.

What the drafting found: RBRC15's spec row has `retired_day: 2026-11-24`. `exploration.spec_retired` therefore puts it in `ex.retired`, and
`exploration_learning.start` then stops RBR15RL at every engine start with "control RBRC15 may not enter on
<account>" (`exploration_arm_unqualified`). This already happens on icm-probe today, so without the fix no account
could serve a variant at Phase B. Test:
`tests/test_rl_serving_review.py::test_rbr15rl_is_not_stopped_at_start_by_its_replay_only_control`.

## 8. Tests that change

| Test | Change |
|---|---|
| `tests/test_demo_learning_host.py::test_no_arm_runs_on_two_enabled_accounts` | a clash is allowed only for ids in one `ALLOWED_SHARED` table: here `{"RBR15RL", "RBRC15"}` on accounts within `RL_VARIANT_ACCOUNT.values()` (the cohort draft adds its own entry). Every other clash still fails. The final set equality is unchanged |
| `tests/test_demo_learning_host.py::test_icm_demo_ships_as_the_intraday_swing_and_h81_scalp_learning_host` | expected arms add `{"RBR15RL", "RBRC15"}` |
| `tests/test_rl_serving_review.py::test_rbr15rl_is_registered_on_icm_probe_only_with_rl_policy_null` | renamed `test_rbr15rl_is_registered_on_each_variant_account_with_rl_policy_null`; the accounts are `["icm-demo", "icm-probe", "vantage-demo"]`, with `rl_policy` null on all |
| `tests/test_qualify_before_demo.py` `RL_ROWS` | icm-demo `{"RBR15RL"}`, vantage-demo `{"RBR15RL"}` |
| new `tests/test_accounts.py::test_a_shared_arm_is_refused_at_load_unless_an_rl_row_or_its_replay_only_control_on_variant_accounts` | `ops.accounts.shared_arm_problems`, called in `load_accounts` and raising ValueError, judges every account with `exploration.enabled`, switched on or not (as the test, `tests/test_demo_learning_host.py:125`). An id on two or more such accounts passes only if (a) it is in the frozen in-code table `SHARED_RL_ARMS = {"RBR15RL", "RBRC15"}` and every account holding it is in `RL_VARIANT_ACCOUNT.values()`, is `mode: demo` and `probe_only`; or (b) `cohort_clashes` allows the pair (cohort draft). `exploration.config_for` raises at engine start if a `SHARED_RL_ARMS` id is neither `rl_policy: true` nor a `replay_only` control named in such a row's `learning.control`. |
| new `tests/test_rl_serving_review.py::test_rbr15rl_is_not_stopped_at_start_by_its_replay_only_control` | §7 |
| new, with the fill-gap estimator: `tests/test_rl_update.py::test_rl_broker_fill_reads_count_an_icm_event_once` | P1 condition (a): count thresholds on distinct event keys, CI/SE clustered by event key, no fill dropped by account |
| new `tests/test_arm_lifecycle.py::test_an_rl_policy_row_is_never_decided` | P1 condition (d) |
| new `tests/test_exploration_learning.py::test_rl_row_learning_read_is_its_own_account` | P1 condition (c) |
| new `tests/test_self_retrain.py::test_shared_control_rows_on_two_accounts_of_a_broker_count_once` | P1 condition (b) |
| unchanged | `tests/test_rl_serving_review.py::test_rl_row_without_base_is_sole_sender_and_claims` (icm-demo is its case), `tests/test_accounts.py::test_rl_variant_unique_per_account`, `::test_rl_policy_refused_off_probe_only` |

## 9. Signatures

- quant-reviewer 2026-12-01 (signed with changes C1-C13, applied)
- trading-safety-reviewer 2026-12-01 (signed with changes R1-R4, N1-N3, V1-V5, applied)
- research-director 2026-12-01 (drafted; changes applied verbatim; signed)
