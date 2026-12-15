# Pre-registration: `box-learn-v1`, a multi-timeframe box break+close model that learns entry, stop and exit LEVELS from point-in-time indicators, plus an honest indicator-combination read (H-114)

Principal ML researcher, 2026-12-15. Owner directives 2026-12-15 (his words): "it can learn from break and close box
strategy together with money flow indicator and as many as required"; "the deep learning model should focus on the
levels to enter and exit based on indicators"; "for multiple time frames"; "and learn which combination of indicators
are profitable". Standing: no added spend; "retrain and fine tune weights based on the output".

Written **before any box-learn-v1 candidate count, label, fit or statistic exists**. Nothing is run, read or booked by
this card. **Status: rev 2, quant-reviewer SIGN WITH CHANGES on rev 1 (2c115191); findings 1-8 applied here (§14).** Findings
1, 7 and 8 bind before any label is computed. Demo only; real money never.
Holdout 2025-10-01..2026-09-30 sealed. test_old and confirm are read once each, after a learn PASS (§6).

## 0. Evidence and honest prior

| Fact | Value | Source |
|---|---|---|
| Owner rule, 15m frozen roster (with MFI gate) | gross +0.030 R, t 1.61, n 5,684; net −0.297 R; 0 net-positive years; STOP | `hypotheses.md:284` (R-15), `:415` (H-50) |
| MFI ablation | never run (lapsed) | `hypotheses.md:416` (H-51a) |
| Box breaks 15m-4h on 2018-25, three exits | net −0.199 / −0.288 / −0.206 R; **confirm window is CONFIRM-SEEN for this family** | `hypotheses.md:466` (H-80 R2), `:672` |
| Red-box 1h/4h vs random ladder | net −0.159 / −0.162 R; Δ vs random −0.008 / −0.054 R | `hypotheses.md:677` (H-99) |
| Meta-label over box-break candidates (ML-M2, 1.0 ATR structural stop) | top decile net −0.513 R; "a cost problem, not a model problem": stop median $0.61-0.94, cost 0.5-0.75 R | `meta-label-screen-2026-11.md:12-17,54-57`; R-20 `hypotheses.md:290` |
| R-20 reopening condition | "a new information source ..., not a new algorithm or a new subset of these columns" | `hypotheses.md:290` |
| geo-v1 (exit templates + skip over 8 retired arms, incl. RBR15) | ABSTAIN: keep 0.0, base arms −0.341 R/event, skip-all won | `prereg-2026-12-11-geo-v1.md:459` |
| Limit entries in retail setups | RS-1's only "edge" was adverse limit-fill selection in its twin | `hypotheses.md:289` (R-RS) |
| Today's ATR ($/oz) | 15m 8.01, 1h 17.73, 4h 36.61, 1d 87.63 | `costs-binding-2026-10-18.md:149` |
| Realised vs charged round trip, icm 12-01..12-14 ($/oz) | all 0.38 vs 0.23 (1.65x); New York 0.578 vs 0.23 (2.5x); Asia 0.34 vs 0.272 | `docs/process/scorecards/2026-12-15.md:75` |
| Rule code | `goldbot/specialists/box_break_close.py:58-87` (`decide_with_stop`, `force_mfi`, `stop_atr`), constants `:43-51` | repo |

**What is and is not new.** The owner rule has a small positive gross edge (t 1.61). Costs are what kill it. The new
elements are: (i) the levels are learned (pullback limit entries, wider ATR stops, higher-timeframe targets), which
moves cost in R, the stated cause of ML-M2's failure; (ii) the MFI, trend and box gates become features, not filters;
(iii) multi-timeframe box and MFI context (15m to 1w), which no earlier screen used; (iv) the 1h to 1w variants, where
cost in R is 2 to 10 times smaller. All four are still **bar-derived**, so this is **not** a new information source
in R-20's sense. **It is a re-test of the R-15/R-20 family under the owner's directive** (retired_id R-15/R-20), and K
is charged in full (§9).

