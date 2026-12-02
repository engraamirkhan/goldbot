# Amendment (0 K, signed with changes 2026-12-01): a demo learning cohort on vantage-demo for rl-v1's seven vantage arms

Status: **signed with changes 2026-12-01 (quant C1-C13, trading-safety R1-R4, N1-N3, V1-V5; applied).** In force with the config PR that follows.
Written before any vantage row of these arms is read. The card was quant-signed 2026-11-30; the label-free §7b counts
may be read. This change makes no read.

Amends:
- prereg-amendment-2026-11-24-demo-learning-cohort.md rule 1 ("Orders on icm-probe only ... No other account
  registers any of the ten");
- ADR 0095 ("A cohort arm registered on a second account is refused at load", `ops.accounts.cohort_clashes`);
- ADR 0043 amendment 2026-10-26 ("No arm runs on two hosts") for these seven ids between icm-probe and vantage-demo.

Companions: prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md and
prereg-amendment-2026-12-01-n1a-rl-variant-c.md.

## 1. The problem, re-derived from config (origin/main b0d80037)

- **No arm on vantage-demo can send an order.** The account registers 70 arms: 68 are spec-retired, and the other two
  (VEX15, VEX1H) are `control_mode: replay_only`. Its cost probes have been off since 2026-11-22. So its 0 orders in 8+
  days are a policy result, not a fault, as ADR 0116 found.
- **No vantage candidate stream exists for rl-v1.** The card's seven vantage arms (`rl_update.ARMS["vantage"]`: RBR15,
  Z3D, Z5P, Z9D, Z10D, S1A, S1B) are registered on **no** vantage account. An arm records only if it is registered on
  the account and is either `replay_only` or a cohort member (`Exploration.recording`). So the vantage stream has 0
  rows, and §7b's "≥ 30 rewarded rows before 2026-12-31" **cannot be met by construction**. Unless that changes, C
  never serves, and ADR 0116's backstop reopens vantage's retirement on 2026-12-31.
- **No vantage gold fill is being made.** R201's gate needs vantage `sr_v4_live_slip` rows. These are written only
  for `gated_accounts` brokers (a data-engineer change, whatever vantage trades), from all of vantage's ledger legs, at
  max($0.15, (entry + dearest exit)/2), with exit legs charged from ICM. Fresh vantage fills move only the entry leg.
  Before the cohort sends, the data-engineer prints label-free n_fills for vantage `london:entry` and
  `newyork:entry`.

## 2. Options weighed (the brief's three, plus recording only)

| Option | Verdict | Why |
|---|---|---|
| Un-retire a vantage gold arm under its kill rule | rejected | Every vantage gold arm was retired on evidence: A5 net < 0 on history (Z6V, Z7V, ZCV, 2026-11-06), control thinning (VI0, VC1H, VW0, 2026-11-06), then the 11-13 and 11-22 rulings. Re-running a closed line breaks hard rule 3. ADR 0095 rejected un-retiring because `retired_day` drives the self-retrain's OOS split |
| A new registered learning arm (own K row) | rejected | It needs a card with expected gross ≥ 2 × cost. The best measured gold candidate stream is gross +0.038 R against cost 0.074 R (rl-v1 §0), so no honest card qualifies. It would also need a matched control on the account and a 45-day cap, and would spend K on a read already known to be underpowered |
| Recording only (cohort-less `replay_only` copies) | rejected | fixes §7b; leaves vantage's entry cells as they are |
| **A learning cohort on vantage-demo** (ADR 0095 mechanism, its own caps) | **chosen** | K 0 because it makes no read, and the money is capped. It supplies both missing inputs: the seven arms' vantage candidates, and vantage gold fills. It mirrors icm-probe's structure (cohort base RBR15 + RBR15RL), as on icm-probe, but not like for like (icm-probe is unlimited and its RBR15 is sr-v4 gated). The OPE stays valid because RL logs μ × P(no higher sender sent). The A vs C contrast is reported, never gated |

