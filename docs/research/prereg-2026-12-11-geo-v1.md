# Pre-registration: `geo-v1`, one action-conditioned LightGBM model of exit geometry, with skip and scale-down size, trained on history replay and fine-tuned from its own demo outcomes (H-113)

Principal quantitative strategist, 2026-12-11. Written **before any geo-v1 label, fit, score, OOF statistic or
forward outcome exists**. No geo-v1 label has been computed. K is **not** booked by this card; the evaluator books it
on the brain after the quant signature (section 9). Inputs: the learning-stage plan of 2026-12-11 (PD + PO decision,
including the quant pre-registration amendment and the final quant GO on S1 at e751ef0f), the ML researcher's
proposal §2-§6, the research director's read, and the architect's plan §0-§9. Every number below is the code's, from
`goldbot/research/geo_v1.py` and `goldbot/research/geo_labels.py` at **b9d8be95** (branch
`feat/geo-v1-s1-research-1211`).

**Status: pre-registered, rev 2 (quant card rulings 1-6 of 2026-12-11 folded in, section 13), awaiting the
quant-reviewer signature.** Demo only. Real money is untouched (section 12).
The holdout 2025-10-01..2026-09-30 is sealed; the confirm window 2018-01..2025-09 and test_old 2006-02..2009 are not
read or fitted (section 3).

**spec_sha** (the K row carries it; `geo_v1.spec_sha(geo_v1.SPEC)` = sha256 of `GeoSpec.model_dump_json()` followed
by the bytes of `goldbot/research/geo_v1.py` and `goldbot/research/geo_labels.py` (`CODE_FILES`), at code commit
**b9d8be95**; recomputed for this card on that commit):

```text
9d1d1637e5b816f7eaa4d3be24b76fba95f3f44ae7725167c4f92e00763e30e2
```

The GeoSpec part of the hash is the dump

```json
{"spec_id":"geo-v1","n_market":36,"oof_years":[2014,2015,2016,2017],"n_trees":300,"learning_rate":0.03,"num_leaves":15,"min_data_in_leaf":50,"ft_trees":50,"ft_learning_rate":0.02,"ft_num_leaves":15,"ft_min_data_in_leaf":50,"q_lo":0.2,"q_hi":0.8,"f_min":0.25,"f_max":1.0,"n_min":200,"days_min":20,"coverage_min":0.8,"keep_min":0.1,"n_year_min":60,"seed":20261211,"boot":2000,"mean_block_days":5}
```

Any change to a GeoSpec field **or to either module** changes the sha, so `require_k_booked` refuses every fit until a
new K row for the new sha is booked (a new spec, K +1). The sha is also inside `read_key`, so the booked history read
binds the same code.

## 0. Frame: what is already known, and what is new

| Fact | Value | Source |
|---|---|---|
| Gold arm candidates, labelled | gross +0.038 R, cost 0.074 R, net −0.036 R a candidate | sr-v4 card §0 |
| Entry filters on the same arms | H-101 `zoo-v1` NULL (shuffled AUC 0.497-0.502, K 8); sr-v4 8 arms ABSTAIN/NULL (K 8); self_retrain 0 of 20 models gate_pass | hypotheses.md H-101, H-108; RD read 2026-12-11 (brain `self_retrain_models`) |
| Deep representation route | dp-v1 / seq1-emb-v2 and v3 Stage-0 FAIL (CKA 0.690, 0.648), K 0, closed; rl-v1 closed by dependency, K 0 | `prereg-amendment-2026-12-02-dp-v1-encoder-v3.md`; H-109, H-112 |
| Demo week to 2026-12-11 | −£283.63 broker-matched; commission 3.3 % of the loss: **the loss is direction (full stops), not cost** | scorecard 2026-12-11 (RD read §1) |
| Fill vs label on Z9D | fills −0.28 R a trade against sim labels −0.06 R | plan 2026-12-11, lane 4 |
| Feature-snapshot coverage today | icm 29 %, vantage 16 % of labels | RD read §4 |

