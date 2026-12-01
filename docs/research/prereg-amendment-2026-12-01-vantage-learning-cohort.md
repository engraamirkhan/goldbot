# Amendment (0 K, draft for signature): a demo learning cohort on vantage-demo for rl-v1's seven vantage arms

Status: **draft, not in force.** In force only with all three signatures below and the config PR that follows.
Written before any vantage row of these arms is read (rl-v1 card §7b: no read before the quant signature, the
acceptance counts included). This change makes no read.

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
- **No vantage gold fill is being made.** R201's Phase B gate needs "vantage slip rows in sr_v4_cost_inputs before
  variant C serves". The slip cells come from that broker's fills, and vantage has made none since its probes were
  switched off.

## 2. Options weighed (the brief's three, plus recording only)

| Option | Verdict | Why |
|---|---|---|
| Un-retire a vantage gold arm under its kill rule | rejected | Every vantage gold arm was retired on evidence: A5 net < 0 on history (Z6V, Z7V, ZCV, 2026-11-06), control thinning (VI0, VC1H, VW0, 2026-11-06), then the 11-13 and 11-22 rulings. Re-running a closed line breaks hard rule 3. ADR 0095 rejected un-retiring because `retired_day` drives the self-retrain's OOS split |
| A new registered learning arm (own K row) | rejected | It needs a card with expected gross ≥ 2 × cost. The best measured gold candidate stream is gross +0.038 R against cost 0.074 R (rl-v1 §0), so no honest card qualifies. It would also need a matched control on the account and a 45-day cap, and would spend K on a read already known to be underpowered |
| Recording only (cohort-less `replay_only` copies) | rejected | It would fix the candidate stream but not the slip cells: no fill, no vantage execution measurement |
| **A learning cohort on vantage-demo** (ADR 0095 mechanism, its own caps) | **chosen** | K 0 because it makes no read, and the money is capped. It supplies both missing inputs: the seven arms' vantage candidates, and vantage gold fills. It mirrors icm-probe's structure (cohort base RBR15 + RBR15RL), so the A vs C broker comparison is like for like |

## 3. Card (hard rule 2, stated honestly)

- **Mechanism:** none claimed. This is not an edge line. It is paid execution measurement inside the rl-v1 line
  (H-112), and it opens no new research line.
- **Expected gross edge per trade:** icm frame +0.038 R per candidate, cost 0.074 R, net −0.036 R (rl-v1 §0). Vantage
  is expected to be worse by its entry slip, +$0.055..0.135 a fill (N-1a §6).
- **Measured cost per trade:** quoted round trip 0.40 bps on vantage (measured-2026-11-07-v1), plus that entry slip.
- **Trades a day:** candidates at icm rates are RBR15 about 5, S1A 7 and S1B 7 (cohort amendment, counts only). Under
  the caps below (12 a day, 3 an hour, one open per arm) expect **8-12 fills a day**.
- **Expected net per day at 0.01 lot:** 1 R is about GBP 5 on the 5m arms (per-trade cap GBP 6.5) and up to GBP 15 on
  RBR15. At about −0.05 R a fill that is about −GBP 0.25 a fill, so **about −GBP 2 to −GBP 3 a day**. The hard bound
  is GBP 30 per ISO week, and GBP 15 per arm for good (GBP 45 in all across the three arms that send). This is demo
  money; the real cash cost is GBP 0.
- **Gross below 2 × cost:** yes, so as an edge hypothesis this would not start. It is justified only as the
  measurement that rl-v1 C's Phase B gate and §7b require. **No promotion and no edge read ever come from these
  fills.**

## 4. Rules