**Directive exception to R-20 (condition not met; RD and quant 2026-12-15, owner rule 11-26). Falsifiable claim: cost
in R drops at higher T or with wider stops while the gross edge per ATR survives. Stage 0 reports C_all gross per ATR
by T, label-blind. If the verdict is NULL, ABSTAIN or HARMFUL, every bar-derived box model on 5m-1w is closed with no
further directive exception.**

**Prior.** P(learn PASS) about 8 %. P(PASS through test_old and confirm) about 3 %. Most likely outcome: ABSTAIN or
NULL at 15m/1h, with too few events at 1d/1w for a read. The per-timeframe cost table (§1 Stage 0) is informative
whatever the verdict. P(at least one combination rule confirmed, §8) about 10-15 %.

## 1. Candidates (one family; timeframe is a variant)

- **Event:** bar t of timeframe T closes through a replica box edge by ≥ 0.2 box heights with a body the same way.
  This is `decide_with_stop` with `force_mfi=True`, with no trend gate, no golden-zone gate and no stop-fit skip.
  Both sides. Boxes are `smc_replica` / `ReplicaParams()` boxes in force at t (prefix-invariant,
  `tests/test_box_break_close.py`). One candidate per (T, bar, side). Candidates on different T overlap in time:
  the event key is (T, decision_utc, side), and SEs are clustered on ISO week across timeframes and sides (§6).