## 3. Card (hard rule 2, stated honestly)

- **Mechanism:** none claimed. This is not an edge line. It is paid execution measurement inside the rl-v1 line
  (H-112), and it opens no new research line.
- **Expected gross edge per trade:** icm frame +0.038 R per candidate, cost 0.074 R, net −0.036 R (rl-v1 §0). Vantage
  is expected to be worse by its entry slip, +$0.055..0.135 a fill (prereg-2026-11-07-n3-har.md §6).
- **Measured cost per trade:** quoted round trip 0.40 bps on vantage (measured-2026-11-07-v1), plus that entry slip.
- **Trades a day:** about 6-12 fills.
- **Expected net (fills on record):** the icm-probe cohort lost £15.41 on 100 fills (−£0.15 a fill; sr-v2-1 §0) and
  vantage probes lost £65.8 on 306 fills (−£0.22 a fill; kill-only §4). At 6-12 fills a day that is about −£1 to −£3
  a day. The R cross-check agrees: −0.036 R (rl-v1 §0) plus $0.055-0.135 of entry slip is about −£0.15 to −£0.35 a
  fill. One standard deviation is about ±£10-15 a day, so the caps set the spend: £30 per ISO week and £15 per arm for
  good (£45 in all, plus any slippage through a stop). RBR15, with 1 R up to £15, is expected to hit its arm cap
  within a few fills, and S1A and S1B at a median of about 25 fills each. So expect about 40-70 fills in all. Reaching
  50 entries in both london and newyork before the caps is unlikely (about 1 in 4). If it is not reached, the sending
  ends at the caps and the members keep recording. This is demo money; the real cash cost is GBP 0.
- **Gross below 2 × cost:** yes, so as an edge hypothesis this would not start. It is justified only as the
  measurement that rl-v1 C's Phase B gate and §7b require. **No promotion and no edge read ever come from these
  fills.**

## 4. Rules

