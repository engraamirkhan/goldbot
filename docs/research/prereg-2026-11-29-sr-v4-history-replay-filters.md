# Pre-registration: `sr-v4`, per-arm entry filters trained on history replay, served on demo (H-108)

Principal ML researcher, 2026-11-29. Written **before any sr-v4 label, fit, score or outcome statistic exists**. The
only data behind it are outcome-blind: the history-replay candidate counts of PR #535 (`~/tmp/hr-counts-1129/`, local,
counts and timestamps only) and the live strategy-row count (274) from quant comment 7252622203 on PR #533 (C6). Every
n_eff, capacity and power figure below was computed from decision and horizon timestamps only. No label was read.

**Status: pre-registered, rev 6 signed on #563** (rev 5 signed on #557, rev 4 on #545, rev 3 on #537). Real money is untouched
(section 8). It books **K 8** at fit time (7 if RBR15 fails its gate) (section 9), inside the 2026Q4 budget (ADR 0073).

**Revision 6 (2026-11-30, quant re-verify of the history rows on #542, comment 7256401145, rulings 1-4 and F1;
label-blind, 0 K, merged before step 3 of §9, before the leak suite runs).**
- **Ruling 1: Z1P is dropped at 0 K.** Its vol-match relative difference is 0.257 against the pre-declared ±25 % limit
  (`test_vol_matched_history_stop_is_in_live_atr_units`), and no remedy was pre-declared. Changing the live window,
  the statistic or the limit after seeing the result would be post hoc. **K is 8 and the e-BH family is 8.** Z1P can
  return only through a new card that fixes its live window and sample size first, label-blind (§12).
- **Ruling 2: RBR15 is matched for its dollar quantities.** k is computed for it. Its structural stop (box far side ±
  BUFFER_ATR·ATR) is not multiplied. Its slippage, commission, spread term and the `min_stop_usd` $1 /
  `max_stop_usd` $40 skip band are multiplied by k. RBR15 is held to the same ±25 % gate, **pre-declared now,
  label-blind**: if it fails, it is dropped at 0 K, and K and the e-BH family become 7.
- **Ruling 3:** the S1A/S1B $3/$6 clip edges scale by k. This is ADR 0114 decision 1 itself, not an extension.
- **Ruling 4:** the Z3D/Z10D $10 handles are price levels and stay literal.
- **F1:** `spread_paid_usd` is the label path's residual against mid, not the entry quote (§2).
- ADR 0114 decision 1 is amended to match.

**Revision 5 (2026-11-29, quant review of #555, comment 7255152608, B1, B2 and rulings 1, 6, 7 and 8; label-blind,
0 K, docs only, merged before any label is read).**
- **B1.** Under rev 4 the history spread was charged as quoted over the volatility-matched stop. 2010-17 spread in
  volatility units was 3-4x the live ratio: median 1m spread $0.24-0.51 against a 1m range of $0.21-0.36, while live
  it was $0.55 against $1.47. That made history cost(x) about 0.6-0.7 R against ĝ around ±0.1 R, so every
  `stop_usd` arm would read ABSTAIN at §5 and the §6 breaker baseline would be about 0. The spread is now
  volatility-matched like the other dollar costs, and §5 reads use net_eq (§2).
- **Live cost(x)** conditions: the live ub95 rule, stale-quote refusal, v0's night_share, and the pinned
  `--live-costs` (§2).
- **HARMFUL at live cost** uses the live keep set (§5).
- **Leak suite:** feature-shift and planted-leak tests, and the per-arm minimum detectable AUC (§4).
- Rulings 7 (oracle record for v0) and 8 (exact cost-model allow-list) are in §2.
- **Rule of record:** ADR 0114 (history replay is volatility-matched for every dollar quantity).

**Revision 4 (2026-11-29, quant review of #542, comment 7254557693, H1 and M1; label-blind, 0 K, merged before any
label statistic).**
- **H1, volatility-matched barriers.** 8 of the 9 arms use fixed dollar stops. Copied onto 2010-17 prices, those
  stops sit 3-7x further away in ATR units than they do live: median stop/ATR14 of 6.6-14.1 against 2.0 for Z1P and
  Z2P, and 2.5-8.5 against 1.2 for the 5m $4.50 arms. That would shrink ĝ toward 0 and collapse the served keep
  share, starving the forward rows that are the only evidence. History barriers are now volatility-matched (§2).
- **M1, a live-cost HARMFUL bound** (§5).
- The quant measured the gap on decision-time quantities only (`stop_dist`, `entry_price`, `atr14_pct`). No label
  column was read.