- **Timeframes:** 15m, 1h, 2h, 4h, 1d, 1w. **5m** enters only if Stage 0 shows median decision-time cost ≤ 0.10 R at
  the S1 stop (expected: no; about 0.12 R at today's ATR).
  Hold (bars): 5m 96, 15m 96, 1h 48, 2h 36, 4h 24, 1d 10, 1w 6.
- **Stage 0 (label-blind, K 0, read before the fit):** candidates per T × year × side, feature coverage, and the
  **median decision-time cost in R per T × stop template**. This is the table the owner reads to see where costs stop
  killing the edge. It reads no outcome. Also label-blind: the share of templates masked by the minimum-lot rule (§2),
  per T.
- **Stage 0, the R-20 exception's test quantity:** C_all **gross** mean per candidate in ATR_T units, per T, computed
  inside the Stage 0 job without exposing net R, the model or any template other than C_all. It is reported, not
  gated. Its purpose is to show whether a gross edge per ATR exists at higher T for the cost drop to act on.

## 2. Action space: a finite menu of level templates (frozen)

Levels are in normalised units: box heights h of the broken box, or ATR14 of T, measured from the break close c_t.
R is the template's own stop distance from its fill price. 4 entries × 3 stops × 4 exits = **48 templates, plus
skip**.

| Axis | Options |
|---|---|
| Entry E | E0 market: mid open of the 1m bar at decision + send delay (geo-v1 entry rule). E1 limit at the broken box edge. E2 limit at 50 % of the broken box. E3 limit at EMA20(T). A limit lives for 4 bars of T. |
| Stop S | S0 structural: broken box far side ± 0.1 ATR (the roster's). S1 1.0 ATR from fill. S2 2.0 ATR from fill. |
| Exit X | X1 fixed 2 R. X2 next box edge of T in trade direction. X3 next box edge of the **next timeframe up** (15m→1h, 1h→4h, 2h→4h, 4h→1d, 1d→1w; 1w: X3 infeasible). X4 runner: BE at +1 R, then trail one stop distance behind the best earlier excursion, no target. Every template also has the time exit at hold. |

- **Feasibility (label-free, masked in training, decision and comparison):**
  - A limit must sit on the favourable side of c_t and beyond the stop.
  - X2 and X3 need ≥ 1 R of room.
  - S0 must lie within [0.25, 3] ATR.
  - Any template with decision-time cost > 0.25 R is infeasible. This is a label-free mask, not a hurdle on the value.
  - **Minimum lot (quant finding 2):** a template is infeasible when the minimum lot (0.01 = 1 oz) at its stop
    distance risks more than `MIN_LOT_TOLERANCE` (1.2, `goldbot/risk/sizing.py:30`) × `risk_per_trade` (0.005,
    `config/settings.yaml:70`) × £1,000. The check uses `research/min_lot.py`'s arithmetic, with the stop distance in
    bps × a reference price and GBPUSD frozen at signing. This masks most 4h S2 and nearly every 1d/1w template at
    today's prices. Those labels are reported descriptively. The account, not the cost, binds there.
- **The MFI-conditioned retest** the owner named is not a separate template. MFI is a feature, so the model learns
  when E1 pays given MFI. A conditional entry would make labels depend on a rule the model is meant to learn.
- **Swing stops** are left out to keep K small; S0 is the structural option.
- **Labels, 1m mid bars, every feasible template, no look-ahead:**
  - A limit fills only when the **ask (long) or bid (short)** reaches L on a 1m bar strictly after decision + send
    delay: mid low ≤ L − h (long) or mid high ≥ L + h (short), with h = the frozen half spread. The fill is at L. Net R
    is computed on mid prices, entry mid L − h (long) or L + h (short), with the round trip charged once. Gaps never
    improve the fill.
  - No fill within its life means label 0 R and no cost.
  - Stop levels for bar j use bars before j only. A bar touching both stop and target counts as the stop. A fill bar
    that also touches the stop counts as a stop.
  - The time exit is the close of the last bar.
  - These are the conventions of `rl_exits.fixed_template` and `geo_labels`. **Every label comes from the 1m path
    itself, never from MFE/MAE summaries** (quant finding 8a). MFE/MAE are auxiliary targets only.
  - X2 and X3 target levels come from boxes in force at decision_utc on **closed** bars of T and of the next rung.
  - Labels are clipped at ±10 R before the Huber loss (and in every read, as in geo-v1's e-process).
- **Costs (realised or higher, never the under-charge):**
  - Round trip: W2 bps × the session factor. Each factor is the **maximum** of max(1, realised/charged) on the
    scorecard (New York 2.5, London 1.65 (all-session), Asia 1.25; scorecard 2026-12-15:75) **and** the
    COST-DEFAULT-REPIN factor, if that repin is published before the first label.
  - The factors are **frozen into the label hash** and never revised after the first label.
  - Swap is charged per actual rollover crossed, with Wednesday's charged ×3. It matters at 1d/1w: 10 nights ×
    $0.60/oz against an $88 ATR is about 0.07 R.
  - Spread, slippage and commission sit in the label only. There is no second cost hurdle in the decision rule
    (take iff predicted net > 0).
  - Stress: 1.5× cost.

## 3. Feature pool, point in time, selection to ≤ 40

Each candidate on T gets features from its **own rung and the next three rungs up** the ladder {15m, 1h, 4h, 1d, 1w}.
2h maps to rungs {2h, 4h, 1d, 1w}, and 5m to {5m, 15m, 1h, 4h}. Columns are named by rung offset k0..k3, so a column
means the same thing at every T. Missing rungs above 1w are imputed with a constant; the tf input tells the model they
are absent. Every higher-timeframe value comes from that timeframe's last **closed** bar, joined with `asof_join` on
`available_utc`.

| Group | Columns (count) | Source |
|---|---|---|
| A. Break geometry (own T) | box_height_atr, break_depth_h, body_frac, box_age_bars, box_touches, n_boxes_crossed, struct_stop_atr, room_next_box_atr, room_opp_box_atr, room_htf_box_atr (10) | `smc_replica` boxes; `box_course` |
| B. Money flow, rungs k0-k3 | mfi, mfi turning (sign of Δ), min/max mfi t-4..t, roster mfi_ok flag (k0) (13) | `smc_replica` `mfi`; roster `box_break_close.py:69-82` |
| B'. MFI signals (k0, k1) | the six `mfi_signals.COLUMNS` (12) | `goldbot/features/mfi_signals.py:29` |
| C. Structure, rungs k0-k3 | trend_swing (signed with side), position vs that rung's box (in / above / below, distance in that rung's ATR), atr ratio (12) | `smc_replica.COLUMNS` (`:586`) |
| C'. Roster gates as flags (k0) | golden-zone flag, trend-not-against flag, roster full-rule flag (3) | `box_break_close.py:63-85` |
| D. Market base | the 37 frozen `self_retrain.FEATURES` (cost, volatility, clock, trend, location, daily) | `goldbot/research/self_retrain.py:80-96` |
| E. Event | tier-1 calendar within ±2 h (1) | `calendar-v1`, `available_utc` |

- **The pool has 88 columns.** COT and GLD columns are **excluded**: in ML-M1 they acted as weekly regime labels
  (`meta-label-screen-2026-11.md:44-47`).
- **Parity:** history columns must pass the Dukascopy-vs-broker parity check (`history_rows` C5); a column that fails
  at any T is NaN everywhere (the geo-v1 rule, card :67).
- **Selection, inside each training fold only.** Stability selection draws 50 day-blocked half-subsamples. On each,
  it fits the LightGBM control (§4) and ranks columns by gain. It keeps columns that reach the top 37 in ≥ 60 % of
  subsamples and fills up to 37 by frequency. Of any pair with |Spearman| > 0.9, only the more frequent column
  stays. Permutation importance is reported only.
- **Inputs:** the 37 selected columns + side + tf ordinal = 39 for the NN, and + template id = 40 for LightGBM.
  `model.check_feature_cap` raises above 40. The live model reselects on the full learn window. The weekly refit keeps
  the frozen set; a reselection is a new spec (K +1).

## 4. Models

- **NN (primary, the owner's deep-learning ask), Mac CPU, torch (`uv.lock:1589`):**
  - Body and heads: robust z-scoring per fold, clipped at ±5. MLP 39→64→64 (GELU, dropout 0.2, weight decay 1e-3),
    about 10k parameters. Heads:
    - (h1) **level-value head**: predicted net R for each of the 48 templates, factorised as v(e, s, x) = a_e + b_s +
      c_x + d_esx with L2 on d. This gives readable **entry, stop and target heads**. Masked Huber loss (δ 2 R) on
      the feasible templates.
    - (h2) **fill head**: P(fill) for E1-E3 (BCE).
    - (h3) auxiliary MFE/MAE in ATR.
  - Training: Adam at lr 1e-3, batch 256, at most 200 epochs, early stop (patience 20) on a purged inner block, the
    last training year.
  - Decision: argmax of h1 over feasible templates; **take iff that value is > 0** (cost is inside the label).
  - Size f = 1 in every read. The served model is the **mean of 5 seeds**. Weights are exported as `.npz` (no pickle)
    and inference is numpy on the brain.
- **LightGBM control:** geo-v1's form, one booster over candidate × template rows (300 trees, lr 0.03, 15 leaves,
  min_data_in_leaf 50, deterministic), with the same decision rule. **The NN must beat it** (§6 P5).
- **Seed-stability gate (label-free, before any OOF outcome; seq1-emb failed stability, H-109).** Per fold, 5 seeds.
  The gate needs all three of:
  - mean pairwise Spearman of the best-template value ≥ 0.80;
  - chosen-template agreement ≥ 0.60;
  - kept-set Jaccard ≥ 0.50.

  On a failure the NN is **UNSTABLE**: it is not read, its K stays booked, and the LightGBM control is read alone.

## 5. Folds and leak suite

- **Folds:** learn 2010-01..2017-12 (+2003-05 learn_old rows as training only), with the label horizon before 2018
  (`history_rows.assert_sealed`). Expanding yearly OOF folds 2014, 2015, 2016, 2017, read once. Purge any training
  row whose fill window + hold crosses the fold start. Embargo = the longest hold present (1w: 6 weeks).
- **Leak suite (binding before any OOF statistic):**
  - **Shuffle leg:** all template labels permuted within T × feasibility class. Δ vs C_perm and the template-choice
    information must lie within ±4 SE.
  - **Planted leg:** a column carrying (net_E1S1X1 − net_E0S0X1) plus noise must be caught.
  - **Truncation leg:** a fold's decisions are bit-identical when every row after its year is cut.
  - **Higher-timeframe leg:** shifting every higher-rung `available_utc` one bar later changes no decision made
    before that time.
  - **Fill leg:** a 1m bar at or before decision + delay never fills a limit. A bar whose ask (bid) does not reach L
    never fills, even when its mid does.
  - **Per-event prefix-truncation leg (quant finding 8b):** for a seeded sample of 500 events per T, cut every 1m bar
    after decision_utc and rebuild. Features, the higher-rung boxes and the X2/X3 target levels must be
    bit-identical to the full-history build.
  - Upstream PIT tests cited as in geo-v1 (card :177-184).

## 6. Reading rule (fixed before any data)

Per candidate, at f = 1. V_model = the net R of the chosen template, or 0 if skipped. Events are averaged per key.
**SEs are clustered on ISO week** (both sides together), and bounds are one-sided stationary bootstrap over ISO weeks
(2,000 draws, **mean block 20 sessions**, seed 20261215) at **97.5 %** (Bonferroni over the two models). The
day-cluster bound is also computed, and **the wider of the two is the one used** (quant finding 6).

**Controls:**
- **C_best:** take every candidate at the single best fixed template, chosen on the fold's own training rows.
- **C_all:** take every candidate at the roster geometry (E0, S0, X1); reported only.
- **C_rand:** random take at the model's keep share per T × year, with a uniform feasible template.
- **C_perm:** the exact expectation of the model's decisions permuted within T × side × feasibility class.
- **C_gbm:** the LightGBM control.

**Verdict, in this order:**
1. **NOT_READY**, unless every one holds:
   - ≥ 2,000 OOF candidates;
   - each OOF year ≥ 200;
   - coverage ≥ 0.80;
   - seed gate passed (NN).
2. **HARMFUL**: keep share ≥ 0.05 and ub(kept net mean) < 0. The model's own trades lose, so it is never served.
3. **ABSTAIN**: keep share < 0.05. The finding is "skip box breaks at these costs". It is **not an edge**.
4. **PASS**: every condition holds.
   - P1: lo(kept net mean per kept trade) > 0, in own-stop R. Absolute money, the geo-v1 lesson.
   - P1b: kept net mean in ATR_T units > 0 (point estimate). This guards against own-R favouring wide stops.
   - P2: lo(Δ vs C_best) > 0, lo(Δ vs C_rand) > 0 and lo(Δ vs C_perm) > 0.
   - P3: kept n ≥ 300, and kept net > 0 in ≥ 3 of the 4 OOF years.
   - P4: kept net mean at 1.5× cost > 0 (point estimate).
   - P5: NN − C_gbm ≥ −0.02 R per candidate (point estimate).

   If the NN fails only P5 and C_gbm passes P1-P4, C_gbm is the winner.
5. **NULL** otherwise.

**Read per timeframe** (descriptive, never a verdict): n, keep share, kept net, cost in R, and the templates chosen.

**DSR (reported, quant finding 8e):** the deflated Sharpe of the kept book, computed at the registry's K_eff at read
time. **No 1,500-event, 60-event or DSR gate is claimed by this card.** Those promotion gates stay unmet until a
separate promotion card.

**After a learn PASS, the winner only:**
- **test_old** 2006-02..2009-12, read once, binding. It needs one-sided p ≤ 0.05 on kept net > 0 **and** on Δ vs
  C_rand > 0, with ISO-week clustering. **Kept n ≥ 150 is required; below it the verdict is NOT_READY**, nothing is
  served, and no second look is allowed.
- **confirm** 2018-01..2025-09, read once, as a veto. It needs kept net > 0, Δ vs C_rand > 0 (point estimates), and
  kept net > 0 over 2021-22. This window is CONFIRM-SEEN (H-80 R2), so it can veto but not prove.

**Read-once ledger keys** (`windows.READ_ONCE_FAMILIES`): `box_learn_v1/model` and `box_learn_v1/rules` are separate.
The model's test_old read comes first; the rules' test_old read follows it.

**Power, stated now.** With a per-trade SD of about 1.2 R, lo > 0 for a kept edge of +0.10 R needs about 800 kept
trades at 97.5 %. At +0.05 R it needs about 3,200. Below that, a NULL is reported as "NULL (underpowered)". 1d/1w
add few events. Stage 0 states whether the pool can reach 800 kept.

## 7. Verdict consequences

| Verdict | Then |
|---|---|
| PASS (learn + test_old + confirm) | demo serving per §10; real money never under this card |
| PASS learn, fails test_old or confirm | NULL; nothing served; recorded as overfit to 2010-17 |
| ABSTAIN | owner-facing finding "box breaks do not pay at realised costs on any learned level set"; R-15 extends to 5m-1w; no box model card without a non-bar information source |
| NULL / HARMFUL | the same retirement; HARMFUL names the timeframes that lost |
| NOT_READY | a data-engineer problem (rows or coverage), not a model verdict; no refit under this K |
| NN UNSTABLE | the LightGBM verdict stands alone; the combination rules (§8) are derived from LightGBM only; any NN retry is a new spec (K +1) |
| NULL, ABSTAIN or HARMFUL (any) | the R-20 exception closes: every bar-derived box model on 5m-1w is closed with no further directive exception (§0) |

## 8. Indicator-combination read (owner: "which combination of indicators are profitable")

- **Discovery, learn only, inside each training fold:**
  - SHAP interaction values for LightGBM (`shap` TreeExplainer; a free dependency).
  - Pairwise Friedman H-statistics for the NN, on 2,000 sampled training rows.
  - A depth-≤ 3 surrogate tree fitted to the NN's chosen (template or skip) on the training rows (LightGBM's if the NN
    is UNSTABLE). Its thresholds are snapped to the fold's training deciles.
  - A rule is (≤ 3 conditions, T, template). Example: "k1 MFI turned up from ≤ 20 AND k2 trend with side AND box
    height 1-2 ATR → E1, S0, X3".
- **Cap, declared now: at most 40 rules.** Only rules that appear in ≥ 2 of the 4 folds and in ≥ 3 of the 5 seeds
  survive. They are ranked by training-row net R, and the cap applies to that ranking.
- **Confirmation:** each rule is scored once on test_old 2006-02..2009-12, net of §2 costs, per T, against a
  **random take at the rule's matched rate** (same T, same template, seeded). BH-FDR is applied at q 0.10 across the
  ≤ 40 rules. Survivors are scored once on confirm 2018-01..2025-09, again with BH-FDR q 0.10, and need ISO-week lo95
  of net > 0 and of Δ vs random > 0 (the wider bound, §6).
- **Labels:** a rule that passes both windows is labelled **"confirmed (confirm-seen)"**, never just "profitable",
  because the confirm window is seen for this family. Everything else is labelled **descriptive, not an edge**.
- **This read runs whatever the model verdict is.** A rule is a learned filter plus geometry, so a confirmed rule
  becomes a candidate arm with its own card. It is never served from this card.
- **Owner table:** rule, T, template, n, net R, day-block lo95, Δ vs random, stability (folds, seeds), and status
  (confirmed / descriptive).

## 9. K, budget and spend

| Item | Registry trials | Program K_eff |
|---|---|---|
| NN model (pooled multi-T, one spec; T is an input, not a cell) | 1 | +1 |
| LightGBM control (it can win under P5, so it is judged) | 1 | +1 |
| Combination read | 1 | **+40 declared** (rules, BH-FDR) |
| Stage 0, seed gate, leak suite, per-T descriptive reads | 0 | 0 |
| Loop (fine-tunes, refits, reverts) as a fixed procedure (geo-v1 ruling 3) | 0 | 0; any manual intervention or constant change +1 |
| **Total** | **3** | **+42** |

- **Pooling choice:** one pooled model per learner, no per-T verdict, so the six timeframes are not six trials. A
  per-T PASS claim would have been K 12 for the two learners; it is not made.
- **Budget:** 3 trials booked by the evaluator after `check_budget` in the quarter of execution (2026Q4 under ADR 0073
  if the canonical count allows, else 2027Q1 under ADR 0099). 2026Q4 runs under the owner override of 3,500
  (`config/settings.yaml:279`, `docs/decisions/0073-owner-trial-budget-2026q4.md`), with about 3,437 used as of the
  mirror to 11-30 (`prereg-amendment-2026-12-02-dp-v1-encoder-v3.md:280`). Raising a quarter's budget is an owner
  decision; it is not assumed.
- **retired_id R-15/R-20.** Every registry row of this card carries it.
- **Retired-family exploration cap: note for RD and quant (2026-12-15).** This card exceeds RETIRED_EXPLORATION = 1
  (`goldbot/research/director.py:143`). 2026Q4's shared slot is used, and 2027Q1's belongs to H-53. It runs only as
  the owner-directive exception in §0. **Running it under the new family name `box_learn_v1` must not bypass that
  cap.** The registry rows carry retired_id R-15/R-20, so `registry.py`'s retired-exploration check (`:969-973`)
  counts them, and the evaluator records the over-cap booking against this note.
  - RD: pending
  - quant: pending
- **Compute (Mac CPU, 0 spend):**

  | Step | Estimate |
  |---|---|
  | Replica and features, 7 T, 2003-05 and 2006-2025 (holdout refused) | 1-2 h |
  | Labels: about 40k candidates × 48 templates on 1m bars | 0.5-1 h |
  | Stability selection: 4 folds × 50 LightGBM fits on 8 workers | 20-40 min |
  | NN: 25 fits (4 folds × 5 seeds + 5 final), seconds to minutes each | about 15 min |
  | SHAP and H-statistics | about 20 min |

  Total **about 3-5 h wall**. Nightly head fine-tunes run on the brain (Always Free) in seconds.

## 10. Continuous loop after PASS (geo-v1 §10/§10a machinery, demo only)

- **Shadow bootstrap first:** `<T>BXL` rows log decisions and send nothing until the one prequential look passes. That
  look needs ≥ 20 session days and ≥ 200 rows, the model strictly above C_best and C_rand on replay labels, coverage
  ≥ 0.80 and no kill. At most 2 shadow attempts.
- **Champion serving:**
  - Split: 0.72 model, 0.20 C_best, 0.08 random template, with propensities logged.
  - Fail closed. RiskGate is the only path to an order. Stops only ratchet, and exits are never gated.
  - A limit entry is served as a market order at the 1m touch, the same rule as the label.
- **Nightly fine-tune:** heads only, with the trunk frozen. It runs on ≥ 30 new closed rows, for ≤ 20 epochs at lr
  1e-4, on demo:history 1:1 with a 30-day half-life. The L2 move on the probe set is capped at 20 %. PSI > 0.25 skips
  the night.
- **Weekly refit (Sunday):** the full 5-seed refit on learn + demo rows with the frozen column set. It is promoted on
  the forward prequential read only, never on a learn OOF re-read.
- **Kill and revert:** the harm e-process and clause 2 against C_best. Thresholds come from the pre-declared ladder,
  settled by label-blind false-alarm sims before the first send (geo-v1 §8).
- **Fill-vs-label gap:** stated with every read.
- **Weekly combination table:** recomputed from demo outcomes. It flags any confirmed rule whose live net R falls
  below its confirm lo95.
- **G3-style futility:** no CHAMPION by 2027-03-31 closes the card.

## 11. Known failed (not re-tested here)

Never re-run as a filter on fixed geometry:
- the frozen 15m rule (R-15) and box exits 15m-4h (H-80 R2);
- red-box own-timeframe breaks (H-99);
- ML-M2 (R-20);
- geo-v1 (ABSTAIN);
- zoo-v1, sr-v4 entry filters;
- dp-v1 encoders (stability FAIL).

COT and GLD as features are excluded (R-19, R-20).

## 12. Owner-only decisions (flagged, none assumed)

- Real-money use needs a new card, BH at real K on live fills and the owner's unlock.
- A budget raise for the quarter of execution, if the evaluator's `check_budget` refuses. Raising RETIRED_EXPLORATION
  itself, if RD and quant do not sign the §9 note.
- **Engine pending-order support:** limit entries are emulated as market-at-touch. Native limits are an architect
  decision, not the owner's.

## 13. Reuse set (CTO removal plan)

| Piece | Reuse or new |
|---|---|
| Spec id, family | **new**: `box-learn-v1`, family `box_learn_v1` (ledger keys `/model`, `/rules`); its own spec_sha over a `BoxLearnSpec` dump + module bytes, as geo-v1 |
| Candidates | reuse `goldbot/specialists/box_break_close.py` `decide_with_stop(force_mfi=True)`, `goldbot/features/smc_replica.py` boxes; new thin `research/box_learn_candidates.py` for the gate-free event and 2h/1d/1w holds |
| Features | reuse `self_retrain.FEATURES` (37), `features/mfi_signals.py` (6), `smc_replica` columns; new `research/box_learn_features.py` for groups A, B, C, C' and the rung ladder. The full 88-pool names are frozen in the spec; the 37 selected names are written to every artifact |
| Rows builder | reuse `goldbot/research/history_rows.py` (`assert_sealed`, parity C5, `engine_rows`) and `scripts/research/geo_history_rows.py` as the template; new `scripts/research/box_learn_rows.py` |
| Labeller | reuse `rl_exits.fixed_template` replay conventions and `geo_labels` cost plumbing; **new** `research/box_learn_labels.py` (limit fills on ask/bid, X2/X3 levels, rollover swap) |
| Models | new `research/box_learn_nn.py` (torch fit, `.npz` export, numpy forward) and `research/box_learn_v1.py` (gate, controls, bounds, leak suite; reuses `rl_exits._day_block_lo` generalised to ISO-week blocks) |
| Loop | reuse `geo_loop` / `geo_store` / `geo_constants` **patterns** (shadow, champion, revert, kill sims); new `research/box_learn_loop.py` and its store tables. `goldbot/ops/geo_jobs.py` is hard-wired to closed geo-v1 and is **not** reused |
| Jobs | **new** `goldbot/ops/box_learn_jobs.py`: `box_learn_label` (daily, after the nightly labeller), `box_learn_finetune` (daily), `box_learn_refit` (Sunday), `box_learn_rules` (Sunday combination table) |
| Serve path | new `engine/box_learn_serve.py` on the geo_serve pattern (fail closed, RiskGate only, tighten-only mover, market at touch for E1-E3) |
| Refit bar source | **broker bars** (`engine/broker_bars.py`) for demo rows; Dukascopy history is pinned in the booked rows file. The Dukascopy pull is failing on 503s, so no refit depends on a fresh pull |

## 14. Quant findings applied (rev 2)

| # | Finding | Applied |
|---|---|---|
| 1 HIGH | R-20 exception verbatim; note on the R-20 row | §0, §1 Stage 0, §7; `hypotheses.md` R-20 row |
| 2 MED | minimum-lot mask; P1 in own R + P1b in ATR; clip ±10 R | §2, §6 |
| 3 LOW | 1 trial with K_eff +40; separate ledger keys, model test_old first; rules from LightGBM if the NN is UNSTABLE | §6, §7, §8 |
| 4 MED | test_old p ≤ 0.05 on both, kept n ≥ 150; confirm veto incl. 2021-22; "confirmed (confirm-seen)" | §6, §8 |
| 5 MED | cost factors max(current, repin), frozen in the label hash; swap per rollover, Wednesday ×3; no second hurdle | §2 |
| 6 MED | ISO-week clustering, mean block 20 sessions, the wider bound used | §1, §6, §8 |
| 7 HIGH | budget text; retired_id; over-cap note with RD and quant lines pending | §9, §12 |
| 8 HIGH | labels from the 1m path only; per-event prefix truncation; ask/bid limit fills; DSR reported, no gate claimed | §2, §5, §6 |

## 15. Questions answered by the quant review (rev 1 §13, kept for the record)

1. **R-20 exception:** is the owner directive enough to reopen box meta-labelling without a non-bar source, given
   ML-M2's stated cause (cost) is what the level menu attacks?
2. **R unit:** template-own-stop R (money under fixed-risk sizing) vs a common ATR unit (geo-v1 used the arm's d0). Own
   R favours wide stops at the same price edge. Is P1 in own R acceptable?
3. **K for the combination read:** +40 K_eff and 1 registry trial, or 40 registry trials?
4. **Confirm:** CONFIRM-SEEN for this family. Is a point-estimate veto plus binding test_old (2006-09, about 4 years,
   few 1d/1w events) adequate?
5. **Cost factors:** session factors frozen from a 14-day icm window (2.5 / 1.65 / 1.25) and applied to 2006-17 bps
   history. Alternative: the COST-DEFAULT-REPIN cost of record when it is published (scorecard 2026-12-15:75).
6. **Overlap across T:** day clustering across the pooled timeframes. Is it enough, or should SEs cluster on
   week × side?