1. **Account and arms.** vantage-demo `exploration.cohort`: arms `[RBR15, Z3D, Z5P, Z9D, Z10D, S1A, S1B]` (the
   card's vantage list, same ids and `config_hash` as icm, nothing re-cut). `since` is the release day
   (≥ 2026-12-02) and `until` is 2027-01-15. Registered with the same per-trade caps as on icm-probe: RBR15
   `{intraday, 15.0}`, the other six `{scalp, 6.5}`. Their LC* controls are not registered on vantage: there is no
   read here, and cohort members are exempt from the learning-control start check.
2. **Caps of its own, tighter than icm-probe's cohort:** `arm_loss_cap_gbp` 15, `week_loss_cap_gbp` 30,
   `max_open_per_arm` 1, `max_per_day` 12, `max_per_hour` 3. Every account cap still binds: the RiskGate, the GBP
   200 day, weekly 0.06, the daily entry budget of 40 a day and 4 an hour, the slots, `order_timeout_s` 35.
3. **`demo_unlimited` stays false on vantage-demo while it names a cohort.** Under ADR 0097 the cohort's caps are
   lifted on an unlimited account (`engine/exploration_cohort.py`, `free = eng.gate.unlimited()`). A config test
   pins this.
4. **N-1a is unchanged for the learning members.** Z3D, Z5P, Z9D and Z10D are `role: learning`, so
   `learning_icm_only` refuses their orders on vantage. That is deliberate: they were killed on cost and replay, and
   vantage costs more. As cohort members they still record, refused and shadowed, and the r2 replay labels every
   candidate. **Only RBR15, S1A and S1B send.**
5. **Still retired, never evidence.** Each row keeps its `retired_day`. Fills carry `evidence_class:
   learning_cohort` and are `not_evidence`. Everything is keyed `vantage`, never pooled with `icm` (ADR 0043 broker
   amendment). Every per-arm report or ledger aggregate of a shared id is split by broker.
6. **Exits are never gated.**
7. **Stop paying once measured (tighten only, 0 K).** When vantage's own slip table holds ≥ 50 fills
   (`research.min_fills_for_slippage`) in both london and newyork, the next config PR sets `until` to that day. Past
   `until` the members keep recording replay-only (ADR 0095), so the §7b stream continues.
8. **Close date.** If §7b's acceptance fails at 2026-12-31 23:59 UTC, the cohort ends that day with the vantage
   instance (ADR 0116 backstop, the ADR 0115 route). The research director closes it the same day and does not
   re-run it.

## 5. Protective intents kept

- **ADR 0095 rule 1 ("orders never leave its account").** Its intent is that every order of a cohort arm is bound by
  cohort caps. Kept: vantage's orders are bound by vantage's own cohort, which is stricter. `cohort_clashes` changes
  from "registered on any other account" to "registered on another account **of the same broker**, or on an account
  of another broker that does not name it in its own cohort". icm-demo registering any of the ten stays refused.
- **ADR 0043 P1 (evidence).** Keys differ by broker, ids hash the account, and the fills are not evidence. The
  self-retrain judges per (broker, arm). With the seven configured on vantage, their vantage pairs become eligible
  (`jobs.unread_prenamed` lists configured arms). Judged pairs a run stay ≤ `MAX_JUDGED` 10, ranked by candidate
  count, and K = pairs judged is booked by the self-retrain under its own card, unchanged. **Disclosed:** a vantage
  pair can take a judged slot from an icm pair once it has more candidates, and if vantage's read fails, F4 puts its
  pre-named arms into Holm at p = 1 (a larger m, conservative).
- **ADR 0043 P2 (exposure).** icm-probe and vantage-demo may each hold 0.01 lot on the same RBR15 signal, on two
  brokers. This is demo, and each account keeps its own caps. Real money is untouched.

## 6. Interaction with rl-v1 Phase B on vantage

With RBR15 in vantage's cohort, RBR15RL on vantage is not a sole sender. The family is whole, as on icm-probe, so the
M3 amendment's last clause applies: precedence goes base row first, then RL. One order per candidate. C logs μ ×
P(no higher sender sent), so its OPE stays valid. Once the cohort ends or RBR15 hits its GBP 15 cap, RBR15 stops
sending and C decides alone.

## 7. Acceptance checks (operations counts only, no label read)

- by 2026-12-05: at least one vantage cohort fill, and candidate records for each of the seven arms on vantage (the
  journal `exploration_arm_replay_only` and blocked rows, counts only);
- by 2026-12-12: ≥ 50 vantage gold fills in total (execution health; the slip table refreshes weekly).

Neither check reads a label or a reward. The §7b counts wait for the quant signature of the card. If the first check
misses, the program-director hears within 24 h: what, why, new date, and what unblocks it.

## 8. K

**0.** No read, no trial row and no qualification is added (as the 2026-11-24 cohort). The self-retrain's K follows
its own card (§5).

## 9. Tests that change

| Test | Change |
|---|---|
| `tests/test_demo_learning_cohort.py::test_a_cohort_arm_registered_on_a_second_account_is_refused_so_its_orders_never_leave_icm_probe` | renamed `..._on_a_second_account_of_the_same_broker_is_refused`. Its icm-demo + Z1P case and assertion are unchanged |
| new `tests/test_demo_learning_cohort.py::test_a_cohort_arm_on_another_broker_needs_that_accounts_own_cohort` | vantage-demo registering RBR15 without a cohort: clash. With its own cohort naming RBR15: `None` |
| new `tests/test_demo_learning_cohort.py::test_vantage_cohort_ships_the_rl_v1_vantage_arms_with_tighter_caps` | arms == `set(rl_update.ARMS["vantage"])`; caps 15 / 30 / 1 / 12 / 3; until ≤ 2027-01-15; each cap ≤ icm-probe's |
| new `tests/test_demo_learning_cohort.py::test_an_account_naming_a_cohort_on_vantage_is_not_demo_unlimited` | rule 3 |
| new `tests/test_refusals_novel.py::test_vantage_cohort_learning_members_are_refused_by_n1a_and_still_recorded` | Z3D refused and recorded on vantage; RBR15, S1A and S1B not refused by N-1a |
| `tests/test_demo_learning_host.py::test_no_arm_runs_on_two_enabled_accounts` | `ALLOWED_SHARED` (see the RL-rows draft) gains the seven ids for the pair {icm-probe, vantage-demo} only, as cohort members on both |
| new `tests/test_rl_serving_review.py::test_rbr15rl_on_vantage_with_its_cohort_base_is_a_whole_family` | base first, RL second, one order per candidate, μ × P(no higher sender sent) logged |
| unchanged | `tests/test_gold_only_demo_1113.py::test_the_gold_arms_and_their_matched_controls_keep_running` (the members stay retired), `tests/test_refusals_novel.py::test_no_active_gold_learning_arm_or_learning_control_is_registered_on_a_non_icm_account` (retired rows are skipped), `tests/test_exploration_daily_budget.py` (vantage stays at 40) |

## 10. Signatures

- quant-reviewer (K 0, the self-retrain disclosure, no read before the card's signature): ____________________ date ________
- trading-safety-reviewer (`cohort_clashes` change, caps, `demo_unlimited` pin, N-1a still binding): ____________________ date ________
- research-director (decision and reasons; drafted 2026-12-01): ____________________ date ________