**Revision 3 (2026-11-29, quant signature on #537 conditional on two edits, comment 7253042774).**
- F1A is dropped at 0 K, so K is 9 and the e-BH family is 9. The reasons are in §12.
- The R7 registry check reads the brain's `state/research_registry.jsonl`.
- A line now explains why RBR15's n_eff is unchanged by ρ.

**Revision 2 (2026-11-29, quant review on #537, comment 7252997953, label-blind, no label read).** Applies the rulings
Q1-Q7 and changes R1-R7 as written:
- Q2: RB1H dropped at 0 K, so K is 10 and the e-BH family is 10.
- Q4: no calibration map.
- R1: 1m/5m truncation tests.
- R2: parity bounds on level and scale; an arm passes parity only when every column passes.
- R3: c recomputed at the D-12-xt binding, with every lower count frozen.
- R4: card_inputs = c + 1.
- R5: fail-closed evidence and IPW conditions.
- R6: the e-BH family is every registered arm.
- R7: the confirm-entry rule and the registry check.
- Q7: the RBR* renewal condition.
- Dates are now event-driven.

## 0. Frame: what is already known, and what is new

| Fact | Value | Source |
|---|---|---|
| Labelled gold arm candidates | gross +0.038 R, cost 0.074 R, net −0.036 R a candidate | sr-v3 card §0 (execution plan 2026-11-25 §0) |
| **H-101 `zoo-v1`, same 10 arms, learn 2010-17 history replay** | **NULL**: 104,367 OOF candidates, edge vs no-model +0.0040 to +0.0065 R for the per-arm L2 logit (B1) and six others, kept mean −0.029 to −0.034 R, shuffled AUC 0.497-0.502, K 8 | `prereg-2026-11-25-multi-tf-learning.md` §0a |
| sr-v3 gold, dense labels, 15m-4h | intercept-only at every unit, keep 0; take-all gross 0.00 R | research plan 2026-11-29 §0 (PR #531) |
| Gate IC needed | rank IC about 0.11-0.17 for S = +0.05 R | sr-v3 card §0 |
| Live strategy rows | 274, against about 17,200 that a 40-input model would need | quant C6 on #533 |

**This card is not a re-test of H-101.** H-101's null covers "an unweighted sign objective, keep about 2/3, sr-v2's 40
inputs" and states that it "does **not** retire ... the money objective (ADR 0098) or new information". sr-v4 differs
on three label-blind axes, each fixed here:
1. **Objective:** the ADR 0098 obj-v1 offset form. A ridge model of r2 **gross** R, and keep iff ĝ(x) − cost(x) > 0,
   with cost(x) known at decision. No fitted threshold, no keep floor. H-101 dropped a fixed bottom third.
2. **Label:** r2 R with full costs (C5), not the W2 bps label. The sign of that bias was unknown (quant C5).
3. **Capacity at n_eff:** 0-7 columns per arm, set by the house Riley rule (§3), not 40. At 40 inputs and these
   n_eff, H-101's per-arm fits were mostly shrinkage.

**What I expect, stated honestly (P4).** Price-only columns on these arms sorted almost nothing on 104k rows. n does not
close an IC gap. The likely history read is NULL on every arm (S within ±0.01 R). The likely served filter is a
cost-and-level filter: it keeps the candidates whose decision-time cost in R is below the arm's predicted gross,
mostly the wide-stop ones, and rejects the rest. That is survival-first behaviour (ADR 0106: survival, then
consistency, then return), not an edge. Prior that any arm passes the forward promotion rule (§7) by 2027-06-30:
**about 3 %** across the family.

**Why run it anyway.** It is the owner's directive of 2026-11-25 ("models serve and gate on demo as soon as fitted",
explore sample, continuous retraining, auto-rollback). It is the cheapest way to put the whole serve, explore and
rollback loop into production on demo, with propensity-logged rows, in days. Its evidence costs nothing extra, because
the replay-only rows already label every candidate (§6).

## 1. Card

| Item | Value |
|---|---|
| Config | spec `sr-v4`, `objective_id = obj-v1` (offset form), one model per arm, gold only, Dukascopy XAUUSD 1m replay |
| Arms × timeframe (native only) | Z2P 1m, Z9D 5m, Z10D 5m, Z5P 5m, Z3D 5m, S1A 5m, S1B 5m, RBR15 15m (RB15's rule). **Z1P is dropped at 0 K (rev 6, failed the ±25 % vol-match gate at 0.257; §12).** **F1A is dropped at 0 K (quant, rev 3; §12).** **RB1H is dropped (quant Q2):** at c = 0 its filter is `a > cost(x)`, a stop-width threshold on the red-box rule, which is the kind of variant H-99 retired. Non-native timeframes from #535 are variants and are **not** registered here |
| Economic reason | The arms lose to cost, not to gross: gross +0.038 R, cost 0.074 R. The filter knows each candidate's cost exactly at decision, as an offset. It trades only where predicted gross exceeds that cost. Its information over take-all is the cost offset plus at most 7 price-state columns, and the live forward record |
| `research.yml` inputs | new settings block `research.self_retrain_v4` holding the constants in §10, with tighten-only validators |
| P4 screen expectation | history NULL on all 8 arms (§0); served behaviour is cost avoidance |
| Gates | history reading rule §5; serving and explore §6; promotion §7; kill §8 |
| Trial cost | **K 8** (one per arm; 7 if RBR15 fails its gate, booked at fit, §9); about 1 h of ops-VM compute; no spend |
| Aims served (ADR 0106) | aim 2 (protect capital: fail closed, cost-first), aim 5 (adapt without a human: weekly refit, auto-rollback), aim 7 (point in time) |
| Owners | ml-researcher (fit, report), data-engineer (r2 relabel, parity report), implementer (trainer, hook), trading-safety-reviewer (hook and learning arms), evaluator (reads), quant (signature) |

## 2. Training rows (quant C5, every condition)

**Window.** Learn only: decisions **and label horizon ends** in 2010-01-01..2017-12-31 23:59 UTC. Not learn_old
2003-05 (the task names 2010-17 only, and gold 2003-09 tiers are a separate item). Never test_old (2006-02..2009),
confirm (2018-01..2025-09), 2025-01..2025-09, or the holdout (2025-10-01..2026-09-30).
- In code, a raising check that is not an `assert` (as #535's `WindowBreach`): any row with decision or horizon end at
  or after 2018-01-01 raises, and so does any row before 2010-01-01.
- Test: a fixture row decided 2017-12-29 whose horizon ends 2018-01-02 raises. So does a 2018 row.
- Tier: rows in an r11-v2.1 C/F/P month (decision month, horizon or lookback) are dropped, and the count is reported.

**Label (r2, full costs).** Each history row is relabelled under r2: the arm's barriers (volatility-matched, below),
R units from its stop, the spread charged once through bid/ask, plus slippage, commission and a swap for every
rollover held through.
- **Volatility-matched barriers (rev 4, quant H1 on #542, text verbatim):** "History barriers of `stop_usd` arms are volatility-matched: k(t) = L_tf(t) / L_REF[tf]. L_tf(t) is the median ATR14 of the arm's decision bars over the 60 sessions before the decision (point in time). L_REF[tf] is the median ATR14 over every session in the broker stores 2026-10-01..2026-11-06 (about 27 sessions; mean of icm and vantage), frozen with its input sha (window per quant signature on #545). stop = stop_usd·k, target = target_r·stop. The slippage prior and the commission are multiplied by k. The swap stays dated on the decision price. ATR-stop arms (RBR15) have k = 1. The training target is unchanged: gross r2 R at mid, clipped ±10 R. The literal-$ rows are one pre-declared sensitivity, reported and never selected. c stays at rev 3 (shorter holds may raise n_eff; c is never raised)."
  - Why the slow 60-session level: it keeps live-like variation in stop/ATR. A constant k would make stop/ATR
    constant in history.
  - Why the costs scale by k: every dollar prior scales by the same k (M1). Scaling slippage alone, by price or ATR,
    with dollar barriers left as they are, would cut the history cost in R by 3-6x and make net about
    0.06-0.08 R a candidate optimistic. That is not done.
  - The rows are rebuilt under a new `cost_model_version`.
  - **Tests (before any fit):**
    - `test_vol_matched_history_stop_is_in_live_atr_units`: per `stop_usd` arm, the gap between median(stop/ATR14)
      in history and in the live parity frames is ≤ 0.25 of the live value. Decision-time quantities only.
    - `test_k_is_one_for_atr_stop_arms`.
    - `test_scaled_priors_give_live_cost_in_r`.
- **Volatility-matched spread (rev 5, quant B1 on #555, text verbatim):** "In history rows the spread term of cost(x) is volatility-matched like the other dollar priors: spread_term = k · s_REF[tf] · spread_dec(t) / S60(t). S60(t) is the median decision-time quoted spread over the 60 sessions before the decision (point in time). s_REF[tf] is the median broker quoted spread over the sessions of the broker stores 2026-10-01..11-06 (mean of icm and vantage), frozen with its input sha. §5 net reads use net_eq = label_sim_r + (spread_paid_R − spread_term_R realised), where spread_paid_R is the bid/ask spread the label actually paid. The native bid/ask net and Spread_R per arm-year are reported, never selected. Live rows use k = 1 and the quoted spread."
  - **"Realised" defined (quant, #557 signature):** realised = the same scaling applied to the spread the label paid,
    so net_eq = label_sim_r + spread_paid_R · (1 − k·s_REF[tf]/S60(t)). The test
    `test_net_eq_differs_from_label_sim_r_only_by_the_spread_swap` asserts this identity.
  - **`spread_paid_usd` defined (rev 6, quant F1 on #542):** the paid spread is everything the bid/ask path cost
    relative to mid, i.e. the label path's residual:
    `spread_paid_usd = (label_mid_r − label_sim_r)·stop_dist − entry_charge_usd − exit_charge_usd − commission_rt·k −
    swap_usd`. It includes the exit spread, which widens on fast-market stop-outs. It is recorded as is and may be
    slightly negative when the bid/ask path exits at another minute; net_eq accepts any finite value. Test:
    `test_spread_paid_is_the_label_path_residual` (on a fixture with a widening exit spread, the identity holds and
    the value exceeds the entry quote).
  - **What is multiplied by k (rev 6, rulings 2-4; ADR 0114 decision 1 as amended):**
    - k is computed for every arm.
    - `stop_usd` arms: stop, target, slippage, commission and the spread term are multiplied.
    - RBR15 (structural stop): the stop is not multiplied. Slippage, commission, the spread term and the $1/$40 stop
      band are. Test: `test_structural_stop_arm_scales_costs_and_band_not_its_stop`. Gate: the same ±25 %
      stop/ATR test, pre-declared; a failure means a drop at 0 K.
    - S1A/S1B: the $3/$6 clip edges (`stop_min`/`stop_max`) are multiplied by the day's k, which is constant within
      a session day because L60 reads only earlier sessions. Condition:
      `test_band_rule_per_day_at_k1_equals_the_full_run` (at k = 1, the per-day runs with BAND_WARMUP_BARS give the
      same candidates, idx, side and risk, as one full run on a multi-week fixture).
    - Z3D/Z10D: the $10 `handle_usd` levels are round-number price levels, not distances, and stay literal. That
      history handles sit further apart in volatility units is genuine market structure, already inside each arm's
      stop/ATR gate.
  - Data: the rows lane (#542) stores `spread_paid_usd` per row. `cost_x` takes `s_ref` and `s60` for history rows,
    and the fold emits `net_eq`.
  - **Tests (before any fit):**
    - `test_history_spread_term_is_volatility_matched`: the median history spread_R per `stop_usd` arm is within
      ±25 % of the live median spread_R. Decision-time quantities only.
    - `test_net_eq_differs_from_label_sim_r_only_by_the_spread_swap`.
- **Live cost(x) (rev 5, quant ruling 1 on #555):**
  - **ub95.** For history it is the r2 prior·k. For every live use (the Phase A forward read, the Phase B gate, the
    M1 live median) it is max(0.15, the ub95 of measured per-leg slippage in the broker's cell as of the decision),
    the r2 rule, at k = 1.
  - **Stale quotes.** `decision_quotes` refuses a quote older than 5 minutes at the decision. The candidate is
    excluded and counted. It is never filled from Friday's last quote at the Sunday open.
  - **night_share.** In history it comes from the fold's training rows (cross-fitted). Every live and forward use
    takes v0's history night_share, never live exits.
  - **`--live-costs`** is sha-pinned. It is computed from the decision-time columns of live candidates in the
    pre-declared window 2026-10-01..11-06, at k = 1, with v0's night_share. Test:
    `test_live_costs_json_is_pinned_and_decision_time_only`.
- **v0 registration (rev 5, quant ruling 7 on #555):** v0 is registered only with an oracle record that names the
  rows sha256 and the engine's serving feature version, and that passed at the arm's tf. Test:
  `test_register_refuses_without_an_oracle_record_for_these_rows_and_this_feature_version`.
  - **Oracle record contract (rev 6, F2 on #542):** the oracle record carries rows_sha256, rows_feature_version,
    feature_version = the engine's serving feature version, and timeframes[tf].pass. #542 writes it and #555's
    `check_oracle` reads `timeframes[tf]`, so the two cannot drift apart.
- **Cost model allow-list (rev 5, quant ruling 8 on #555):** the rows' `cost_model_version` is allow-listed exactly as
  {hr-r2-vm-v2}, comparing the whole token before ':'. A prefix match is refused.
- Costs come from **dated priors** (no broker cost was measured in 2010-17). After rev 4, the dollar priors are dated
  through k. Each row carries `cost_model_version`.
- The model trains on **gross** r2 R at mid (clipped ±10 R). Reads use realised r2 **net** R.
- cost(x) is decision-time only: spread + commission + slippage at ub95 + expected swap over the arm's hold. It never
  carries a realised leg (PR #461: the replay's realised stop overshoot leaks the outcome).

**Features (point in time).** History: `history_replay.features_at`, as-of on `available_utc`. Live:
`feature_snapshots.decision_features`. #535 passed the latest-minute and the truncation tests (15m-1w: higher-timeframe
bars visible only at open + tf). **R1:** 7 of the 8 arms are 1m or 5m, so the leak suite (§4) adds truncation tests at
1m and 5m as well. They must pass before the read. The code parity oracle (max abs diff ≤ 1e-9, same NaN mask) must pass on ≥ 2,000
decisions per arm timeframe.

**Feature parity, Dukascopy vs broker (C5).** On the same decision bars from 2026-10-01 onward, features only and no
labels: Dukascopy replay vs each broker snapshot, same `ENGINE_MINUTES` window.
- **Column bounds, at both brokers (R2):**
  - rank correlation ≥ 0.9 (the sr-v3 A8 bar);
  - |mean difference| ≤ 0.1 of the broker sd;
  - sd ratio (Dukascopy / broker) in [0.8, 1.25].

  Rank alone is not enough: under the offset rule, a shift or rescale moves ĝ against cost(x) directly.
- A failing column is removed from the order in §3 before any label is read, and the next column takes its place, so
  the column count is unchanged.
- **An arm passes parity** only when every column of its final order passes. That is the `parity[arm] = pass` that
  #534 reads. An arm whose order cannot be filled with passing columns serves at the largest passing prefix count, or
  at intercept only. Its K stays booked.
- The report also gives, descriptively, the level difference in ĝ that the column differences imply: replay vs broker
  features through the v0 coefficients, with no labels.
- Predicted: `dist_vwap48_atr` (core-12 position 3) fails, because it is weighted by `tick_count`, and Dukascopy and
  broker tick counts differ by feed.
- By design the order holds none of the 8 source-scaled cost and tick columns (`em_*_cost`, `spread_*`, `tick_*`).
  Cost enters only as the offset. These are also the columns most likely to fail parity.

**The 38 vs 40 question does not bind.** No arm's capacity reaches 8 columns (§3). The two d1 columns
(`d1_atr_ratio_14_100`, `d1_rv_ratio`) sit outside core-12, so sr-v4 does not wait on that data fix.

**Live rows.** The 274 resolved live strategy rows (and every later one) are **training rows for learning versions
only** (§6). Their outcomes have already been seen in aggregate, in sr-v2 reports, so they are never evidence. The
evidence is the forward rows decided after v0's activation (§7).

## 3. Model and capacity (≤ 40 inputs, at n_eff)

**Model, per arm.** ĝ(x) = a + βᵀz, closed-form ridge in float64, as `objective.fit_offset`.
- Uniqueness weights, normalised so that Σw = n_eff.
- Prior λ = 540 effective rows (sr-v3 quant ruling 2). Intercept unpenalised. Median imputation and a frozen scaler
  from the training fold.
- Directional columns are multiplied by side.
- No grid, no tuning, no GBT, no selector.

**Keep iff ĝ(x) − cost(x) > 0** (`objective.keep_rule`). There is no threshold to fit, so there is no threshold to
leak (C5 "cross-fitted thresholds" holds trivially). **No calibration map, and none may be added (quant Q4).** ĝ's
level is the threshold. A fitted map would add a leak-prone parameter for no gain. Calibration is reported out of fold
only: calibration-in-the-large, and the slope with its CI, per OOF year. The risk to ĝ's level is a feed shift, and R2
handles that (§2).

**Capacity: the house Riley rule.** This is sr-v3 §2.3 (Q1) in its conservative form, with every column charged at
the arm's n_eff (ρ_x = 1). It is computed on the **smallest training fold, 2010-13**, because the first OOF year is
2014 (§4).
- With ridge df = n/(n + 540), the gate Σ 430·df/n ≤ 1 gives β columns ≤ (1 − 430/n)·(n + 540)/430.
- n_eff = min(Σu, Kish(u)) ÷ [1 + (m̄ − 1)·ρ_u,day], where u is the López de Prado average uniqueness over each label's
  [decision, horizon end), m̄ = Σm²/Σm of the per-day uniqueness mass, and the DEFF is floored at 1.
- **ρ_u,day (R3): the current D-12-xt binding per tf** = max(the D-12 bucket value, the xt-v1 re-run at the tf), the
  rule of `prereg-amendment-2026-11-28-sr-v3-d12-xt-per-tf.md`.
  - The xt-v1 file is `docs/research/rho-measurement-2026-11-28-xt-v1.json`, sha256 6be9e2b5...0ed15, the sha pinned in
    `config/data/sufficiency.yaml`. The D-12 file is sha256 58baedca...bdcf7.
  - Gold values: 1m 0.224, 5m 0.215, 15m 0.447. The card's prior floor `rho_day_le_60m` = 0.25 stays (quant ruling 2),
    so the charges are 1m **0.25**, 5m **0.25**, 15m **0.447**.
  - Rev 1 used the D-12 file alone (0.148). Eight counts fell at the new binding and are frozen at the lower value. RBR15 (2) is unchanged.
  - **Why RBR15 does not move with ρ.** It holds a median of 25 h, so its per-day uniqueness mass is about 0.96
    (1,850 Σu over 1,923 days): roughly one independent hold a day. m̄ is about 1, so 1 + (m̄ − 1)·ρ is floored at
    1 whatever ρ is. Recomputed at 0.148 and at 0.447: the DEFF is 1.00 both times and n_eff is 1,850.

**Columns, label-blind order:** core-12 (sr-v3 §3.1, rev 8): `side, tsmom_score, dist_vwap48_atr, rv_ratio, er_30,
bb_z_20, ret_16, ret_96, donchian_pos_20, adx14, compression_8_96, min_since_london_open`. An arm uses the first c
columns, after the parity removals of §2. c is frozen now, from the table below, and never recomputed from labels.

| Arm | tf | rows 2010-17 | days | median / max hold (min) | n_eff 2010-17 | n_eff fold 2010-13 | rev 1 c | **c (frozen, rev 2)** | card_inputs | live ~/day |
|---|---|---|---|---|---|---|---|---|---|---|
| Z2P | 1m | 28,837 | 2,067 | 17 / 4,608 | 6,183 | 3,064 | 10 | **7** | 8 | 12 |
| Z9D | 5m | 15,364 | 2,063 | 66 / 3,241 | 5,310 | 2,677 | 8 | **6** | 7 | 6 |
| Z10D | 5m | 14,988 | 2,067 | 36 / 3,166 | 5,435 | 2,701 | 8 | **6** | 7 | 7 |
| Z5P | 5m | 13,964 | 2,065 | 36 / 96 | 5,318 | 2,604 | 8 | **6** | 7 | 5 |
| Z3D | 5m | 13,597 | 1,933 | 36 / 3,166 | 4,060 | 2,266 | 7 | **5** | 6 | 25 |
| S1B | 5m | 9,220 | 2,060 | 66 / 4,651 | 4,338 | 2,215 | 6 | **5** | 6 | 7 |
| S1A | 5m | 4,675 | 1,761 | 66 / 1,951 | 2,815 | 1,680 | 4 | **3** | 4 | 7 |
| RBR15 | 15m | 13,602 | 1,923 | 1,516 / 6,136 | 1,850 | 969 | 2 | **2** (side, tsmom_score) | 3 | about 13 |

- Rows are #535's native-timeframe learn candidates. Live rates are the icm-probe and icm-demo record of
  2026-10-26..11-13 (replay-only amendment of 2026-11-24, rows table) and sr-v2 §4.
- **Read the table this way.** The red-box arm holds for a day or more, so 13.6k rows are worth only about 1.9k
  independent outcomes. The scalping arms are worth about 3-6k. **No arm can carry 38 inputs**: the largest budget, on
  the full 2010-17 sample, is 14. An intercept-only arm is a cost-and-level filter, a + 0·z − cost(x) > 0, and the
  training report says so.
- F1A (15m: 830 rows, n_eff 418, fold n_eff 369, c 0) is dropped at 0 K in rev 3 (§12).
- **card_inputs (R4)** = c + 1 (the intercept), never 0. That is the per-arm requirement #534 reads. A follow-up on
  #534 replaces its single per-unit `inputs` with this per-arm value.
- Input count per arm ≤ 7 + intercept, far inside the 40-feature live cap (`check_feature_cap`).

## 4. Validation: purged, embargoed walk-forward inside 2010-17

- Expanding yearly folds. OOF years 2014, 2015, 2016, 2017. Each trains on 2010-01-01..(year − 1)-12-31.
- **Purge:** a training row whose horizon end is at or after the test year's first decision minus the embargo is
  dropped.
- **Embargo:** max(1 d, the arm's longest learn horizon, rounded up to whole days). That is 1 d for Z5P, 2 d
  for S1A, 3 d for Z9D, Z10D and Z3D, 4 d for Z2P and S1B, and 5 d for RBR15. Fixed now from the maximum
  holds in §3.
- The column count c is the same in every fold and in the served fit, so the validated model is the served model.
- The served v0 is refitted on all of 2010-17, with the same c, λ and scaler rule.
- **Leak suite (Stage 0, 0 K, must pass before the read):**
  - truncation invariance: perturbing every label decided or resolved at or after a fold start leaves that fold's
    scores unchanged;
  - **feature truncation at 1m and 5m (R1)**, as well as #535's 15m-1w: for random history decisions, features
    computed on bars truncated at the decision equal the full-store features;
  - feature shift: +1 bar must move the scores, −1 bar must not;
  - shuffle: labels permuted in day blocks give OOF AUC inside 0.5 ± 4·SE;
  - a planted 1-bar look-ahead and a planted 0.52-AUC leak both fail. Rev 5 (B2) names the tests:
    - `test_a_one_bar_forward_feature_shift_moves_scores_and_a_backward_shift_does_not`;
    - `test_a_planted_0_52_auc_leak_fails_the_shuffle_leg`, run per arm at its OOF n;
  - **minimum detectable leak AUC (rev 5).** Each arm reports its minimum detectable AUC, 4·SE: about 0.019 for
    Z2P, about 0.048 for S1A. Where 0.52 is below that, the report says so, and truncation invariance (which
    is exact) is the binding leak check for that arm;
  - **leak-suite rulings (a) and (b) (rev 6, quant on #555, signature comment 7256436160 on #563, text verbatim):**
    "Feature shift: +1 bar is a harness control (≥ 99 % of ĝ change, max |Δĝ| > 0, every shifted row's available_utc_max after the decision; its AUC change reported only); −1 bar is one-sided (refitted OOF AUC may fall but must not rise by more than 4·SE). Planted leak: target max(0.52, 0.5 + 1.5·MDE) per arm, caught on every arm; the card's 0.52 run and reported, detectable or not. The binding leak checks for every arm are the exact ones: label truncation invariance, feature truncation at 1m-1w, the availability raise and the 2,000-decision oracle."
  - any 2018+ or holdout row raises (§2);
  - an oracle canary of +0.05 R in gross is recovered.

## 5. History reading rule (written before any label is read; a seen screen, never evidence)

Per arm, on OOF 2014-17. The stationary day-block bootstrap: 10,000 draws, mean block 5 days, seed 20261129.

**S = mean(net × keep) − max(0, mean net)**, per candidate, on net_eq (§2): r2 net R with the volatility-matched
spread. Every net in this section (S, Δ at history cost, kept mean net) is net_eq. 2× cost doubles the matched
cost(x). The native bid/ask net is a sensitivity, read only after the primary read exists.

| Verdict | Rule | Consequence |
|---|---|---|
| **HARMFUL** | Δ = mean((keep − 1)·net), the filter minus take-all, has a one-sided 95 % upper bound < 0. The filter rejects candidates that win. **Rev 4 (M1): Δ is also computed with costs at the arm's live median cost(x) in R; HARMFUL if either one-sided 95 % upper bound is < 0. Spread_R per arm-year is reported. Rev 5: the history leg reads net_eq (§2); the live-cost leg uses the live keep set keep_live = 1[ĝ − c_live > 0] with net_live = gross − c_live, not the history keep (test `test_live_cost_harmful_leg_uses_the_live_keep`)** | the arm is **not served**. Its K stays booked |
| **SCREEN-POSITIVE** | S ≥ +0.05 R with one-sided 95 % lower bound > 0; kept mean net_eq > 0; gross skill, k·(kept gross − all gross), ≥ 0; S (net_eq) ≥ 0 at 2× cost with the keep set fixed, where 2× cost doubles the matched cost(x); ≥ 100 kept rows over ≥ 30 days | served; reported with its S split (gross skill / cost avoidance / base). Holm across the 8 arms (7 if RBR15 fails) is reported, not gating. **The only class that may enter confirm (§7, R7)** |
| **NULL** | anything else | served (owner directive, learning class); reported |
| **ABSTAIN** | fewer than 100 kept OOF rows or 30 kept days | served as it is; its demo keep share is near 0 by construction |

- The verdict never upgrades to evidence. Confirm is read only under the entry rule of §7 (R7). On demo, the only
  evidence is forward.
- **The training report** (`docs/research/sr-v4-training-report.md`, descriptive, never a selector) gives per arm:
  - counts and n_eff, c, and the parity removals;
  - the leak suite;
  - OOF AUC, IC, calibration-in-the-large and the slope with CI per OOF year, and keep share;
  - S and its split, Δ, and score decile × net R;
  - half-split coefficient signs;
  - the 2014-17 per-year S;
  - and v0's keep share on 2017, which is the breaker baseline (§6).

**Power of the history screen** (σ 1.2 R, keep 0.4, OOF n_eff about half the learn n_eff): the one-sided 5 % test of
S > 0 at a true S of +0.05 R has power 0.98 for Z2P, 0.91-0.96 for the 5m arms except S1A (0.80),
and 0.64 for RBR15. These are at the rev 2 n_eff. With the point bar S ≥ +0.05 R as well, power at exactly +0.05 R is about 0.5 by
construction. The screen is powered for the scalping arms, and weak for the red-box arm.

## 6. Demo serving, explore sample, retraining and rollback

**Scope.** Demo accounts only. Each arm is served through a **new learning-class arm**, `<ARM>V4` (for example RBR15V4).
It has the arm's frozen rule body, role `learning`, and its existing random control as the twin (named control, or
matched stop within 10 %). The retired row stays retired: "no entry on any account, ever" (replay-only amendment
2026-11-24, rule 1). The arm's replay-only row keeps recording every candidate, so the take-all counterfactual is
complete.

**Phases.**

| Phase | What | Target |
|---|---|---|
| A, shadow | v0 of every non-HARMFUL arm scores every candidate of its replay-only row (`shadow_scoring`, spec `sr-v4`, the L-cw `LogitModel` export of `sr_v3_serve`, keep by ĝ − cost(x)). Forward evidence starts here **on completion** of the ordered steps in §9 (sign → K booked → relabel and parity → leak suite → fits). No waiting period: the P1 clock starts at activation |
| B, gate 15m | RBR15V4 only, on icm-probe. `GATE_SPECS = {"sr-v4"}`, hook keep rule ĝ − cost(x) > 0. icm-demo follows 7 days later if the operational checks of sr-v3 L2 hold | **on completion** of Phase A and the trading-safety review of the hook. The deploy day is an ops choice, with no effect on bias |
| C, gate 1m/5m | the 7 scalping arms, once the three sr-v3 F3 conditions are met per cell: ≥ 200 shadow decisions with p95 vector wait ≤ 5 s; the wait charged in cost(x); fail-closed share ≤ 5 %. Until then they stay in Phase A (`GATE_EXCLUDED_TFS`) | **on completion** of the F3 measurement in Phase A |

**Fail closed, unlike sr-v3.** For a `<ARM>V4` arm, the pre-model rule is **refuse**, not keep-all, because the rule
behind it is retired for losing. A missing, stale or refused model, a missing vector, or a suspension means no entry.
It is logged `model_gate:stale` and the replay label is kept. Exits are never touched. Trading-safety co-signs the
execution side (Q5). **Conditions (quant R5):**
- (i) The forward evidence read scores v0 on **every** replay-only candidate, including those where the live gate
  failed closed. Evidence never depends on whether serving was available.
- (ii) A fail-closed candidate is logged with **propensity 0** and is left out of the IPW estimate in P4. **Explore
  never sends while the gate is failed closed.**
- (iii) The fail-closed share is reported per arm, overall and by session and ATR tercile. Missing vectors cluster in
  fast markets, so a high share would bias the fill sample.

**Explore sample.**
- A randomised 10 % of model-rejected candidates is still sent: `explore_u(candidate id) < 0.10`, assigned before the
  RiskGate.
- Propensity is logged for every candidate: 1.0 for a kept one, 0.10 for a rejected one in the explore draw, 0 for
  a fail-closed one (R5). A refused explore candidate is logged `explore_refused`.
- Explore applies only to model-rejected candidates of a live, non-failed-closed gate.
- Explore orders pass the RiskGate at the arm's normal size, never larger. They count toward every cap, drawdown halt,
  kill switch and money stop.
- They are excluded from edge reads and n. They are used for the replay-vs-fill check and the secondary IPW estimate
  (§7).

**Continuous retraining (learning versions, demo only).**
- **Weekly refit,** Sunday after the 21:00 UTC data cutoff. The data are 2010-17 history plus every resolved live row
  of the arm, with live rows up-weighted by `LIVE_UPWEIGHT` = 1 + 2·2^(−age/13 weeks) (sr-v3 constant). Spec, c,
  columns, λ and the scaler rule are unchanged.
- **No daily head.** At 2-25 candidates a day per arm, the sr-v3 `MIN_UPDATE_ROWS` of 50 would rarely fire.
- **Every version** gets a sha over body, training manifest and cost version, plus a lineage row. Every scored
  candidate stores the sha of each version that scored it.
- **Pre-serve check** (automatic, K 0), else the parent stays:
  - fail-closed load;
  - parity on the last 500 vectors;
  - a deterministic artifact;
  - a keep share on the last 4 weeks of candidates within ±50 % relative of the parent's and above the breaker floor.

**Harm and rollback test (anytime-valid; this is what "auto-rolled back on harm" means).**
- **H-child, per learning version vs its parent.** Paired on the same forward candidates: d = (keep_child −
  keep_parent)·net. Only the decisions that differ contribute, so the variance is small and the test is fast. Per-day
  sums, rows clipped ±10 R. A predictable plug-in empirical-Bernstein confidence sequence (Waudby-Smith & Ramdas 2024,
  *JRSS-B* 86(1); Howard et al. 2021, *Ann. Statist.* 49(2)), α 0.05.
  - Upper bound < 0: **rollback** to the parent at the next decision. The version is quarantined, never served again,
    and logged and posted.
- **H-v0, per arm, v0 vs take-all.** d = (keep_v0 − 1)·net on every forward replay candidate. Upper bound < 0
  (the filter rejects winners): the arm's gating is **suspended**. Its `<ARM>V4` sends nothing, and v0 keeps scoring
  in shadow for the record.
- Both run continuously from Phase A, on replay labels, so they need no fills. A simulation test asserts a false-alarm
  rate ≤ α at any stopping time, and detection of an injected −0.15 R.
- **Detection (80 %, σ 1.2 R, DEFF 1.3, α 0.05):** −0.30 R per affected candidate in about 480 candidates, −0.15 R in
  about 1,400, −0.05 R in about 11,500. For H-child the count is of disagreeing candidates only.
- **Fast label-free guard:** the sr-v3 keep-rate breaker. Keep share over the trailing 50 candidates or 5 trading days
  (whichever is longer) below max(0.25 × v0's 2017 keep share, 5 %), or every gated candidate refused on 2 consecutive
  days with ≥ 10 candidates: revert to the parent.
  - Exception: an arm whose v0 2017 keep share is itself below 5 % is exempt from the floor. Refusing nearly
    everything is its expected behaviour, not a fault.

**Scope of every live action.** The gate, explore, refit, rollback and suspension act only on a new entry's first unit,
before the RiskGate. They never see or change a stop, target, time exit, size, cap, pyramid add, kill switch or exit.

## 7. What live evidence promotes a filter

**The evidence object is the frozen v0 per arm.** Its K is booked once (§9). It is scored on **forward replay-only
candidates decided after its Phase A activation**. Replay labels cover every candidate, kept or rejected, so the
counterfactual is complete whatever is served. Learning versions serve, but they are never evidence (sr-v3 quant ruling
4). A learning version can replace v0 as the evidence object only through ADR 0106 §6: it beats v0 for 30-60 days
after costs, in a new card, K +1.

**Promotion read, continuous and anytime-valid, per arm. Every item must hold:**

| # | Condition |
|---|---|
| P1 | ≥ 30 calendar days since v0's activation (ADR 0106 §6); ≥ 200 forward candidates, ≥ 100 kept over ≥ 10 days, ≥ 50 control candidates in the same window (sr-v2 minimums) |
| P2 | An e-process for "kept-row mean r2 net R > 0" (predictable plug-in betting or EB, Waudby-Smith & Ramdas 2024). It rejects under **e-BH at q = 0.10. The family is every registered arm (8), served or not (R6)**: a HARMFUL, unserved or suspended arm stays in the family with its e-value (1 if never served). Wang & Ramdas 2022, *JRSS-B* 84(3) *(unverified this session)*. A lone discovery needs e ≥ m/q: 80 at m = 8, 70 at m = 7 |
| P3 | Point estimates: kept mean net ≥ +0.05 R; kept − take-all ≥ +0.05 R; kept − random control ≥ +0.05 R; gross skill ≥ 0. A pass whose gross-skill CI holds 0 is labelled **cost-avoidance-led** |
| P4 | Fill check: on kept and explore fills, mean(fill net − replay net) has a 90 % CI holding 0 or > −0.05 R. Otherwise P2 and P3 are re-read on fills with IPW (weights 1 and 1/0.10; fail-closed candidates, propensity 0, excluded per R5) and must pass there too |
| P5 | ADR 0106 §2 sizing: the kept trades, sized as if at ≤ 1 % risk per trade under the real-money limits, never breach the 2 % daily loss and stay under the 15 % drawdown |

- **A promotion grants** a demo strategy arm (out of the learning class) and a ledger-stamped evidence version.
- **It does not grant real money.** That still needs `research_gates` (DSR ≥ 0.95 at registry K on ≥ 200
  model-filtered trades), 2-3 months of paper that meet ADR 0106's goals, the paper → tiny-live gate, and the owner's
  unlock phrase.

**Power at the given counts (the honest part).** σ 1.2 R per kept row, DEFF 1.3, 80 % power, kept rows needed:

| True kept-mean edge | fixed-n, α 0.05 | anytime-valid, α 0.05 | anytime-valid, e-BH lone (α ≈ 0.009; 0.0125 at m = 8, about the same) |
|---|---|---|---|
| +0.05 R | 4,630 | 11,460 | 14,950 |
| +0.10 R | 1,160 | 2,870 | 3,770 |
| +0.15 R | 510 | 1,380 | 1,810 |

- At a keep share of 0.3 and the live rates in §3, the busiest arm (Z3D, about 25 a day, so 7.5 kept a day) needs
  about **240 session days at +0.15 R** and about 500 at +0.10 R. RBR15 needs about 465 and 970. Every other arm needs
  more than 500 at +0.15 R.
- **No realistic filter is promoted on forward evidence before late 2027.**
- The sr-v2 gate (200 OOS rows, keep 2/3) has power 0.29 for a true +0.05 R edge and 0.57 for +0.10 R. It is kept
  only as the P1 floor, never as the test.
- ~~The only powered route to evidence on these arms is a confirm read of the frozen v0s (2018-01..2025-09, n_eff
  thousands per arm).~~ **Struck by the 0 K text amendment of 2026-11-29**
  (`prereg-amendment-2026-11-29-sr-v4-confirm-untestable.md`, quant Q8 on #541). Confirm is **not** powered: H-104
  S0-3 governs. Gold confirm holds 149 graded days, all in 2018, which is about 370 pooled n_eff under charge A. Any
  confirm entry is recorded UNTESTABLE unless D-1 grades more gold months. Confirm is needed only for an edge claim or
  real money, never for serving on demo.

**Confirm-entry rule (quant Q6 / R7), fixed now, before the history read:**
- **Who enters.** Arms SCREEN-POSITIVE at §5 enter the next batched confirm, under Holm, at K +1 each. No other arm
  enters: no NULL, ABSTAIN or HARMFUL arm, and no arm chosen after seeing forward data.
- **What is frozen.** Each entrant's v0 sha256 (body, scaler, manifest, cost version) is recorded in the registry
  before the confirm read, and that artifact is scored with no refit.
- **One read.** Confirm is read once per hypothesis, and the real K carries into the deflated Sharpe.
- **Registry check (R7), done 2026-11-29 on what is local:**
  - The Mac mirrors `state/research_registry.jsonl` (3,353 rows, last written 2026-11-07), `window_reads.jsonl`,
    `sprint3000_reads.jsonl` and `catalogue_reads.jsonl` hold **0** confirm reads of these six rule bodies
    (tick_surge, run_fade, round_break, session_vwap_fade, hurst_band_break, redbox_break) or of the 11 rev-1 arm ids.
  - In the docs:
    - the red-box history card (H-99) closed at learn STOP and read neither confirm nor test_old;
    - the Z* arms' H-90 reads were live cost budgets, not confirm.
  - **Count found: 0.**
  - These mirrors are stale. Before K is booked, the evaluator re-runs the check on the brain's
    `state/research_registry.jsonl` (PD ruling 2026-11-09, `goldbot/research/registry_sync.py`) and records the
    confirm-read count from that file. Any arm whose rule body already had a confirm read cannot enter (confirm is once per
    hypothesis), and is reported.

## 8. Kill rule

| # | Trigger | Action |
|---|---|---|
| K1 | H-child fires | rollback to the parent; the version is quarantined |
| K2 | H-v0 fires, or the kept-row confidence sequence for v0 has an upper bound < 0 (kept trades lose against abstaining) | the arm's gating stops and `<ARM>V4` sends nothing; v0 shadow-scores for the record; re-entry only through a new card (K +1) |
| K3 | Futility: an anytime-valid upper bound for the kept mean < +0.05 R with ≥ 500 kept forward rows, or 2027-06-30 with no promotion (and no confirm pass under R7) | "arm + sr-v4 filter" is retired in `hypotheses.md` |
| K4 | Family: every arm is NULL, HARMFUL or ABSTAIN at §5 **and** K3 fires for every served arm | "price-only per-arm filters on the retired gold arms" is retired as a family; no re-test without a new information block |
| K5 | Operational: breaker trip, a stale model, or a hook error | fail closed (§6); the arm sends nothing until a new version passes the pre-serve check |

**Real money excluded in code.** The hook gates and samples only when `cfg.mode == "demo"` and `risk.gate.is_demo`
holds at the signal. Config validation rejects `model_gate: true` on any non-demo account. Test: a non-demo account with
`model_gate: true` never gates, never samples and never sends a `V4` arm, and a WARN is raised.

## 9. K and dates

| Item | K |
|---|---|
| Stage-0 counts (#535), parity report, Riley capacity, leak suite | 0 |
| **v0 fit per arm, booked before any OOF statistic is computed** (C5: "every sr-v4 per-arm fit is a registry trial") | **+1 × 9 = 9** (RB1H dropped at 0 K, Q2; F1A dropped at 0 K, rev 3) |
| Confirm read of a SCREEN-POSITIVE v0 (R7) | +1 per entrant, booked before the read |
| Learning versions (weekly refits), harm sequences, rollbacks | 0, under the sr-v3 quant ruling 4 conditions: automatic and pre-specified, never evidence, `evidence_class: learning_version`, `counts_toward_reads = false` (Q3, approved) |
| Forward promotion read of v0 | 0 more: one anytime-valid read covers every look, under the arm's single row (Q3, approved) |
| Renewing the RBR* replay-only `end_utc` (Q7) | 0, **only if the rule body is byte-identical** (same `config_hash`, only `end_utc` changes), decided before 2026-12-31 and before any forward read. Any other change is a new card |
| Any human choice made after seeing a sr-v4 outcome | +1 each (A2) |
| `<ARM>V4` learning arm ids | the same row as the arm's v0 (one hypothesis: "arm + sr-v4 filter"; Q3) |

- Worst case **9** now, plus 1 per confirm entrant. Against the 2026Q4 budget of 3,500 (ADR 0073), with the registry at about 7,000 cumulative after
  H-101 (6,998). The deflated Sharpe uses the real registry K.

**Dates (fastest honest route).**

Event-driven. Each step starts **on completion** of the one before, in this order (quant). The trainer
`sr_v4_train.py` and the hook are built in parallel with steps 1-3.

| # | Step | Starts |
|---|---|---|
| 1 | quant signature | on this revision |
| 2 | K 8 booked (7 if RBR15 fails its pre-declared gate) (after the R7 registry check on the brain's `state/research_registry.jsonl`) | on 1 |
| 3 | r2 relabel of the 8 arms' learn rows with `cost_model_version` (data-engineer, item 278); parity report on 2026-10-01+ bars, features only; columns fixed | on 2 |
| 4 | leak suite, including the 1m/5m truncation tests (R1) | on 3 |
| 5 | v0 fits and the training report | on 4 |
| 6 | Phase A, shadow scoring of every non-HARMFUL v0, with the harm sequences | on 5. The forward clock starts here |
| 7 | Phase B, the 15m arms gate on icm-probe | on 6 and the trading-safety review of the hook (keep rule ĝ − cost(x) > 0, fail closed, `GATE_SPECS`); icm-demo +7 days if `gate_fail_open` < 5 %, no breaker trip and no hook error |
| 8 | Phase C, 1m/5m gating | on F3 being met per cell |

- **Fixed dates.** RBR* `end_utc` 2026-12-31: renew before it, byte-identical (Q7), or RBR15's forward evidence stops.
  K3 futility: 2027-06-30.
- **Not compressed.** The parity report comes before any label read, and the 1m/5m truncation tests come before the
  read.

## 10. Frozen constants (a change is a new `SPEC_VERSION` and new K)

| Constant | Value |
|---|---|
| `SPEC_VERSION` | `sr-v4` |
| `ARMS` | the 9 of §1, native timeframes (RB1H dropped, Q2; F1A dropped, rev 3) |
| `LEARN` | 2010-01-01 ≤ decision and horizon end < 2018-01-01 |
| `OOF_YEARS` | 2014, 2015, 2016, 2017 |
| `ORDER` | core-12 (sr-v3 §3.1 rev 8), after parity removals |
| `CAPACITY` | Z2P 7, Z9D 6, Z10D 6, Z5P 6, Z3D 5, S1B 5, S1A 3, RBR15 2 (rev 2, R3) |
| `CARD_INPUTS` | CAPACITY[arm] + 1 (the intercept), never 0 (R4) |
| `EMBARGO_DAYS` | Z5P 1, S1A 2, Z9D 3, Z10D 3, Z3D 3, Z2P 4, S1B 4, RBR15 5 |
| `PARITY` | rank ≥ 0.9, \|mean diff\| ≤ 0.1 broker sd, sd ratio in [0.8, 1.25], at both brokers; arm passes only if every column of its final order passes (R2) |
| `LAMBDA_ROWS` | 540 |
| `RILEY_PER_PARAM` | 430 |
| `RHO_U_DAY` | 1m 0.25, 5m 0.25, 15m 0.447: D-12-xt binding (max of D-12 and xt-v1, xt-v1 sha 6be9e2b5... pinned in `config/data/sufficiency.yaml`), floored at `rho_day_le_60m` 0.25 (R3) |
| `CALIBRATION_MAP` | none, never added (Q4) |
| `CLIP_R` | 10 |
| `VOL_MATCH` | `stop_usd` arms: k(t) = L_tf(t) / L_REF[tf]; L_tf = median ATR14 of the arm's decision bars over the prior 60 sessions; L_REF[tf] = the median ATR14 over every session in the broker stores 2026-10-01..2026-11-06 (about 27 sessions; mean of icm and vantage), frozen with its input sha; stop, target, slippage and commission × k; swap dated on the decision price; rev 6: k computed for every arm, RBR15's structural stop not multiplied but its slippage, commission, spread term and $1/$40 band are; S1A/S1B $3/$6 clip edges × k; Z3D/Z10D $10 handles literal; ±25 % stop/ATR gate per arm, a failure drops the arm at 0 K (rev 4 H1, rev 6 rulings 2-4) |
| `SENSITIVITY` | literal-$ rows: one pre-declared sensitivity, reported, never selected; c is never raised (rev 4) |
| `SPREAD_MATCH` | history spread_term = k · s_REF[tf] · spread_dec(t) / S60(t); S60 = median decision-time quoted spread over the prior 60 sessions; s_REF[tf] = median broker quoted spread over the broker stores 2026-10-01..11-06 (mean of icm and vantage), frozen with its input sha; §5 reads net_eq, native net reported only; live k = 1 and quoted spread (rev 5, B1) |
| `LIVE_UB95` | max(0.15, measured per-leg slippage ub95 in the broker cell as of the decision), k = 1 (rev 5) |
| `QUOTE_MAX_AGE` | 5 min at decision; older is refused and counted (rev 5) |
| `LIVE_COSTS` | sha-pinned; live candidates' decision-time columns, 2026-10-01..11-06, k = 1, v0's night_share (rev 5) |
| `HARMFUL_COSTS` | Δ at history costs **and** at the arm's live median cost(x) in R; HARMFUL if either upper bound < 0 (rev 4, M1) |
| `KEEP_RULE` | ĝ − cost(x) > 0 |
| `EXPLORE_P` | 0.10 |
| `LIVE_UPWEIGHT` | 1 + 2·2^(−age/13 weeks) |
| `ALPHA_HARM` | 0.05 |
| `Q_EBH` | 0.10 over every registered arm (8; 7 if RBR15 fails its gate), served or not (R6) |
| `MIN_FWD` | 30 days, 200 candidates, 100 kept, 10 kept days, 50 control |
| `MIN_EDGE_R` | 0.05 |
| `BOOT`, `MEAN_BLOCK_DAYS`, `SEED` | 10,000, 5, 20261129 |
| `FUTILITY_DATE` | 2027-06-30 |

## 11. Quant rulings (comment 7252997953 on #537, applied in revision 2)

- **Q1: approved**, with c recomputed under R3.
- **Q2: RB1H dropped** at 0 K. RBR15 stays. F1A was then dropped at the signature (rev 3, §12).
- **Q3: approved** as written.
- **Q4: no map**, and none may be added.
- **Q5: sound**, under the R5 conditions; trading-safety co-signs the execution side.
- **Q6: yes in principle**, under the R7 entry rule (§7).
- **Q7: 0 K** only if byte-identical.

The questions as asked in revision 1 are kept below for the record.

- **Q1. Capacity.** Is the conservative Riley form (ρ_x = 1, every column at the arm's n_eff, smallest fold 2010-13)
  acceptable for per-arm fits, with c frozen in this card rather than recomputed at Stage 0?
- **Q2. RB1H.** H-99 retired red-box variants "without a new mechanism". Is the cost-offset gate (keep iff predicted
  gross > decision-time cost) a new mechanism? If not, RB1H is dropped at 0 K, and K is 10.
- **Q3. K accounting.** One row per arm for v0; learning versions at 0 K under ruling 4; the anytime-valid forward read
  adds no K per look; the `V4` arm id shares v0's row. Is this the reading of C5's "every per-arm fit is a registry
  trial"?
- **Q4. Calibration.** The offset form needs no threshold, and calibration is reported only. Is any calibration map
  required? If it is, it is cross-fitted inside the history folds only.
- **Q5. Fail closed** for `V4` arms (sr-v3 fails open). Trading-safety must co-sign this.
- **Q6. Confirm.** It stays sealed here. Should the frozen v0s enter the next batched confirm under Holm (K +1 each)?
  It is the only route powered before 2028 (§7).
- **Q7. Ops.** Renewing the RBR* replay-only `end_utc` before 2026-12-31 is a new frozen body at 0 K (never read for
  edge). This is a PD + RD config decision, not owner.

## 12. Known failed in this area (do not re-test)

| Item | Result |
|---|---|
| Z1P + sr-v4 filter (dropped 2026-11-30, rev 6, 0 K, quant ruling 1 in comment 7256401145 on #542) | not registered: the volatility-matched history stop/ATR differs from live by 0.257, against the pre-declared ±25 % gate, with no pre-declared remedy. It may return only in a new card that fixes the live window and sample size before measurement, label-blind |
| F1A + sr-v4 filter (dropped 2026-11-29 at signature, 0 K, quant comment 7253042774 on #537) | not registered: its fold n_eff of 369 is under 430; the SE of its keep level, about 0.06 R, is close to its 0.074 R cost; history-screen power 0.24 |
| H-101 zoo-v1 (B1-B5, F1-F3 on the same 10 arms, W2 bps labels, 40 inputs, keep 2/3) | NULL, edge +0.004 to +0.0065 R, K 8 |
| sr-v2 live-only per-arm logit | rows insufficient (274 live strategy rows); never judged |
| sr-v3 gold dense-label bodies 15m-4h | intercept-only, keep 0 |
| H-104 zoo-v2 / SEQ-1 / RL-X1 / agg-v1 on gold | UNTESTABLE (S0-3) |
| H-99 RB1H / RB4H take-all | STOP: net −0.159 / −0.162 R. An RB1H cost-offset filter is the same kind of variant (quant Q2, 2026-11-29): not registered |
| R-15 box break and close, 15m | net −0.297 R |
| Specialists' LightGBM retrain; H-62 meta-labeller | retired 2026-11-13: shadow AUC 0.44 on 145; 0 model rows |

## 13. Owner-only decisions

None are assumed:
- Demo serving, the explore sample and retraining follow the owner's directive of 2026-11-25. Re-activating retired
  rule bodies as demo learning arms is a PD + RD decision (demo caps removed 2026-11-25).
- No spend.
- Real money, sizing and live unlock stay owner-only, and this card touches none of them.

## References

- López de Prado, M. (2018). *Advances in Financial Machine Learning*, Wiley: ch. 3 (meta-labelling), ch. 4 (average
  uniqueness), ch. 7 (purged and embargoed CV). Methods, no sample.
- Riley, R. D. et al. (2020). Calculating the sample size required for developing a clinical prediction model. *BMJ*
  368:m441 *(unverified this session)*. The house 430-per-parameter rule is sr-v3 §2.3.
- Howard, S. R., Ramdas, A., McAuliffe, J., Sekhon, J. (2021). Time-uniform, nonparametric, nonasymptotic confidence
  sequences. *Ann. Statist.* 49(2). Cited in sr-v3 §5.5.
- Waudby-Smith, I., Ramdas, A. (2024). Estimating means of bounded random variables by betting. *JRSS-B* 86(1). Cited
  in sr-v3 §5.5.
- Wang, R., Ramdas, A. (2022). False discovery rate control with e-values. *JRSS-B* 84(3) *(unverified this session)*.
- In-house: ADR 0067 (W2 windows), ADR 0073 (2026Q4 budget), ADR 0098 (obj-v1), ADR 0106 (aims); the sr-v2 and sr-v3
  cards; PR #533 quant C5 and C6; PR #535 counts.
- Power arithmetic: normal-mixture boundary, one-sided, ρ tuned at 500 rows; σ 1.2 R (`SD_R`); DEFF 1.3. No data
  read.