What is new: the action is no longer "take or skip" on the arm's own bracket alone. One pooled model chooses, per
candidate, among 8 fixed exit templates (including the arm's own) or skip, and may scale size down. History replay
labels every candidate under every template, so the comparison is paired per candidate and needs no propensity model.
A standalone entry filter (the RD's first preference) is not re-tested: it is the repeat of zoo-v1 and sr-v4. geo-v1's
skip action is the take/skip decision, learned jointly with exit geometry.

## 1. Card

| Item | Value |
|---|---|
| Hypothesis | One pooled action-conditioned GBM raises per-candidate net R over the arm's default exit (G0), over a random feasible exit, and over its own decisions permuted within arm × feasibility class, by choosing exit geometry and skip. Size scaling is reported, never judged. |
| Economic reason | The arms lose to cost by 0.07-0.24 R. Template choice and skip act on the cost and dispersion side: volatility and range are forecastable (a replicated finding: realised-volatility persistence, Andersen, Bollerslev, Diebold & Labys 2003, *Econometrica*, FX and equity, gross; Corsi 2009, *J. Financial Econometrics*, HAR-RV, gross), while direction on these arms is not (zoo-v1, sr-v4). A stop or target matched to the expected range changes how often a trade pays the full stop and the round trip. No claim on direction is made. |
| Family, spec | `geo-v1`, `SPEC_VERSION = "geo-v1"`, `FAMILY = "geo-v1"` (registered in `windows.READ_ONCE_FAMILIES` for the learn window) |
| Instrument, arms | XAUUSD, the 8 sr-v4 arms: Z2P, Z9D, Z10D, Z5P, Z3D, S1B, S1A, RBR15 (holds: Z2P 900 s; Z9D, S1A, S1B 3,600 s; Z3D, Z5P, Z10D 1,800 s; RBR15 86,400 s) |
| Timeframes | each arm's own, as in the pinned sr-v4 history rows (timeframe enters as the `tf` code) |
| Inputs | 40 columns: 36 market columns (the frozen `self_retrain.FEATURES` with the highest non-null share on the training rows, ties by FEATURES order, label-blind) + side, arm, tf, tpl. `model.check_feature_cap` raises above 40 |
| Labels | `geo_labels.template_labels`: net R of G0..G7 in R of the arm's own stop d0, mfe_r, mae_r, W2 bps costs of the pinned history rows (vol-matched, ADR 0114) |
| Learn window | 2010-01..2017-12, horizon and label exit before 2018 (`history_rows.assert_sealed`, `sr_v4.assert_learn`) |
| OOF read | 2014, 2015, 2016, 2017, expanding yearly folds, read once |
| Demo | icm only (icm-probe / icm-demo GEO rows); vantage rows pooled for training only, no GEO rows until its controls are recorded |
| Owners | strategy-researcher (card); ML researcher (fit, report); implementer (S1-S4); data-engineer (lane 1 coverage, MFE/MAE); evaluator (K, read); quant-reviewer (sign); trading-safety (S3/S4) |

- **Inputs, history columns.** History columns (clarification, quant 2026-12-11, before any label read): the frozen FEATURES that pass Dukascopy-vs-broker parity at both brokers at **every** card timeframe (`history_rows` C5, masks unioned across tf; 27 at rows sha f025cff1…); a column failing at any tf is NaN on every history row and so is never chosen. n_market = 36 is a cap. The chosen tuple is stored in every artifact and is the only market input of every fit, fine-tune, refit and served decision; serving's other broker columns are not read.
- **Labels, entry.** Entry (clarification, quant 2026-12-11, before any label read; history and demo alike): the mid open of the 1m bar holding decision_utc + `arms.send_delay_s` (always the decision minute: delays are 0 or 3-7 s); barriers on mid 1m bars; `SimCosts.w2()` charged once. The r2 `entry_price` (ask/bid) is not used: replayed on mid with RT_BP it charges the half spread twice (0.14-0.24 R a candidate); per-arm `r2_entry_offset_r` is reported. Demo labels are `geo-demo-w2-2`; earlier label versions are never read. Prequential, kill and revert reads use these labels; fills are reported apart. Rows file sha256 and ENTRY_RULE are carried in the K row config.

## 2. Templates G0-G7 (frozen; `geo_labels.TEMPLATES`)

All quantities are in R of the arm's own stop distance d0. ATR is the decision vector's ATR14 in price
(`atr14_pct` × entry price). The hold is the arm's own, never longer.

| Template | Stop | Target | Mover |
|---|---|---|---|
| G0 | the arm's own stop d0 | the arm's own target | the arm's own (none) |
| G1 | 1.0 × ATR | 1.5 R of the template's stop | break-even once an earlier high reached +1 R of the template's stop |
| G2 | 1.0 × ATR | 1.5 R | trail at 1.0 × ATR under the best earlier high |
| G3 | 1.0 × ATR | 2.5 R | break-even at +1 R |
| G4 | 1.0 × ATR | 2.5 R | trail at 1.0 × ATR |
| G5 | 1.5 × ATR | 1.5 R | break-even at +1 R |
| G6 | 1.5 × ATR | 1.5 R | trail at 1.5 × ATR |
| G7 | 1.5 × ATR | 2.5 R | break-even at +1 R |

The trail of a template is at **that template's own stop multiple, m·ATR** (G2 and G4 at 1.0 ATR, G6 at 1.5 ATR), so no
two templates coincide. The (1.5 ATR, 2.5 R, trail) cell is not in the grid. Replay conventions are
`rl_exits.fixed_template`'s: the stop level of bar j comes from bars before j only; a gapped stop fills at the open; a
bar touching stop and target is a stop; the time exit is the last bar's close; swap per rollover night. MFE/MAE follow
`labels.excursion` over the G0 trade.

**Feasibility (stop never widened; `geo_v1.feasible`).** A template is feasible when its stop m·ATR ≤ d0 (+1e-9); G0
always is. Infeasible templates are labelled (labels stay facts) but masked at training, decision and comparison. An
arm whose own stop is under 1.0 ATR therefore has G0 only, and the model can only take or skip it there.

## 3. Decision rule and model (frozen)

- **Heads:** one LightGBM booster per head over the candidate × template design: mean (regression), q20 (quantile
  0.2), q80 (quantile 0.8); auxiliary mfe and mae (regression) when the rows carry mfe_r / mae_r. Full fit: 300 trees,
  learning rate 0.03, 15 leaves, min_data_in_leaf 50, seed 20261211, deterministic, one thread. Bodies are LightGBM
  model strings, never pickles (ADR 0010).
- **Template:** argmax of the mean head among feasible templates (a tie goes to the lower index, G0 first).
- **Skip:** when **the chosen template's own** q20 is < 0 (`geo_v1.choose`; never another template's q20).
- **Size:** f = clamp(σ_ref / (q80 − q20) of the chosen template, 0.25, 1); σ_ref = median in-sample q80 − q20 over the
  training rows' feasible actions, frozen at the first fit and inherited by every fine-tune. f only scales down and is a
  no-op at the minimum lot (`min_lot_noop`), which every exploration row uses. It is reported, never counted as a
  decision change and never decides a verdict.
- **Windows (`refuse_sealed`):** fits read learn 2010-17 (horizon before 2018) or demo rows decided from 2026-10-26.
  The holdout is refused first; then any row before learn (test_old), any row in [2018-01-01, 2026-10-26), and any
  learn row whose horizon reaches 2018 (`ConfirmSealed`).
- **Order:** `fit` and the walk-forward refuse unless a registry **trial** row has config
  `{"spec": "geo-v1", "spec_sha": "9d1d1637e5b816f7eaa4d3be24b76fba95f3f44ae7725167c4f92e00763e30e2"}`
  (`require_k_booked`), code commit b9d8be95.

## 4. History validation (read once)

- Folds: one per OOF year 2014-2017; training rows from 2010-01 to the end of the year before, purged by
  `sr_v4.train_mask` with an embargo of the longest hold in whole days (at least 1).
- The read is `history_read`: K booked; learn only; the read id must equal `read_key(spec, rows)` (sha256 over the spec
  and the rows' content) and be booked in the read-once ledger under family geo-v1 (`windows.require_booked_read`);
  then the leak suite (binding); then the walk-forward and the gate. A second read raises `AlreadyRead`.

## 5. Reading rule (fixed before any data is seen)

**Values, per candidate, at f = 1:** V_model = net R of the chosen template, or 0 if skipped. V_G0 = net R of G0.
V_random = net R of a uniform feasible template drawn from a sha-seeded u per candidate (seed 20261211; never skips).
E_perm = the exact expectation of V_model over a uniform permutation of the model's own decisions (skip and template)
within the candidate's **arm × feasibility class**; a one-row class contributes exactly 0.

- Δ1 = V_model − V_G0 (against the arm's default exit, always take).
- Δ2 = V_model − V_random (against a random feasible exit).
- Δ3 = V_model − E_perm (against the decisions permuted within arm × feasibility class: skipping a losing book at
  random beats Δ1 and Δ2, never Δ3).

**Events:** the rows of one event key are **averaged** (never the first kept). The key is `event_key` when the rows
carry one, else decision time and side, with the instrument in front when the rows span more than one. **Bounds:**
one-sided 95 % day-block bounds of the mean day sum (`rl_exits._day_block_lo`, stationary bootstrap, 2,000 draws, mean
block 5 days, seed 20261211); **SEs are clustered by day** from the day sums: sqrt(days) × sd(day sums) / events.

**Verdict, in this order** (`geo_v1.gate`):

1. **NOT_READY** unless all hold: n ≥ 200 events; ≥ 20 days; coverage (mean non-null share of the market columns per
   candidate) ≥ 0.80; **every** OOF year 2014, 2015, 2016, 2017 present with ≥ 60 events (a missing year counts 0).
2. **HARMFUL** when ub95 of Δ1 < −BOUND_EPS (= −1e-12, mirroring PASS). Checked before ABSTAIN, so a harmful model is never reported as a skip finding.
3. **ABSTAIN** when keep share < 0.10. This is a finding that **these arms should be skipped**. It is **not an edge**
   and is never reported as one.
4. **PASS** when lo95 > BOUND_EPS = 1e-12 on **all three** of Δ1, Δ2 and Δ3, at f = 1. BOUND_EPS clears float
   round-off (an exact-zero Δ3 sums to about 1e-19), not just 0.
5. **NULL** otherwise.

The f-scaled Δ1 (`delta_vs_g0_sized`) is **descriptive only**. Also reported, descriptive only: `v_model_mean`
(V_model per event at f = 1) with `lo95_model` / `ub95_model`, its day-block bounds against the skip-all baseline
(0 R); keep share; per-year event counts; and the leak-suite numbers. None of these decides the verdict.

**P4 expectation (honest prior).** PASS on history about 20 %, mostly through skip (cost avoidance). A demo forward
gain above +0.05 R is unlikely. The most likely history outcomes are ABSTAIN or NULL. NOT_READY is likely on demo while
icm snapshot coverage is 29 %.

**Continue / stop.** History PASS → GEO rows serve on demo (section 7) and the forward read decides. HARMFUL, NULL or
ABSTAIN → no serving; the spec closes with K booked; ABSTAIN is recorded as "skip these arms" and handed to the arm
lifecycle, not to a model. NOT_READY on history → the rows are the problem (data-engineer), not the model; no refit on
other rows under this K.

## 6. Leak suite (binding before any OOF statistic)

`geo_v1.leak_suite`; any failed leg raises `LeakSuiteFailed` and no OOF statistic is computed.

- **Shuffle leg:** every label column (net_G0..net_G7, mfe_r, mae_r, g0_exit) permuted across candidates of the same
  feasibility class (seed 20261211). Passes when **both** the Δ3 information (decisions against their permutation
  expectation) **and** the template-choice information (the choice alone, f = 1, never skipping) lie within **±4 SE**
  (day-clustered).
- **Planted leg:** a column carrying (net_G1 − net_G0) + Gaussian noise of its own standard deviation replaces the last
  market column. Caught when the **template-choice** information Δ − 1.645 SE > 0. It is judged on the template choice,
  so a model that keeps nothing cannot hide it.
- **Truncation leg:** each fold's decisions (tpl, f, kept, v_model) are bit-identical when every row after the fold's
  year is cut.
- **Upstream point-in-time tests** (the feature rows feeding the model), cited, not re-run here:
  `tests/research/test_history_rows.py::test_truncation_equals_full_store`,
  `::test_a_minute_available_after_the_decision_is_never_read`,
  `::test_engine_rows_raise_on_a_bar_claiming_availability_after_the_decision`;
  `tests/research/test_history_replay.py::test_a_minute_after_the_decision_never_changes_its_features`,
  `::test_every_feature_input_was_available_at_its_decision`;
  `tests/test_data_layer.py::test_asof_join_never_leaks_future_release`;
  `tests/test_daily.py::test_asof_join_on_visible_at_never_sees_a_bar_before_its_close`.

## 7. Demo serving and the forward read

- **Before the history PASS**, GEO rows shadow-log decisions and send nothing.
- **Topology:** `<ARM>GEO` learning rows on icm (architect §1); RiskGate is the only path to an order; size_scale ≤ 1;
  an open stop only ratchets; every exit is automatic and is never gated by the model (the BE/trail mover needs no
  model, so a suspended model never affects an open trade). Serving fails closed (`geo_off:<why>`).
- **Served split per candidate:** 0.72 model, 0.20 control on G0, 0.08 random feasible template, from a sha-seeded u;
  10 % pass-through of model skips; every propensity logged.
- **Forward read, on fills:** at 1,500 served candidates or 20 session days, **whichever is later**. Δ against the G0
  control and against the random control, per candidate, net R **from the fills** (spread, commission, slippage,
  swap), a skipped candidate valued 0 R, inverse-propensity weighted with the logged propensities, event-averaged,
  day-clustered lower bound > 1e-12 against **both**, keep share ≥ 0.10, coverage ≥ 0.80. The same candidates'
  all-template sim labels (live cost model) are read alongside as the paired secondary.
- **Fill-vs-label gap, stated with every read:** mean (fill net R − sim label net R) on the same candidates, per arm and
  session, next to Z9D's on record (fills −0.28 R vs labels −0.06 R). A forward PASS on sim labels with a failing
  fill read is a **sim-only edge** and is not a PASS.
- **Power, stated before the read:** at 1,500 candidates the arms hold about 1,080 / 300 / 120. At about 1 R sd per
  candidate the lower bound clears 0 only for Δ of roughly +0.11 R against G0 and +0.16 R against random. **Both
  comparators are kept (quant ruling 6)**, although the random arm has only about 120 rows and is the weaker of the two.
  A forward NULL is pre-declared as **"NULL (underpowered)"** and never read as evidence of no effect.

## 8. Kill rule and G3

- **Kill** (computed in `geo_label`, writes `geo_suspended`; GEO rows serve G0 thereafter; K stays booked; the spec
  closes): either the anytime-valid harm e-process against G0 **> KILL_E = 25**, or **kill clause 2** (quant S6
  ruling Q1, S7 day floor), read nightly over the procedure's **capped harm stream** (quant S7 ruling: every
  model-branch row, shadow rows included, at most HARM_CAP = 16 a session day, those with the lowest
  sha256(candidate_id), deterministic and blind to outcomes), in decision order, tripping when all four hold:
  n ≥ KILL_N = 500, at least BOUND_MIN_DAYS = 20 distinct session days, m̄ < KILL_DELTA = −0.05 R, and
  m̄ + KILL_Z·SE_day < 0, where m̄ is the mean Δ against G0, SE_day = sqrt(Σ_d (S_d − n_d·m̄)²) / n (S_d the sum of Δ
  on session day d, n_d its rows) and KILL_Z = 3.5 (section 10a, the S7 fallback pair). The e-process is the sr-v4 rev 9 per-row empirical-Bernstein process (clip ±10 R, λ cap
  1/2). **Threshold ladder fixed now (quant ruling 4):** 20, then 25, 30, 40. Before the first GEO send, S2's code runs
  the sr-v4 rev 9 false-alarm simulations (label-blind; false-alarm Clopper-Pearson upper ≤ 0.055 in every cell) and
  the threshold is the first rung of the ladder that passes, recorded with the sim log hash in a 0-K label-blind
  note before the first send. 20 failed for sr-v4 at ICC 0.03 @ 22/day, so a higher rung is possible. If no rung
  passes, GEO rows do not send.
- **G3, 2027-01-15:** if no geo-v1 model is ACTIVE on demo by then, the learning stage closes under G3 and geo-v1 is not
  re-run, widened or renamed.
- **G3 amendment (quant, 2026-12-11, the promotion deadlock; section 10a):** read "ACTIVE" as a geo-v1 model in
  SHADOW or CHAMPION by 2027-01-15, and CHAMPION by 2027-02-15. Otherwise the learning stage closes under G3 as above.
  The simulation was run (section 10a). On the capped stream (S7 v3 run) the first passing pair of the pre-declared
  fallback is KILL_E = REVERT_E = 25 with KILL_Z = 3.5 (S6 had passed 20 / 3.0 on the uncapped stream at the rev 9
  rates; the 42-a-day measured rate and the 100-a-day cells are new).

## 9. K, budget and dates

- **K = 1** for geo-v1: one spec (spec_sha above), booked by the evaluator on the brain after `check_budget`, before
  any fit (2026Q4 if within `research.trial_budget_quarter` and the quarter's override, else 2027Q1). Not booked by this
  card.
- **xl-v1 (H-110) is withdrawn**: never signed, nothing built or read; its **K 27 is not booked**.
- **K = 1 covers the fixed automatic procedure (quant ruling 3).** The forward read judges the procedure (fit,
  nightly fine-tune, weekly refit, promotion and revert as written in section 10), **not any one model sha**. Those
  automatic steps add no K. **Any manual intervention in the loop** (a hand-triggered fit, promotion, revert, pause
  other than the kill rule, or a changed constant) **costs K +1**. Any change to a GeoSpec field, either module, a
  template, the decision rule, the reading rule or the loop constants is a new spec and K +1.
- Order of operations (quant amendment): test_old refusal, missing-year block and arm-stratified Δ3 in code (done at
  e751ef0f), the card-signing fixes (b9d8be95) → quant signature on this card → K booked → read booked → leak suite → OOF read → verdict on this rule.
- Dates: history read after K is booked; forward read at max(1,500 candidates, 20 session days) after the first send;
  G3 2027-01-15.

## 10. Feedback loop (pre-registered procedure; owner requirement 2026-12-11)

The scheduler runs it; there is no manual step.

| Job | Time (UTC) | What it does |
|---|---|---|
| `geo_label` | 23:35 daily (after the 23:10 feature snapshot and the nightly labeller) | Every demo trade closed by 21:00 gets net R from the fill, exit reason, MFE/MAE in R; every non-taken candidate gets all-template replay labels. Computes the kill rule. |
| `geo_finetune` | 23:50 daily | Appends ≤ 50 trees per head (lr 0.02, ≤ 15 leaves, min_data_in_leaf 50) from the champion through `init_model`, on its columns and vocabularies; parent sha recorded. Runs only when ≥ 30 new closed rows for the family; else WARN "no update". |
| `geo_refit` | Sunday 15:30 | Full refit on history **learn rows** (2010-17) plus all demo rows. It **never computes an OOF statistic on the learn rows** (the history read is read once) and is **promoted on forward results only**, by the champion/challenger rule below (quant ruling 2). |

**Admission (quant ruling, 2026-12-11, after signature; no hash change):** demo rows enter fits and coverage only if
decided on or after 2026-11-15 (NOMINAL_FROM) with a point-in-time snapshot (read_rule engine_read-1/-2); coverage is
the mean non-null share of the 36 market columns over those admissible rows, and the 0.80 floor applies to them. Every
read states both with_features/admissible and admissible/labels. Enforced in S2's loader (test), not geo_v1.py. Job
times moved from 21:05/21:20 to 23:35/23:50 UTC so the fine-tune trains on the same night's snapshots (lane 1).

**Learns from:** realised net R of closed demo fills (primary), all-template replay labels of every candidate taken or
not, MFE/MAE as auxiliary targets, the fill-minus-sim residual as a cost term; exit reason for diagnosis only.

**Anti-noise controls:** demo:history 1:1 mix (stratified history sample); demo rows decay with a 30-day half-life,
history keeps a weight floor; arm weight n/(n+100) (shrink toward the family, k ≈ 100); per-update L2 move on a fixed
probe set ≤ 20 % (above it, new leaves are shrunk); PSI > 0.25 on any model column skips that night's fine-tune (WARN)
and caps f at 0.5; coverage < 0.80 on the fine-tune window blocks the fine-tune and promotion (WARN `geo:coverage`).
A challenger serves only if, on an embargoed last-5-session-day block, it is no worse than its parent by more than
**0.01 R** **and** beats G0 and the random twin on the rolling 20-day prequential score. The 0.01 R tolerance is
deliberate (quant ruling 5): a strict beat-the-parent test on 5 days selects on noise; the guards against a worse
model are the G0 and random-template comparisons on the 20-day score, plus the auto-revert below.

**Rollback:** fine-tune trees are appended, so a revert drops them (re-point to `parent_sha`). Auto-revert when the
forward e-process against the parent crosses REVERT_E = KILL_E = 25 or **revert clause 2** trips (quant S6 ruling Q1;
the rolling window is deleted): the same form as kill clause 2, over the served champion sha's own model-branch rows
since its pointer row, capped as the kill stream is (HARM_CAP = 16 a session day, the lowest sha256(candidate_id);
quant S7 ruling), cumulative, tripping when n ≥ REVERT_MIN_N = 200, at least BOUND_MIN_DAYS = 20 distinct session
days, m̄ < −0.05 R and m̄ + KILL_Z·SE_day < 0. Two reverts within 7 days freeze the model to the weekly refit and
report FAIL.

**Each run reports:** rows used (history, new demo, demo total), trees added, leaf-value L2 change, share of decisions
changed on the probe set, OOS Δ against no-model (G0), the random twin and the parent, champion/challenger and sha.
Zero weights changed, zero rows or not_started is WARN; three WARNs or an empty result is FAIL (lane 2 contract).

**Loop amendment (quant, 2026-12-11; code 044623d2, loop_sha
6240e8564fc91ce85687d52dc4248118964c14b8823ee9c95eb2eb278bd751d2 over geo_loop.py and geo_store.py; the K row carries
loop_sha and every loop job FAILs on a mismatch; any change is K +1; spec_sha unchanged).**
- Promotion: within PARENT_TOL 0.01 R of the parent on the held-back last-5-day block (rows closing after the block start
  are purged from training), and strictly above G0 and the random template on the 20-day prequential score of served
  decisions (S3). Without it, hold (`no_prequential`).
- All comparisons use all-template replay labels; fills are reported apart (fill_n, fill_mean). The frame includes
  untaken and model-skipped candidates; otherwise WARN `geo:taken_only`.
- PSI > 0.25 is computed on the present values of the admissible fit window against reference bins from the refit's
  demo rows (at least 500), else from 2017 history.
- L2 move ≤ 20 % of max(‖parent‖, 0.10 R RMS).
- Fine-tune and refit mix demo:history 1:1 by weight.
- Refit serves only when the read ledger's completion row for the booked read_key and spec_sha has GateRead verdict PASS
  (written once by the history-read runner, `geo_store.record_history_read_done`) and the registry verdict is continue.
  The walk-forward is never re-run.

## 10a. Shadow bootstrap and loop constants (quant ruling 2026-12-11; amends section 10, loop_sha moves)

**The deadlock this fixes.** A refit with no parent had no prequential read, so it held. A fine-tune with no
champion did not start, so nothing was ever served.

**States.** The pointer log has the actions promote, shadow, shadow_failed, revert, freeze and close.
- `geo_shadow` (aux 59) holds shadow and shadow_failed.
- `geo_serving` keeps the rest, because widening its CHECK would rebuild the table and break a rollback.
- `Pointer.state` is shadow or champion. EMPTY means no pointer.

| From | To | When |
|---|---|---|
| EMPTY | SHADOW(sha) | The first refit with no champion that passes: the history read PASS, the registry verdict continue, block coverage ≥ 0.80 and block n ≥ 30. There is no parent comparison and no promote. |
| SHADOW | CHAMPION | At the one look, if every check passes (below). |
| SHADOW | EMPTY (`shadow_failed`) | At the one look, if any check fails. There is no second look at that sha. |
| SHADOW | SHADOW | The fine-tune does not start (`shadow_pointer`). The weekly refit does not replace a shadow before its look. A shadow has no revert. The kill rule counts shadow rows. |
| EMPTY | EMPTY | After MAX_SHADOW_ATTEMPTS = 2 shadows under one K, the procedure reports "bootstrap NULL (underpowered)". |
| CHAMPION | EMPTY (`close`) | A revert of a champion with no parent. |

**What a SHADOW does.**
- It scores every GEO candidate outside the split: branch model, p_action 1, shadow true, with its model_sha logged.
- It never sends, never sizes and never moves a stop, even under PASS.
- The look values a shadow decision at the model's own template on replay labels.

**The one look** (`geo_loop.shadow_check`, nightly in geo_label after the kill rule):
- It reads the shadow sha's own labelled, admissible, model-branch decisions made after its shadow row.
- It waits until there are at least PREQ_MIN_DAYS = 20 distinct session days and at least PREQ_MIN_N = 200 rows.
- On the first night at those floors it promotes only if all of these hold:
  - the model is strictly above no-model (G0);
  - the model is strictly above the random template;
  - coverage is at least 0.80;
  - no kill is latched.

  If any fails, it writes shadow_failed.
- It reports n, days, the three means and coverage, with the fills (fill_n, fill_mean) shown apart.

**Champion challengers.** The section 10 rule still applies, with two changes:
- The prequential read is the lineage read. It covers model-branch decisions, shadow rows included, whose model_sha
  is the champion or one of its ancestors, over the last 20 distinct session days.
- Fewer than 200 rows or fewer than 20 days holds the challenger (`prequential:thin`).

A refit challenger's parent is the served champion.

**Constants.** `goldbot/research/geo_constants.py` holds one frozen record, `LOOP`:

| Constant | Value |
|---|---|
| KILL_E | 25 (S7 fallback pair, v3 sim) |
| KILL_N | 500 |
| KILL_DELTA | −0.05 |
| KILL_Z | 3.5 (S7 fallback pair, v3 sim) |
| REVERT_E | 25 (= KILL_E) |
| REVERT_MIN_N | 200 |
| HARM_CAP | 16 model rows a session day, lowest sha256(candidate_id) (kill and revert only) |
| BOUND_MIN_DAYS | 20 distinct session days (kill and revert clause 2) |
| PREQ_MIN_DAYS | 20 |
| PREQ_MIN_N | 200 |
| MAX_SHADOW_ATTEMPTS | 2 |
| Served split (model / template 0 / random) | 0.72 / 0.20 / 0.08 |
| Kill-sim log sha256 | `kill_sim_sha256` (v3) |

Prequential reads and the shadow look stay uncapped. The rate tripwire's constants (20 days / 22 a day) are removed
(quant S7 ruling); `geo_rate` is reported only.

geo_serve reads the split from this record.

**loop_sha.** It is now computed over geo_loop.py, geo_store.py, geo_demo.py and geo_constants.py, in that order:
a42b0b0f72c9367f5a39a666b7e7dc68878a9e280e046e8e31fb706429353eda (`python -c "from goldbot.research import geo_loop
as L; print(L.loop_sha())"`; S7: the capped harm stream and the clause 2 day floor, KILL_E = REVERT_E = 25 and
KILL_Z = 3.5 from the v3 sim, the rate tripwire retired as a hold, the label attrition WARN, labels keyed on
(candidate, label version), `weekly_only` always dated, `killed` dated by the latch; it replaces 909c17ed…e6ee, which
replaced 606677e8…bdf). The K row must carry this value. spec_sha is unchanged at 9d1d1637…30e2.

**Demo labels geo-demo-w2-2, entry rule unified** (quant S6 ruling). Labelled only once every template's deadline is
past and the bars reach it.

**Kill simulation** (`scripts/research/geo_kill_sim.py`; note `geo-v1-kill-sim-2026-12-11.md`; 0 K, label-blind):
- Grid: rev 9, with shadow rates at 1.0× and champion rates at 0.72×.
- Horizon: 1,500 model rows.
- Seed: 20261129, with 10,000 replications per cell.
- First run (e-process alone): rung 20 passes every cell. The worst CP upper is 0.0308 (shadow, t3, ICC 0.03 at 22
  a day). Log sha256: b03917f643493402068b871771b28ee0d6e388bbac8449750228c9abfa652e4e.
- S6 union run (quant ruling Q1): kill = e-process > 20 OR kill clause 2 at each session-day end, in all 12 cells;
  revert = e against the parent > 20 (an independent null path) OR revert clause 2 from 200, in the 6 champion cells.
  KILL_Z ladder {3.0, 3.25, 3.5}: **3.0 passes every cell.** Worst kill union CP upper 0.0333 (shadow, t3, ICC 0.03
  at 22 a day); worst revert union 0.0487 (champion, t3, ICC 0.03 at 15.84 a day). Log sha256:
  cf0fb2dd657020e498b1d007e8310fc0272f9edd14e36d7ca7d1d2c45182c721 (`LOOP.kill_sim_sha256`).
- **S7 v3 run on the capped harm stream (quant S7 ruling on the 42-a-day candidate rate; replaces the rate tripwire
  bullet).** The rate tripwire is retired as a hold: the measured base-arm rate (about 42 a session day) failed
  every rung of the uncapped sim, and a hold would have stopped GEO for good. Instead kill and revert read at most
  HARM_CAP = 16 model rows a session day (the lowest sha256(candidate_id): deterministic, blind to outcomes) and
  clause 2 needs BOUND_MIN_DAYS = 20 distinct session days. `geo_rate` is reported only; aux 60 `geo_holds` stays
  and nothing writes it. Sim: 10,000 replications a cell, seed 20261129, the cap and the day floor on every path;
  raw rates 5 (none, and ICC 0.075), 22 (ICC 0.03), 42.2 (ICC 0.03), 100 (ICC 0.03, and ICC 0.075); shares 1.0 and
  0.72; sources synthetic and t3; 24 cells, none dropped. Pre-declared fallback: the first passing pair over KILL_E
  {20, 25, 30, 40} (outer) x KILL_Z {3.0, 3.25, 3.5} (inner), REVERT_E = KILL_E. **First passing pair: KILL_E =
  REVERT_E = 25, KILL_Z = 3.5.** At it the worst kill union CP upper is 0.0475 and the worst revert union 0.0524,
  both champion, t3, ICC 0.075 at 100 a day (72 a day after the 0.72 share, capped at 16). Log
  `~/tmp/learn-1211/geo-kill-sim-10k-v3.txt`, sha256
  6a154ecf749739ae56200b8b79270d5c4a5f0a9ff8e9536d0e8831e1adb9e312 (`LOOP.kill_sim_sha256`). Every rung tried
  (worst CP upper over all 24 cells; the worst cell is champion, t3, ICC 0.075 at 100 a day for every rung):

  | KILL_E \ KILL_Z | 3.0 | 3.25 | 3.5 |
  |---|---|---|---|
  | 20 | 0.0766 fail | 0.0697 fail | 0.0646 fail |
  | 25 | 0.0644 fail | 0.0575 fail | **0.0524 PASS** |
  | 30 | 0.0558 fail | 0.0488 PASS | 0.0437 PASS |
  | 40 | 0.0472 PASS | 0.0401 PASS | 0.0349 PASS |

Quant signature (Principal Quantitative Researcher, methodology review), 2026-12-11: SIGNED §10a at code 499118a8, loop_sha a42b0b0f72c9367f5a39a666b7e7dc68878a9e280e046e8e31fb706429353eda, spec_sha 9d1d1637e5b816f7eaa4d3be24b76fba95f3f44ae7725167c4f92e00763e30e2 (both recomputed independently); KILL_E = REVERT_E = 25, KILL_Z = 3.5 (first pass of the pre-declared ladder, E outer {20,25,30,40} x Z inner {3.0,3.25,3.5}), HARM_CAP 16 per session day (lowest sha256(candidate_id)), clause-2 floor 20 session days; kill and revert unions CP upper <= 0.055 in every cell of the capped grid (raw 5-100/day, ICC 0-0.075; worst 0.0524 champion/t3/ICC 0.075 at 100/day; log sha256 6a154ecf749739ae56200b8b79270d5c4a5f0a9ff8e9536d0e8831e1adb9e312, 10k reps, seed 20261129, label-blind, 0 K); rate tripwire retired as a hold; demo labels geo-demo-w2-2 keyed (candidate_id, label_version), entry rule unified with history (mid open at decision + send delay, W2 once); history columns parity-unioned (27); reading rule fixed before any label read; K not yet booked; holdout and confirm sealed.

## 11. Known failed in this area (do not re-test)

H-101 zoo-v1 (NULL, K 8); sr-v4 entry filters (ABSTAIN/NULL, K 8); a standalone GBM entry meta-label on the 40
features (ML proposal option C, the same information as H-101/sr-v4); dp-v1 / dp-v1.1 encoders (Stage-0 FAIL, K 0,
terminal); rl-v1 (closed by dependency, K 0); xl-v1 (withdrawn, K 0); H-104 (UNTESTABLE). Not built: encoders, RL or
deep multi-task heads, learned up-sizing, more arms.

## 12. Owner-only decisions

None is needed for this card: demo only, no spend, K from the research budget. Real money is excluded in code
(`is_demo` and `not real_money()` at check time); any real-money use needs BH at real K on live fills, the confirm
window once, the sealed holdout untouched and the owner's unlock. Raising the trial budget is the owner's.

## 13. Inconsistencies found while writing this card, and the rulings (closed 2026-12-11)

| # | Inconsistency | Ruling (quant, 2026-12-11) | Where |
|---|---|---|---|
| 1 | HARMFUL read at ub95(Δ1) < 0, not mirroring PASS | Code changed (b9d8be95): HARMFUL at ub95(Δ1) < −BOUND_EPS | §5 |
| 2 | ML proposal gated the weekly refit with the history walk-forward, which is read-once | Ruling 2: weekly refits are promoted on forward results only; a refit fits on learn rows only and never computes an OOF statistic on them | §10 |
| 3 | RD read counts every refit as a trial; the plan books K 1 | Ruling 3: K = 1 for the fixed automatic procedure; the forward read judges the procedure, not a model sha; any manual intervention in the loop is K +1 | §9 |
| 4 | Kill threshold 20 failed sr-v4's rev 9 false-alarm sims | Ruling 4: threshold 20 with the ladder 25 / 30 / 40 fixed in advance, settled by false-alarm simulation in S2's code before the first send | §8 |
| 5 | Plan "beat the parent" vs architect "within 0.01 R" | Ruling 5: keep tolerance 0.01 R; a strict beat-parent test on 5 days selects on noise; guards are G0 and random template on the 20-day score plus auto-revert | §10 |
| 6 | ML proposal's demo PASS against G0 only; plan needs G0 and random | Ruling 6: both comparators kept; "NULL (underpowered)" pre-declared; low power at about 120 random rows stated | §7 |
| 7 | Skip on the best q20 over templates, not the chosen template's | Code changed (b9d8be95): skip reads the chosen template's own q20 | §3 |
| 8 | No V_model mean in GateRead, so the skip-all baseline was not reported | Code changed (b9d8be95): `v_model_mean`, `lo95_model`, `ub95_model` against 0 R, report only | §5 |

Every code change above is inside spec_sha 9d1d1637…30e2 (b9d8be95).

## References

- Andersen, T., Bollerslev, T., Diebold, F. X., Labys, P. (2003). Modeling and forecasting realized volatility.
  *Econometrica* 71(2). FX (DM/$, ¥/$) 1986-1999 intraday *(sample end unverified)*; gross (no trading costs). Robust, replicated.
- Corsi, F. (2009). A simple approximate long-memory model of realized volatility. *Journal of Financial
  Econometrics* 7(2). S&P 500 futures, USD/CHF, T-bond futures, about 1989-2003 *(sample period unverified)*; gross. Robust, replicated.
- Waudby-Smith, I., Ramdas, A. (2024). Estimating means of bounded random variables by betting. *JRSS-B* 86(1).
  Method only (the kill e-process).
- In-house: `prereg-2026-11-29-sr-v4-history-replay-filters.md` (rev 9 harm watch, §0 cost frame);
  `prereg-2026-11-25-multi-tf-learning.md` §0a (H-101); `prereg-amendment-2026-12-02-dp-v1-encoder-v3.md`.

## Signatures

Quant signature (Principal Quantitative Researcher, methodology review), 2026-12-11: SIGNED rev 2 at code b9d8be95, spec_sha 9d1d1637e5b816f7eaa4d3be24b76fba95f3f44ae7725167c4f92e00763e30e2 (recomputed independently); reading rule §5 fixed before any data; K 1 to be booked before any fit; history read 2014-17 once; holdout and confirm sealed.

Note for the evaluator: spec_sha hashes file bytes, so recompute it on the brain checkout and confirm it equals 9d1d1637… before booking K (a line-ending change would refuse the booking, which fails safe).

## Closure (2026-12-12; recorded 2026-12-14)
History read (§4, once, OOF 2014-17, read_key 8ef570a0ee5e): ABSTAIN under §5 rule 3 (keep share 0.0 < 0.10; HARMFUL checked first: ub95 Δ1 > 0). Δ1 = +0.341 R/event (V_model 0, G0 −0.341 R/event net, history-replay costs, pooled over Z9D/Z10D/Z5P/Z3D/RBR15, n 49,391 events, 792 days); one-sided day-block bounds of the mean day sum 20.23..22.29 R/day (≈ +0.32..+0.36 R/event). Leak legs pass; the shuffle Δ3 leg is vacuous at keep 0. Not an edge. K booked: registry trial row 3472 (geo-v1 K = 1); verdict row 3474 'stop' (evaluator, 2026-12-14 07:36 UTC). No serving; jobs unscheduled; GEO rows retired 2026-12-12; reopening needs a new card and spec id (K +1).