1. **Account and arms.** vantage-demo `exploration.cohort`: arms `[RBR15, Z3D, Z5P, Z9D, Z10D, S1A, S1B]` (the
   card's vantage list, same ids and `config_hash` as icm, nothing re-cut). `since` is the release day
   (≥ 2026-12-02) and `until` is 2027-01-15. Registered with the same per-trade caps as on icm-probe: RBR15
   `{intraday, 15.0}`, the other six `{scalp, 6.5}`. Their LC* controls are not registered on vantage: there is no
   read here, and cohort members are exempt from the learning-control start check. RBR15 (and RBR15RL) stop at their
   2026-12-31 `end_utc` unless renewed (renewal amendment in progress); after that only S1A and S1B send.
2. **Caps of its own, tighter than icm-probe's cohort:** `arm_loss_cap_gbp` 15, `week_loss_cap_gbp` 30,
   `max_open_per_arm` 1, `max_per_day` 12, `max_per_hour` 3. Every account cap still binds: the RiskGate, the GBP
   200 day, weekly 0.06, the daily entry budget of 40 a day and 4 an hour, the slots, `order_timeout_s` 35.
3. **`demo_unlimited` stays false on vantage-demo while it names a cohort.** Under ADR 0097 the cohort's caps are
   lifted on an unlimited account (`engine/exploration_cohort.py`, `free = eng.gate.unlimited()`).
   `Account._cohort_fenced` refuses at load a cohort on an account whose broker is not `icm` while `demo_unlimited` is
   true (ValueError); a config test pins it too.
4. **N-1a is unchanged for the learning members.** Z3D, Z5P, Z9D and Z10D are `role: learning`, so
   `learning_icm_only` refuses their orders on vantage. That is deliberate: they were killed on cost and replay, and
   vantage costs more. As cohort members they still record, refused and shadowed, and the r2 replay labels every
   candidate. **Only RBR15, S1A and S1B send.**
5. **Still retired, never evidence.** Each row keeps its `retired_day`. Fills carry `evidence_class:
   learning_cohort` and are `not_evidence`. Everything is keyed `vantage`, never pooled with `icm` (ADR 0043 broker
   amendment). Every per-arm report or ledger aggregate of a shared id is split by broker.
6. **Exits are never gated.**
7. **Stop paying once measured (tighten only, 0 K).** Counted label-free: cohort entries on vantage-demo since
   `since` (`evidence_class: learning_cohort`) in the r2 entry cells `london:entry` and `newyork:entry` of
   `leg_slippage_table`. Older vantage legs do not count, and no exit leg counts (`DEMO_EXIT_AT_LEVEL`). The cohort
   ends when any of these holds: both counts reach 50; or 50 cohort entries show 95 % or more filled within $0.005 of
   the quote (quant C7: the entry is then charged as ICM's); or the weekly cap binds in two consecutive ISO weeks (ADR
   0095). When one holds, the research director sets `until` to that day within one business day and tells the
   program-director. A daily counts-only line `vantage_cohort_end_due` reports the condition. Test:
   `test_vantage_cohort_end_due_counts_only_cohort_entries_since_since`. Past `until` the members record
   replay-only.
8. **Close date.** If §7b's acceptance fails at 2026-12-31 23:59 UTC, the cohort ends that day with the vantage
   instance (ADR 0116 backstop, the ADR 0115 route), or at once if ADR 0116's backstop reopens for any reason. RBR15's
   `end_utc` 2026-12-31T22:00Z binds unless it is renewed byte-identically (R201 HOLD); RBR15 and RBR15RL stop then
   unless renewed (renewal amendment in progress), after which only S1A and S1B send. The research director closes it
   the same day and does not re-run it.

## 5. Protective intents kept

- **ADR 0095 rule 1 ("orders never leave its account").** Its intent is that every order of a cohort arm is bound by
  cohort caps. Kept: vantage's orders are bound by vantage's own cohort, which is stricter. `cohort_clashes` allows an
  id named in two accounts' cohorts only for the frozen pair `COHORT_SHARED = {frozenset({"icm-probe",
  "vantage-demo"}): frozenset(rl_update.ARMS["vantage"])}`, both accounts `mode: demo` and `probe_only`; every other
  registration of a cohort arm on a second account stays refused. `ops.accounts.shared_arm_problems` also allows an
  id named in the cohort of every account that registers it, at most one account per broker; the frozen pair of
  `COHORT_SHARED` governs, so only these seven ids on {icm-probe, vantage-demo} pass (quant C3 reconciled with
  trading-safety V2). icm-demo registering any of the ten stays refused.
- **ADR 0043 P1 and the self-retrain.** Keys differ by broker, ids hash the account, and fills are not evidence.
  sr-v2 books K = pairs judged each run. Every icm pre-named pair is far below MAX_JUDGED, so an eligible vantage pair
  adds K +1 per run. Only vantage RBR15 can become eligible (control RBRC15; the 5m members have no 5m control on
  vantage), not before about 2027-03. **Decided now (0 vantage rows exist, so this is pre-data):** sr-v2 reports
  vantage pairs of the seven with counts only and never judges them while this cohort or rl-v1 C runs. They book no K
  and cannot become ACTIVE. If a vantage read fails, F4 still adds its pre-named arms to Holm at p = 1.
- **ADR 0043 P2 (exposure).** icm-probe and vantage-demo may each hold 0.01 lot on the same RBR15 signal, on two
  brokers. This is demo, and each account keeps its own caps. Real money is untouched.

## 6. Interaction with rl-v1 Phase B on vantage

With RBR15 in vantage's cohort, RBR15RL on vantage is not a sole sender. The family is whole, as on icm-probe, so the
M3 amendment's last clause applies: precedence goes base row first, then RL. One order per candidate. Once the cohort ends or RBR15 hits its GBP 15 cap, RBR15 stops
sending and C decides alone. This is as on icm-probe, but not like for like (icm-probe is unlimited and its RBR15 is
sr-v4 gated). The OPE stays valid because RL logs μ × P(no higher sender sent). The A vs C contrast is reported,
never gated. Test (trading-safety):
`test_a_cap_stopped_cohort_base_records_no_send_so_rl_is_not_fail_closed`.

## 7. Acceptance checks (operations counts only, no label read)

- by 2026-12-05: at least one vantage cohort fill, and candidate records for each of the seven arms on vantage (the
  journal `exploration_arm_replay_only` and blocked rows, counts only);
- by 2026-12-12: ≥ 50 vantage gold fills in total (execution health; the slip table refreshes weekly).

Two named risks to the 12-05 check: vantage's entry budget of 4 an hour is shared with the cohort's 3 an hour, and
`model_gate: true` can refuse cohort sends once a vantage filter serves.

Neither check reads a label or a reward. The card was quant-signed 2026-11-30; the label-free §7b counts may be read.
If the first check misses, the program-director hears within 24 h: what, why, new date, and what unblocks it.

## 8. K

**0.** No read, no trial row and no qualification is added (as the 2026-11-24 cohort). The self-retrain never judges
the vantage pairs of the seven while this cohort or rl-v1 C runs (§5, quant C7), so they book no K. That self-retrain
change is co-signed here by the research director and also needs the sr-v2 card's signers.

## 9. Tests that change

| Test | Change |
|---|---|
| `tests/test_demo_learning_cohort.py::test_a_cohort_arm_registered_on_a_second_account_is_refused_so_its_orders_never_leave_icm_probe` | renamed `..._on_a_second_account_of_the_same_broker_is_refused`. Its icm-demo + Z1P case and assertion are unchanged |
| new `tests/test_demo_learning_cohort.py::test_a_cohort_arm_on_another_broker_needs_that_accounts_own_cohort` | vantage-demo registering RBR15 without a cohort: clash. With its own cohort naming RBR15: `None` |
| new `tests/test_demo_learning_cohort.py::test_vantage_cohort_ships_the_rl_v1_vantage_arms_with_tighter_caps` | arms == `set(rl_update.ARMS["vantage"])`; caps 15 / 30 / 1 / 12 / 3; until ≤ 2027-01-15; each cap ≤ icm-probe's |
| new `tests/test_demo_learning_cohort.py::test_an_account_naming_a_cohort_on_vantage_is_not_demo_unlimited` | rule 3 (config pin) |
| new `tests/test_accounts.py::test_a_non_icm_cohort_refuses_demo_unlimited_at_load` | rule 3 (`Account._cohort_fenced`) |
| new `test_vantage_cohort_end_due_counts_only_cohort_entries_since_since` | rule 7 |
| new `tests/test_self_retrain.py::test_vantage_pairs_of_the_cohort_are_counted_never_judged` | §5 (quant C7) |
| new `test_a_cap_stopped_cohort_base_records_no_send_so_rl_is_not_fail_closed` | §6 (trading-safety) |
| new `tests/test_trade_ledger.py::test_a_cohort_id_on_two_brokers_is_reported_per_broker` | rule 5 |
| new `tests/test_refusals_novel.py::test_vantage_cohort_learning_members_are_refused_by_n1a_and_still_recorded` | Z3D refused and recorded on vantage; RBR15, S1A and S1B not refused by N-1a |
| `tests/test_demo_learning_host.py::test_no_arm_runs_on_two_enabled_accounts` | `ALLOWED_SHARED` (see the RL-rows draft) gains the seven ids for the pair {icm-probe, vantage-demo} only, as cohort members on both. `shared_arm_problems` accepts these seven ids for the pair only through `cohort_clashes` (RL-rows draft, amended clause (b)) |
| new `tests/test_rl_serving_review.py::test_rbr15rl_on_vantage_with_its_cohort_base_is_a_whole_family` | base first, RL second, one order per candidate, μ × P(no higher sender sent) logged |
| unchanged | `tests/test_gold_only_demo_1113.py::test_the_gold_arms_and_their_matched_controls_keep_running` (the members stay retired), `tests/test_refusals_novel.py::test_no_active_gold_learning_arm_or_learning_control_is_registered_on_a_non_icm_account` (retired rows are skipped), `tests/test_exploration_daily_budget.py` (vantage stays at 40) |

## 10. Signatures

- quant-reviewer 2026-12-01 (signed with changes C1-C13, applied)
- trading-safety-reviewer 2026-12-01 (signed with changes R1-R4, N1-N3, V1-V5, applied)
- research-director 2026-12-01 (drafted; changes applied verbatim; signed, incl. the sr-v2 self-retrain change of §5,
  which also needs the sr-v2 card's signers)

## Erratum 2026-12-02 (premise of §1 corrected; 0 K; no rule changed; signed)

The signed text above is unchanged. This erratum corrects one premise and records the quant C7 cost read. It was
written after two label-free reads on 2026-12-02 (counts and fill-vs-quote gaps only; no P&L, no R, no outcome, no
exit leg): the data-engineer's §1 print (docs/research/history-replay/vantage-nfills-2026-12-02.md) and the research
director's C7 read below.

1. **§1, third bullet, corrected.** It implies the cohort is needed for vantage's entry cells to be measured. They
   already are: vantage `london:entry` n_fills 182 and `newyork:entry` 178, both over `min_fills` 50, from probe and
   arm fills of 2026-10-26..2026-11-20 (580 vantage gold entry legs in all sessions; 0 since 2026-11-20). The cohort's
   expected 40-70 fills (§3) refresh these cells and move the entry charge a little; they are not what makes the cells
   measured. The cohort's other two inputs stand unchanged: the seven arms' vantage candidate stream that §7b needs
   (0 rows today, and 0 by construction without the cohort) and fresh vantage gold fills after a 12-day gap.
2. **Quant C7 read: does not hold.** Share of vantage gold entry legs filled within $0.005 of the send quote:
   **31 of 580 = 5.3 %** (london 4.9 %, n 182; newyork 6.2 %, n 178; asia 5.0 %, n 220; October 6.7 %, November
   4.7 %), against the 95 % threshold. `replay_costs_v2(...).entry_at_quote_share` returns the same 0.0534 for
   session days 2026-12-02 and 2026-12-03, so `synthetic_entry` is false and vantage's entry cells are charged from
   vantage's own legs, not ICM's. Median absolute entry gap $0.16/oz (ICM, same read: 2.5 % at quote, median
   $0.23/oz, n 4,024). Brain, read-only (aux.db `mode=ro`), stdin route, script sha256
   `7902e476282b54347d0d0c4703df447347da44d073e5e06ac5887c445d763efa`, checked before sending; nothing written on the
   brain.
3. **What does not change.** §2-§10 stand as signed: arms, caps, `since`, `until`, the rule 7 stop conditions (they
   count cohort entries since `since` only, so they are unaffected by the older legs), the close date, K, the tests
   and the acceptance checks. No rule was loosened, tightened or added after these reads. **K stays 0**: neither read
   is a label read, a trial or a qualification, and the C7 read is the cost check rule 7 and quant C7 already named.
4. **Why it still ships (research director).** ADR 0106, survival first: demo money only, capped at GBP 15 per arm
   and GBP 30 per ISO week, every account cap and the RiskGate still bind, `demo_unlimited` stays false, real cash
   GBP 0, so survival is not at stake. ADR 0004: no edge is claimed (§3) and none can be read from these fills (rule
   5). The spend buys learning: ADR 0116 makes vantage-demo one of three learners, and without the cohort §7b cannot be
   met and C never serves on vantage. The weaker cost premise lowers the cohort's measurement value, not its learning
   value, so it does not justify a hold.

Signatures for this erratum: research-director 2026-12-02 (drafted, signed). quant-reviewer 2026-12-02 (signed: diff additions only; C7 read re-checked against costs.entry_at_quote_share and replay_costs_v2, 31/580 = 0.0534, synthetic_entry false, script sha256 7902e476…d763efa verified; both reads are label-free cost checks named in the signed text; K 0; no rule changed after the reads).
