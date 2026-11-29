# Pre-registration: `dp-v1`, a deep policy for entry, size and exit on a frozen self-supervised encoder, served on demo (H-109)

Principal ML researcher, 2026-11-29. This card answers the owner directive of 2026-11-29: every trading decision is
learned, covering entry, exit, stop, target, trailing and size. It was written **before any dp-v1 label, fit, score or
outcome statistic exists**. Everything behind it is outcome-blind:
- the decision and horizon timestamps of PR #535 (`~/tmp/hr-counts-1129/learn/rows_learn.parquet`, columns `window`,
  `arm`, `tf`, `decision_utc`, `side`, `horizon_end_utc`, `session_day`; it has no label column);
- the outcome-free SEQ-1 embedding run of 2026-11-28 (`~/tmp/seq1-embed-2026-11-28b`, its pretext losses and wall
  times);
- the hardware and disk facts below.

The arithmetic script is in the PR description. No label was read.

**Status: proposed.** Before any label is read, it needs:
- the quant's signature on §12 Q1-Q10;
- trading-safety's signature on §12 T1-T6;
- the CTO's rulings on §12 C1-C5.

Real money is untouched (§9). It books **K 2 at fit** (§10): one for the entry head, one for the size head. The exit
heads are booked in the exits card (§5.3), not here.

## 0. Frame: what is known, and the honest reading of the directive

| Fact | Value | Source |
|---|---|---|
| Labelled gold arm candidates | gross +0.038 R, cost 0.074 R, net −0.036 R | sr-v4 card §0 |
| H-101 `zoo-v1`, 10 retired gold arms, 40 inputs | NULL. Edge vs no-model +0.004 to +0.0065 R, shuffled AUC 0.497-0.502, K 8 | `prereg-2026-11-25-multi-tf-learning.md` §0a |
| H-104 zoo-v2, SEQ-1 label head, RL-X1, agg-v1 on gold | 0 of 38 cells started, **UNTESTABLE** (S0-3: no fresh route with power; gold confirm has 149 graded days, all in 2018), K 0 | `prereg-2026-11-28-zoo-v2-dl.md` §13 (PR #521) |
| sr-v4 per-arm capacity | 2-7 columns per arm (Riley at n_eff, fold 2010-13) | sr-v4 card §3 |
| SEQ-1 outcome-free embedding, gold, 2026-11-28 | 1h: 47,280 windows; pooled 1h-1d: 87,252. Out-of-fold pretext loss 0.881, against 0.977 for the best constant: about 10 % better. 5-seed linear CKA 0.925. 65.5k windows fitted in 100.6 s on 8 threads | handoff `2026-11-28-seq1-embed-first-fit.md`; `~/tmp/seq1-embed-2026-11-28b/*/summary.json` |
| **Pooled gold n_eff across the 9 sr-v4 arms (new, outcome-blind, §3)** | **5,179** on 2010-17 and **2,507** on fold 2010-13 at ρ_day 0.25, with uniqueness counted across arms. The sum of the per-arm values is 41,043 / 21,103 | this card §3 |

**The directive asks for deep learning in every decision. At these sample sizes the honest version of that is:**
1. **The deep part is the encoder.** Its outcome-free data is large in rows: windows from every graded instrument and
   timeframe. It never sees a label, so it does not count against the label budget (Q1).
2. **The decision layers are small.** The heads for entry, size and exit that do see labels are linear on a few
   principal components of the frozen embedding. Their size is fixed by the house Riley rule at pooled n_eff, which
   allows **4 to 48 columns** depending on the quant's ruling Q2 (§3). There is no setting in which a trainable MLP head
   is honest on gold.
3. **"Effectively unlimited" holds for the encoder's rows, not for information about P&L.** Pooling 11 instruments
   multiplies label n_eff by at most 11/(1 + 10·ρ_inst): 1.83 at ρ_inst 0.5 and 1.38 at 0.7 (the U2 rule). That is
   less than 2×, not 11×.

**Where I expect value (P4, stated before any data).**
- **Entry:** expected NULL, the same as H-101 and sr-v4 (§0 of each). The embedding mostly encodes recent volatility
  and range: the pretext predicts the next bar's move and range. Volatility predicts the size of a move, not its sign.
- **Size:** expected small and positive on risk-adjusted terms. Volatility forecastability is one of the most
  replicated facts in finance (§13). But the evidence that scaling size by volatility pays out of sample is mixed
  (Cederburg et al. 2020 against Moreira & Muir 2017). Also, R is already scaled by ATR, so less benefit is left.
- **Exits (template choice):** this is the best-powered head. History replay labels **every template on every
  candidate** (full information), so the test is a paired difference with low variance (§6).
- **Prior that any dp-v1 head passes the forward promotion rule (§8) by 2027-06-30:** entry about 2 %, size about 10 %.
  The exit heads' priors belong to the exits card.

**Why run it anyway.**
- It is the owner directive.
- It puts one shared, point-in-time representation behind every decision, with logged propensities, rollback and kill
  rules, on demo within days.
- It has the only design here whose evidence costs no fills: forward replay labels score every head
  counterfactually (§8).

## 1. Card

| Item | Value |
|---|---|
| Config | spec `dp-v1`, `objective_id = obj-v1` (offset form, ADR 0098). Encoder `seq1-emb-v2` (§2). Heads E1 entry, S1 size, X* exits (the exits card). Gold Dukascopy XAUUSD 1m replay of the 9 sr-v4 arms |
| Arms × timeframe | the sr-v4 nine: Z1P 1m, Z2P 1m, Z9D 5m, Z10D 5m, Z5P 5m, Z3D 5m, S1A 5m, S1B 5m, RBR15 15m. No arm is added: F1A and RB1H stay dropped (sr-v4 §12) |
| Encoder timeframes | 1m, 5m, 15m, 30m, 1h, 4h, 1d, with 1w pooled into 1d as in seq1-v1. **2h is excluded** until it has a bar rule (TF-2h, sufficiency.md) |
| Economic reason | The arms lose to cost, not to gross. A shared representation of the recent path, at three scales (native tf, 1h, 1d), can tell high-dispersion states from low-dispersion ones. That information sets **size** (risk per unit of expected dispersion) and **exit geometry** (bracket width against the coming range) better than it sets direction. Entry is kept only where predicted gross beats the known decision-time cost |
| `research.yml` inputs | new settings block `research.deep_policy_v1` with the constants of §11, tighten-only validators |
| P4 screen expectation | E1 NULL against the sr-v4 control; S1 small positive on per-trade risk-adjusted R; X* per the exits card |
| Gates | history screen §6; demo serving §7; promotion §8; kill §9 |
| Trial cost | **K 2** (E1, S1), booked at fit (§10). About 12 h of CPU (§4). **£0 spend** |
| Aims served (ADR 0106) | aim 2 (protect capital: size can only scale down, fail-closed fallback ladder); aim 5 (adapt: weekly learning refits, rollback); aim 7 (point in time: per-fold encoders, asserted windows); family A (encoder) with F-style volatility (S1); D (RL) is not used |
| Owners | ml-researcher (encoder and heads, report); implementer ×2 (encoder v2 and numpy inference; trainer and serving hook); data-engineer (parity, FX10 replay rows); exits-researcher (X heads); trading-safety-reviewer (hook, size, exits); evaluator (K, reads); quant (signature); CTO (compute, inference) |

## 2. Architecture

```
bars (1m..1w, UTC, as of available_utc)
   │  three causal windows per decision: native tf, 1h, 1d (64 closed bars each, ATR-scaled OHLC + valid)
   ▼
E: seq1-emb-v2 (frozen, outcome-free)    causal TCN trunk of seq1-v1 (40 ch, k 3, dilations 1..32, ~58k params)
   │  8-dim bottleneck per view  →  z = [z_native, z_1h, z_1d] ∈ R^24
   ▼
P: label-free PCA (fit on the training span's corpus windows) → PC_1..PC_p, standardised
   ▼
Heads (the only trainable parameters that see labels; capacity §3):
   E1 entry   ĝ(x) = ĝ_v4,arm(x)  +  b + γᵀ u(x)       keep iff ĝ(x) − cost(x) > 0    (u = PC_j and side·PC_j, in a fixed order)
   S1 size    log σ̂²(x) = a + δᵀ PC_{1..q}(x);  f = clip(σ_ref / σ̂(x), F_MIN, 1);  lots = f × RiskGate cap / stop distance
   X* exits   template t*(x) ∈ menu M (exits card), from the paired gross-difference heads on the same PCs; fallback xt-v1
```

**2.1 Encoder E (`seq1-emb-v2`).** Same trunk, pretext, loss, regularisation and seeds as `seq1-emb-v1`
(`goldbot/research/seq1_embed.py`). Four changes, each a new spec, frozen at the code sha that merges:
1. **Timeframe channels 1m-1d** for the embedding only. `seq1.judged_tf` refuses sub-hour for the *label head* (R11),
   and `seq1_embed.rows` calls it today. v2 uses its own tf one-hot and leaves the R11 refusal on the label head
   untouched (Q5).
2. **Multi-instrument corpus, streamed.** Windows are cut on the fly from the raw 1m parquet and resampled by
   `resample_bars`. No design `.npz` is materialised: the 11-28 run wrote 308 MB for 87k windows, so 2M windows would
   be about 7 GB.
3. **No instrument id.** Inputs are ATR-scaled and tick volume is never used, so Dukascopy and broker bars are
   comparable (the sr-v4 §2 parity failure of `dist_vwap48_atr` came from `tick_count`).
4. **Three views per decision** (native, 1h, 1d), concatenated to 24 dims. The PCA artifact (`PcaArtifact`, sha
   pinned) is fit on the training span's corpus windows, label-free.

**Corpus (fixed now).**
- Members:
  - XAUUSD (Dukascopy);
  - the FX10 pairs (HistData 1m);
  - XAUEUR, XAGUSD, indices and energy at 1d and 1w only (grade B is daily-only under r11-v2.1).
- Months: A or A-consistent months under the served tiers file (sha256 ff653ea7...), and B months at 1d/1w.
- **Windows (raising checks, not `assert`):**
  - allowed: learn_old 2003-01..2005-12 and learn 2010-01..2017-12;
  - every window's last bar must lie inside them;
  - any bar at or after 2018-01-01 raises;
  - any bar in test_old (2006-02..2009-12) or in the gap month 2006-01 raises;
  - any holdout bar raises (`WN.HoldoutSealed`).

  **test_old is excluded** although no label enters. The pretext learns the distribution of next-bar moves, and on
  test_old that is near-outcome information. It would spend test_old's freshness as a route.
- Sampling: about 2.0M windows per fit, equal across (instrument, tf) cells, all bars where a cell has fewer. The
  sampling seed is fixed.

**Per-fold encoders (quant ruling R-c of 2026-11-26, applied).**
- Every outer fold (OOF years 2014, 2015, 2016, 2017) fits its own encoder and PCA on corpus bars that end before the
  fold's first test decision minus the embargo. The embargo is the window × tf plus the arm's longest hold
  (`seq1_embed.fold_embargo`).
- The served v0 encoder is fit on the full corpus (2003-05 + 2010-17).
- The served embedding is the pre-named first seed. The other four seeds are fitted only for the CKA stability report
  (pass bar: mean CKA ≥ 0.85). No seed is selected.

**2.2 Head E1, entry (residual on the sr-v4 control).**
- **Offset.** ĝ_v4,arm is the frozen sr-v4 ridge of the same fold, cross-fitted on training rows: 5 day-block inner
  folds, so no row's offset saw its own label. That gives one head on top of the control, and the information it adds
  is exactly the embedding block.
- **Inputs.** u(x) takes columns in this label-blind order: PC1, side·PC1, PC2, side·PC2, ... The head takes the first
  p_E (§3), plus one pooled intercept b. It is a closed-form ridge with prior λ = 540 effective rows, uniqueness weights
  normalised to Σw = n_eff, and the gross r2 label clipped at ±10 R.
- **Keep rule.** Keep iff ĝ(x) − cost(x) > 0, with cost(x) at decision time only (sr-v4 §2). There is no threshold
  and no calibration map (sr-v4 Q4 carried over).

**2.3 Head S1, size (volatility, not edge).**
- **Variance model.** log((gross − ĝ)² + 0.01) is regressed on PC_1..PC_q, symmetric terms only, plus an intercept.
  The model is a ridge, λ 540.
- **Size fraction.** σ_ref is the 25th percentile of σ̂ on the training fold. f = clip(σ_ref/σ̂, F_MIN 0.25, 1).
- **Why inverse σ, separate from E1.**
  - Size and entry are attributed separately, and each has its own read.
  - Inverse σ is the robust form (Harvey et al. 2018).
  - An edge-scaled (Kelly) fraction would put the noise of E1 into the size.
- **Bounds.** f only ever scales **down** RiskGate's own per-trade risk cap. The RiskGate computes lots from f × its
  cap and the stop distance, and clamps f to [0, 1] in plain code (T1). On real money f is ignored (§9).

**2.4 Exit heads X* (interface; the exits card governs).**
The exits-researcher's `docs/research/prereg-2026-11-29-exit-learning.md` (branch `research/exit-learning-card`) had
not been pushed when this card was written. This section is the proposed interface. Where the exits card differs on
exit semantics, the exits card wins, and this card is amended at 0 K before any label is read.

| Interface item | Proposal |
|---|---|
| Representation | the same frozen E and PCA artifacts (sha pinned). X heads read PC_1..PC_p at decision. A dynamic (in-trade) head reads E on each newly closed bar of the native tf, plus time in trade and MFE/MAE in R so far, all point in time |
| Action | a template id t from a finite menu M fixed in the exits card. Each template has an initial hard stop, a target, a trail rule and a time stop. xt-v1 (the arm's current bracket) is template 0 and the fallback |
| Labels | history replay of **every** template on **every** candidate (full information), r2 net with swap per rollover, gross for training (the offset form) |
| Size coupling | risk per trade = f × RiskGate cap, whatever the template. Lots = risk / the template's initial stop distance, so a wider stop means fewer lots and the same R at risk |
| Capacity | each X head is charged at pooled n_eff under §3. M and the columns per template are fixed in the exits card from the §3 table |
| Evidence | paired d = net(t*) − net(template 0) on every forward replay candidate (§8) |
| Safety | every template carries a broker-side stop at entry. A stop is never widened after entry. Exits are never gated. On fail-closed the trade keeps template 0 (T2) |
| K | booked by the exits card. The e-BH family for promotion is E1, S1 and the exits card's heads together, as one policy (Q7) |

## 3. Capacity: the arithmetic, and what the quant must rule

**The rule (house Riley, sr-v4 §3):** trainable columns ≤ (1 − 430/n)·(n + 540)/430, on the smallest training fold
(2010-13), with n = n_eff.
- n_eff = min(Σu, Kish(u)) / [1 + (m̄ − 1)·ρ_u,day].
- u is the López de Prado uniqueness over [decision, horizon end).
- m̄ = Σm²/Σm of the per-day uniqueness mass.
- **One intercept is charged as a column.** sr-v4's card_inputs = c + 1.

**Why the frozen encoder is not charged (Q1).**
- The rule bounds overfitting to labels: shrinkage and calibration of a model's fit to outcomes. The encoder E and the
  PCA P never see a label, an outcome, a P&L or a bar after the decision. They are fixed transforms, like ATR or a
  rolling z-score, so their 58k weights are not label-fitted parameters.
- What **is** charged is what the heads fit: every PC column the head uses, the intercept, and per template for the X
  heads. This matches ruling R-c: "Riley charges 8 inputs" for the 8-dim block.
- **Three conditions make the exemption hold, and they are pre-registered here:**
  1. the encoder spec, corpus, views, dimension and PCA are frozen before any dp-v1 label is read. Any change after a
     read is a new spec at K +1;
  2. per-fold refits (§2.1);
  3. no fine-tuning of E on labels, ever. A fine-tuned encoder would need nested cross-fitting and its own card
     (R-c).

**Pooled n_eff, outcome-blind (computed 2026-11-29 from `rows_learn.parquet` timestamps; 142,924 native-tf learn rows,
2,068 session days).** As a check, the per-arm sum reproduces sr-v4 (41,043 against 41,044).

| Charge | n_eff 2010-17 | n_eff fold 2010-13 | n_eff per session day | Columns allowed, fold 2010-13 (incl. intercept) |
|---|---|---|---|---|
| **A: uniqueness across arms (one gold path), ρ 0.25** | 5,179 | **2,507** | 2.50 | **5** |
| A′: as A at ρ 0.447 (the 15m binding) | 3,253 | 1,617 | 1.57 | 3 |
| C: A + FX10 rows, ρ_inst 0.5 (×11/6) | 9,495 | 4,596 | — | 10 |
| C′: A + FX10 rows, ρ_inst 0.7 (×11/8) | 7,121 | 3,447 | — | 8 |
| B: arms independent (per-arm sum, sr-v4 §3) | 41,043 | 21,103 | 19.85 | 49 → **40-feature cap binds** |
| D: B + FX10, ρ_inst 0.5 | 75,246 | 38,689 | — | 90 → cap binds |

**How to read it.**
- Under charge A, uniqueness is counted across the 9 arms. Their labels overlap in time on one gold path (Σu 20,848 of
  142,924 rows, m̄ 13.1 per day). **Pooling nine gold arms then buys less than the single best arm** (Z2P alone,
  6,183). It does not buy 41k.
- The truth lies between A and B. It depends on how correlated the outcomes of concurrent candidates from different
  rule bodies are. Candidates on opposite sides are negatively correlated, which helps.
- **Q2 asks the quant to choose the charge:**
  - A, the default and conservative;
  - or a measured between-arm ρ_arm,day, by the D-12 method, on the H-101 W2 labels of these arms. Those labels were
    already read in 2026-11, so the measurement adds no new information (0 K).
- FX10 rows (C, C′) exist only after the FX10 replay of these rule bodies (§4 step 10). They enter only as **learning
  versions** (§7), never v0.

**Columns per head, mechanical in the ruled charge (frozen now).** One column is the intercept:
- p_E = allowed − 1, taken in the §2.2 order;
- q_S = allowed − 1, symmetric PCs only;
- X heads: the exits card divides the same allowance per template.

There is one ceiling: **v4 inputs + dp inputs ≤ 40 per live model** (`check_feature_cap`), so p_E ≤ 40 − (c_arm + 1).

| Ruled charge | E1 columns | S1 columns | Note |
|---|---|---|---|
| A | intercept + PC1, s·PC1, PC2, s·PC2 | intercept + PC1..PC4 | default |
| A′ | intercept + PC1, s·PC1 | intercept + PC1, PC2 | |
| B | intercept + 24 PCs × {sym, side} truncated to 40 − (c_arm + 1) | intercept + 24 PCs | |

The quant also rules (Q3) that the sr-v4 offset's columns stay charged per arm, at each arm's own n_eff (as signed on
#537), and the residual block at pooled n_eff. Q4 asks whether two heads on the same rows each get the full allowance,
or share it. I propose each, because each is a separate model with its own outcome and its own read.

## 4. Compute, storage and build steps

**Hardware (checked 2026-11-29).**
- Apple M2 Pro, 12 cores, 16 GB RAM.
- torch 2.15 reports MPS available, so there is an integrated GPU. **It is not used for any record fit:** MPS kernels
  are not guaranteed deterministic, and ADR 0106 §7 requires an exact rebuild. CPU only, `use_deterministic_algorithms`,
  as in seq1-v1.
- Disk: **27 GB free** of 926 GB. `~/tmp/dense-labels` is 146 GB and `~/tmp/feature-store` is 75 GB. Those are the
  cleanup candidates, and the decision is the data-engineer's and the CTO's.

**Throughput, measured 2026-11-28.** 65,548 windows in 100.6 s at 8 threads, about 8 epochs (best epoch 5 plus
patience 3). That is about 5,200 window-epochs a second for the 58k-parameter trunk.

| Step | Work | CPU wall (8 threads) | New disk |
|---|---|---|---|
| Encoder fit | 2.0M windows × ≤ 8 effective epochs (cap 30) | about 55 min (budget 1 h 15) | 0.3 MB artifact |
| Fits | 4 OOF-fold encoders (1 seed) + served v0 (5 seeds) = 9 | **about 9-11 h**, overnight | about 3 MB |
| Embedding inference | 143k candidates × 3 views × 5 encoders | < 5 min | about 50 MB |
| Head fits, OOF report, 10,000-draw day-block bootstrap | closed-form ridge | < 30 min | about 30 MB |
| Leak suite (§5) | including truncation at 1m-1w | about 30 min | — |
| FX10 replay rows of the 9 bodies (step 10) | `history_replay` on HistData 1m | about 2-4 h | about 100 MB |
| **Total** | | **about 12-16 h CPU** | **< 1 GB** (raw read in place; peak RAM about 2 GB) |

**GPU route: not needed.**
- The binding constraint is head capacity (§3), not encoder size. A larger encoder adds no label budget, and on
  ATR-scaled OHLC the 58k trunk already beats constants out of fold.
- A free Colab or Kaggle GPU would mean uploading licensed market data to a third party (the data local-only rule of
  2026-10-27), so it is not proposed.
- **Spend: £0.** Nothing goes to the CFO.
- **CTO ruling C1:** the fits run on the Mac, which is what the brief states, or on the ops VM (the 2026-11-23 rule
  "nothing on laptop"). On a 4-core ARM VM the wall time is about 2.5× longer: about 1.5 days.

**Build steps and durations.** Each step starts on completion of its inputs. Dates are the earliest if every
dependency lands; they are not promises.

| # | Step | Owner | Duration | Earliest done |
|---|---|---|---|---|
| 1 | Signatures: quant Q1-Q10, trading-safety T1-T6, CTO C1-C5 | quant, TS, CTO | 1-2 days | 2026-12-01 |
| 2a | `seq1-emb-v2`: tf one-hot 1m-1d, streamed multi-instrument corpus, tier mask, window raising checks, three views, `PcaArtifact` | implementer A | 1 day (starts now; design is label-free) | 2026-11-30 |
| 2b | Torch-free numpy forward of the TCN and PCA for services, with parity against torch (atol 2e-6) and a test that services import no torch (C2) | implementer A | 0.5 day | 2026-12-01 |
| 2c | `dp_v1_train.py`: cross-fitted v4 offsets, E1 and S1 ridge, the mechanical p(n_eff), folds, purge and embargo as sr-v4 §4, run manifest, rebuild | implementer B | 1.5 days | 2026-12-02 |
| 2d | Serving: shadow scorer spec `dp-v1` (scores every replay-only candidate; stores encoder, PCA and head shas, ĝ, f, t*, propensities), `<ARM>DP` arms, `size_scale` into the RiskGate, template id into the exit planner, fallback ladder, harm sequences | implementer B | 2 days, + TS review 0.5-1 day | 2026-12-04 |
| 3 | Encoder fits (9), CKA report. Outcome-free, 0 K | ml-researcher | about 10 h, overnight | 2026-12-02 |
| 4 | **Dependency: sr-v4 v0 fits exist** (its steps 2-5: K booked, r2 relabel, parity, leak suite) | per sr-v4 | event-driven | assumed 2026-12-03 |
| 5 | Parity of the PCs, Dukascopy against both brokers, 2026-10-01 onward, features only (§5) | data-engineer | 0.5 day | 2026-12-03 |
| 6 | Registry check, then **K 2 booked** on the brain's `state/research_registry.jsonl` before any OOF statistic | evaluator | 1 h | 2026-12-03 |
| 7 | Leak suite, then E1/S1 fits and the training report | ml-researcher | 0.5 day | 2026-12-04 |
| 8 | **Phase A, shadow on demo**: dp-v1 v0 scores every candidate; the forward clock starts | ml-researcher, ops | on 7 and 2d | **2026-12-04 (earliest)** |
| 9 | **Phase B, gating on demo**: `RBR15DP` on icm-probe (entry, size, X template 0 until the exits card signs); icm-demo after 7 days if no breaker trip, hook error or fail-closed share ≥ 5 % | ops, TS | on 8 + the TS hook sign | **2026-12-07 (Monday after the Sunday open)** |
| 10 | FX10 replay rows of the 9 bodies (outcome-blind counts first), then the first FX-pooled **learning version** (0 K) | data-engineer, ml-researcher | 2-4 days | 2026-12-10 |
| 11 | Phase C: 1m/5m `<ARM>DP` gating once sr-v4 F3 holds per cell (p95 vector wait ≤ 5 s; numpy inference adds about 1 ms) | ops | on F3 | event-driven |
| 12 | X heads switch from template 0 when the exits card is signed and its heads pass its history screen | exits-researcher | per the exits card | event-driven |

Steps 2a, 2b and 3 start before the signatures because they read no label and book no K. Their artifacts are frozen at
the step 1 sha, or rebuilt if a ruling changes the spec.

## 5. Validation (Stage 0, 0 K; every item must pass before the history read)

**Windows.**
- Labels: decisions **and horizon ends** in 2010-01-01..2017-12-31 23:59 UTC. A raising `WindowBreach` (as in #535)
  fires for any row at or after 2018-01-01 or before 2010-01-01.
- Tests: a fixture decided 2017-12-29 whose horizon ends 2018-01-02 raises, and so does a 2018 row.
- Encoder corpus: the §2.1 raising checks.
- Confirm (2018-01..2025-09), test_old and the holdout stay sealed. Nothing in this card reads them.

**Purged, embargoed walk-forward.** These are sr-v4 §4 unchanged:
- expanding yearly folds, OOF 2014-17;
- purge on horizon end;
- embargo per arm, 1-5 days, from `EMBARGO_DAYS`.

Added for this card:
- the fold's encoder and PCA are fit only on corpus windows that clear `seq1_embed.fold_embargo` (window × tf + the
  longest hold) before the test start. For the 1d view that is 64 daily bars (about 90 calendar days) + 5 days;
- the cross-fitted v4 offsets use 5 inner day-block folds inside the training fold, with the same purge.

**Leak suite.**
- Every sr-v4 §4 test, run on dp-v1 scores: label truncation invariance, feature shift ±1 bar, a day-block shuffle
  with OOF AUC inside 0.5 ± 4·SE, a planted 1-bar look-ahead and a planted 0.52-AUC leak that must both fail, and an
  oracle canary of +0.05 R that must be recovered.
- **Window truncation at 1m, 5m, 15m, 30m, 1h, 4h, 1d and 1w.** For 500 random decisions per tf, all three views
  computed on bars truncated at the decision must equal the full-store views bit for bit. A higher-tf bar is visible
  only at open + tf.
- **Causality of the trunk:** perturbing bars after position t leaves position t unchanged (the seq1 test, rerun on
  v2).
- **Encoder freshness:** the fold-2014 encoder's corpus holds no bar at or after 2014-01-01 − embargo (raises).
- **Pretext leak canary:** an encoder trained with one test-year month planted in its corpus must be detected by the
  corpus check before the fit.

**Parity, Dukascopy against broker, on level, scale and rank (the sr-v4 R2 bounds, per PC used and per raw dimension,
reported).**
- Data: the same decision bars from 2026-10-01, both brokers, features only, the `ENGINE_MINUTES` window. Bars are
  UTC-aligned before windows are cut (broker server time is converted, then checked against Dukascopy timestamps).
- Bounds: rank ≥ 0.9; |mean difference| ≤ 0.1 broker sd; sd ratio in [0.8, 1.25].
- A failing PC is removed and the next PC in the order takes its place, so the count is unchanged.
- The head passes parity only if every column passes. Otherwise it serves at the largest passing prefix, or
  intercept-only.
- The code-parity oracle (batch against serving, numpy against torch) passes on ≥ 2,000 decisions per arm tf.

**K booking.** The evaluator writes the two rows (`dp-v1:E1`, `dp-v1:S1`, rule_ref this file) on the brain's
`state/research_registry.jsonl`, after `check_budget` and before any OOF statistic. Before booking, the R7 check is
re-run there: any earlier confirm read of "arm + an embedding head" means that row cannot enter confirm. The count found
on the local mirrors is 0, because SEQ-1 was never fitted on labels.

## 6. History reading rule (written before any label; a seen screen, never evidence)

Gold 2010-17 replay is seen (H-101 read these arms). Every result below is a screen. Pooled over the 9 arms on OOF
2014-17, it uses the stationary day-block bootstrap: 10,000 draws, mean block 5 days, seed 20261129.

| Head | Statistic (per candidate, r2 net R) | SCREEN-POSITIVE | HARMFUL (not gated on demo) |
|---|---|---|---|
| E1 | Δ_E = mean((keep_dp − keep_v4)·net), against the control | Δ_E ≥ +0.02 R with one-sided 95 % lower bound > 0; kept mean net > 0; gross skill ≥ 0; Δ_E ≥ 0 at 2× cost with the keep set fixed; ≥ 100 rows where the keep decisions disagree, over ≥ 30 days | Δ_E one-sided 95 % upper bound < 0 |
| S1 | Δ_S = mean((f/f̄ − 1)·net) over **all** candidates (take-all sizing, independent of E1). f̄ is the fold mean. Also reported: per-trade Sharpe of f·net against net | Δ_S ≥ +0.015 R with lower bound > 0, and the risk-adjusted ratio ≥ 1 in ≥ 3 of 4 OOF years | upper bound < 0 |
| X* | per the exits card | per the exits card | per the exits card |

**Also required, every head:**
- seed stability (5 head seeds, which differ only by the cross-fit split): SD of Δ < 0.01 R;
- a ±10 % change in λ and in F_MIN moves Δ by less than half its value (ADR 0106 parameter-shift goal);
- **beats-GBT** (ADR 0106 §3): a LightGBM comparator with the G-cw recipe, fixed and fit-only, sealed, on the same rows,
  with the v4 columns plus PCs as inputs, is scored on the same OOF candidates. The deep head's Δ must be ≥ the GBT's
  Δ minus 0.005 R. This is read in the same read and adds no K (Q6).

The training report gives, per arm and pooled: counts, n_eff, p, parity removals, the leak suite, OOF AUC/IC of ĝ,
calibration-in-the-large and slope per year, keep share, Δ with its split into gross skill and cost avoidance, score
deciles, per-year Δ, the f distribution, and the CKA.

**Power of the history screen (σ 1.2 R; OOF n_eff = the 2010-17 value minus the fold value; MDE = 80 % power,
one-sided α 0.05).**

| Charge | OOF n_eff | E1: S > 0 at S +0.05 R (sr-v4 form) | E1 paired Δ MDE (disagree share 0.2) | S1 Δ MDE (sd 0.42 R) | X paired MDE (sd 0.6 R, assumed) |
|---|---|---|---|---|---|
| A | 2,672 | 0.96 | 0.026 R | 0.020 R | 0.029 R |
| A′ | 1,636 | 0.85 | 0.033 R | 0.026 R | 0.037 R |
| C (with FX10, learning versions only) | 4,899 | 1.00 | 0.019 R | 0.015 R | 0.021 R |
| B | 19,940 | 1.00 | 0.009 R | 0.007 R | 0.011 R |

- The screen is powered under every charge for effects of about 0.03 R.
- It is a screen of seen data, so it licenses gating on demo and nothing more. Confirm is not proposed here.
  - Gold confirm holds 149 graded days, all in 2018 (H-104 S0-3), and under charge A that is about 370 n_eff, which
    gives power below 0.3 at the Holm z.
  - **Q8:** sr-v4 §7 calls gold confirm "the only powered route ... n_eff thousands per arm". That conflicts with the
    H-104 S0-3 record. The quant should reconcile the two before any sr-v4 or dp-v1 confirm entry.

## 7. Demo serving

**Arms.**
- Each served arm gets a new learning-class arm `<ARM>DP` (for example RBR15DP), carrying the frozen rule body of the
  arm and role `learning`.
- **The control and twin is `<ARM>V4`** (sr-v4: fixed xt-v1 exit, fixed size, per-arm ridge filter), with the arm's
  existing random control.
- The retired row stays retired. Its replay-only row records every candidate, so every head is scored
  counterfactually on all of them.
- DP and V4 send as separate positions on the same demo account, each under the RiskGate's per-arm caps (T6 covers
  stacked exposure).

**Fallback ladder (the sr-v4 filters are the fallback).** Each level is logged as `fallback_level`:

| Missing or stale | Entry | Size | Exit |
|---|---|---|---|
| nothing | E1 | S1 | t* |
| X heads | E1 | S1 | template 0 (xt-v1) |
| S1 | E1 | f = 1 (the RiskGate's own size) | t* or template 0 |
| E1 or the encoder | **V4's keep decision** | f = 1 | template 0 |
| V4 also missing | **refuse** (fail closed; propensity 0) | — | — |

- Exits are never gated, and an open trade keeps its template's stop.
- The evidence read scores dp-v1 v0 on **every** candidate, whatever was served (sr-v4 R5 (i)).

**Explore, with propensity logged on every candidate.**
- **Entry.** `explore_u(candidate_id) < 0.10` sends a model-rejected candidate. Propensity is 1.0 for kept, 0.10 for
  explored and 0 for fail-closed (sr-v4 R5). Explore never sends while the gate is failed closed.
- **Exit template.** `explore_t(candidate_id) < 0.10` on a sent trade draws a template uniformly from M. The logged
  propensity of the template used is 0.9·1[t = t*] + 0.1/|M|. It exists only for the per-template fill-against-replay
  check.
- **Size.** There is no explore. The R outcome does not depend on size at these lot sizes, so the counterfactual size
  is exact from replay. The realised f after lot rounding is logged.
- Explore orders pass the RiskGate at f ≤ 1 and count toward every cap, halt, kill switch and money stop. They are
  excluded from edge reads.

**Weekly learning versions (0 K, never evidence; sr-v3 ruling 4).**
- Sunday after the 21:00 UTC cutoff, E1 and S1 are refitted on 2010-17 history plus the resolved live rows
  (`LIVE_UPWEIGHT` as in sr-v4).
- From step 10, FX10 replay rows are added at the ruled charge C or C′, with the columns re-derived mechanically from
  §3 and every encoder or PCA artifact unchanged.
- The encoder is **not** refitted weekly. A new encoder is a new spec. Monthly (ADR 0106 §7) it is refitted on the
  same frozen corpus rule plus any new graded months, served only as a learning version, after the PC parity and
  pre-serve checks.
- Pre-serve check, otherwise the parent stays:
  - fail-closed load;
  - parity on the last 500 vectors;
  - a deterministic artifact;
  - keep share within ±50 % relative of the parent's;
  - f distribution median within ±0.15 of the parent's.

**Anytime-valid harm rollback.** Each is a predictable plug-in empirical-Bernstein confidence sequence (Waudby-Smith &
Ramdas 2024; Howard et al. 2021), α 0.05, on per-day sums of replay labels, so no fills are needed.

| Test | d per forward candidate | Fires (upper bound < 0) → |
|---|---|---|
| H-child, per head version against its parent | E1: (keep_child − keep_parent)·net; S1: (f_c/f̄_c,pred − f_p/f̄_p,pred)·net; X: net(t*_c) − net(t*_p) | rollback that head to its parent; quarantine |
| H-v0, per head against the control | E1: (keep_dp − keep_v4)·net; S1: (f/f̄_pred − 1)·net; X: net(t*) − net(template 0) | that head reverts to its fallback level; the other heads continue |
| Label-free breaker | E1 keep share and S1 median f as in the sr-v4 breaker (trailing 50 candidates or 5 days) | revert to the parent |

f̄_pred is the running mean of f before the candidate (predictable). The simulation test asserts a false alarm rate
≤ α at any stopping time, and detection of an injected −0.15 R.

**Scope of every live action.**
- dp-v1 acts on the first unit of a new entry: keep or drop, f ≤ 1, and the template at entry.
- It never touches a cap, kill switch, pyramid add, an open trade's stop beyond its template rule, or any exit.
- Learned fills are learning-class: **they are never counted as edge evidence** (§8).

## 8. What live evidence promotes a head

**Evidence object.** The evidence object is the frozen v0 of each head (E1, S1, and X per the exits card), scored on
**forward replay candidates decided after Phase A activation**. Learning versions and fills are never evidence. Fills
are used only for the fill check, P4.

| # | Condition (all must hold, per head) |
|---|---|
| P1 | ≥ 30 days since activation (ADR 0106 §6). E1: ≥ 200 forward candidates, ≥ 100 where keep decisions disagree. S1 and X: ≥ 500 forward candidates |
| P2 | An e-process for the head's paired d > 0 (§7, against the control). It rejects under e-BH at q 0.10 over the family **E1, S1, and the exits card's heads** (Q7) |
| P3 | Point estimates: E1 Δ ≥ +0.02 R per candidate and kept − random control ≥ +0.05 R; S1 Δ ≥ +0.015 R; X per the exits card |
| P4 | Fill check: mean(fill net − replay net) on DP fills (kept, explore, every template) has a 90 % CI holding 0, or > −0.05 R. Otherwise the reads are repeated on fills with IPW |
| P5 | ADR 0106 §2: the trades, sized at ≤ 1 % risk under the real-money limits, never breach the 2 % daily loss and stay under the 15 % drawdown |
| P6 | ADR 0106 §3: the head beats the GBT comparator on the same forward candidates (point estimate) |

**Forward power (honest).**
- Anytime-valid at 80 %, α 0.05. Live candidates run about 88 a day across the 9 arms. n_eff per day is 2.5-3.2 under
  charge A and 20-25 under charge B.

| Head and effect | n_eff needed | Session days, charge A | Session days, charge B |
|---|---|---|---|
| E1 paired Δ +0.05 R | 1,760 | 550-700 | 70-90 |
| X paired +0.10 R | 550 | 170-220 | 22-28 |
| X paired +0.05 R | 2,200 | 690-880 | 88-111 |
| S1 Δ +0.03 R | 2,990 | 940-1,200 | 120-150 |

- **Under charge A, no head is promoted on forward evidence before 2028. Under charge B, a large exit effect could be
  promoted in about 5-6 weeks.** The Q2 ruling decides which world we are in. Neither world changes what is served on
  demo.
- Promotion grants a demo strategy arm and an evidence version. **It does not grant real money.** Real money needs
  `research_gates`, 2-3 months of paper that meet ADR 0106, the paper → tiny-live gate, and the owner's unlock phrase.

## 9. Kill rules and real money

| # | Trigger | Action |
|---|---|---|
| KD1 | H-child fires | that head rolls back to its parent; the version is quarantined |
| KD2 | H-v0 fires for a head | that head reverts to its fallback level. If it fires for E1, `<ARM>DP` follows V4's entry; a new head needs a new card (K +1) |
| KD3 | **Every DP fill counts** (kept, explore, fallback, any template, any f): anytime-valid CS upper bound on mean fill net R per trade (in R at cap) < 0, or cumulative ≤ −40 R per arm | `<ARM>DP` stops sending; shadow scoring continues; review |
| KD4 | Futility: 2027-06-30 with no head promoted, or an anytime upper bound < the P3 minimum with ≥ 2× the P1 counts | the head is retired in `hypotheses.md` |
| KD5 | Family: E1 and S1 are both NULL or HARMFUL at §6 **and** KD4 fires for both | "frozen-SSL-embedding heads on the retired gold arms" is retired; no re-test without new information |
| KD6 | Operational: breaker trip, a stale or missing artifact, a parity breach, a hook error | the fallback ladder (§7); refuse if V4 is also missing |

**Real money is excluded in code.**
- The dp hook, `size_scale` and template choice act only when `cfg.mode == "demo"` and `risk.gate.is_demo` hold.
- Config validation rejects `deep_policy: true` on any non-demo account.
- `RiskGate` ignores `size_scale` off demo and clamps it to [0, 1] on demo.
- Tests: a non-demo account never gates, never samples, never scales and never sends a `DP` arm, and a WARN is
  raised.

## 10. K and integrity

| Item | K |
|---|---|
| Encoder v2 fits (per fold and served), PCA, CKA, parity, leak suite, the n_eff and capacity arithmetic | 0 (outcome-free or label-blind; ADR 0085 A2 fit-only) |
| **E1 v0 (pooled, one hypothesis "9 arms + dp-v1 entry head")**, booked before any OOF statistic | **+1** |
| **S1 v0 (pooled)** | **+1** |
| GBT comparator inside the E1 and S1 reads | 0, if the quant agrees (Q6) |
| X heads | the exits card's K, not counted here |
| Learning versions (weekly, FX-pooled, monthly encoder), harm sequences, rollbacks | 0 (sr-v3 ruling 4: automatic, pre-specified, never evidence, `counts_toward_reads = false`) |
| Forward promotion read | 0 more (one anytime-valid read per head) |
| Any human choice after seeing a dp-v1 outcome (encoder variant, view, p, F_MIN, λ) | +1 each |

- **Total booked: K 2**, plus the exits card's heads. This is within 2026Q4 (ADR 0073); the brain registry is the count
  of record.
- **Not a re-test.**
  - **H-101** (B3 pooled logit on 40 price columns, sign objective, keep 2/3): dp-v1 adds a new information block (a
    multi-instrument, multi-scale outcome-free representation), the offset objective and capacity at pooled n_eff.
  - **H-104** (the SEQ-1 *label-trained* head on dense gold 1h-1d, closed UNTESTABLE for lack of a powered fresh
    route): dp-v1 never trains the encoder on labels. It judges arm candidates, not dense bars. Its route is forward
    demo with full-information replay labels, and it claims no power it lacks (§8).

## 11. Frozen constants (a change is a new `SPEC_VERSION` and new K)

| Constant | Value |
|---|---|
| `SPEC_VERSION` | `dp-v1`; encoder `seq1-emb-v2` |
| `ARMS` | the sr-v4 nine, native tf |
| `LEARN` | 2010-01-01 ≤ decision and horizon end < 2018-01-01 |
| `CORPUS_WINDOWS` | 2003-01..2005-12 and 2010-01..2017-12; test_old, 2006-01, confirm and holdout raise |
| `CORPUS_MEMBERS` | XAUUSD + FX10 (A or A-consistent months, all tfs); XAUEUR, XAGUSD, indices, energy (B, 1d/1w only) |
| `ENC_TFS` | 1m, 5m, 15m, 30m, 1h, 4h, 1d (1w → 1d); no 2h |
| `VIEWS` | native, 1h, 1d; 8 dims each → 24 |
| `ENC_TRUNK` | seq1-v1: window 64, hidden 40, kernel 3, dilations 1..32, dropout 0.1, wd 1e-4, lr 1e-3, batch 512, patience 3, max 30 epochs |
| `CORPUS_N` | 2,000,000 windows per fit, equal per (instrument, tf) cell, seed 20261129 |
| `ENC_SEEDS` | seq1-v1's five; served = the first |
| `CKA_MIN` | 0.85 |
| `CHARGE` | the quant's Q2 ruling: A (default), A′, a measured ρ_arm, or B |
| `P_E`, `Q_S` | the allowed count − 1 at the ruled charge (§3); ≤ 40 − (c_arm + 1) |
| `ORDER_E` | PC1, side·PC1, PC2, side·PC2, ... |
| `LAMBDA_ROWS`, `RILEY_PER_PARAM` | 540, 430 |
| `KEEP_RULE` | ĝ_v4 + b + γᵀu − cost(x) > 0 |
| `F_MIN`, `SIGMA_REF_Q` | 0.25, 0.25 |
| `EXPLORE_P`, `EXPLORE_T` | 0.10, 0.10 |
| `ALPHA_HARM`, `Q_EBH` | 0.05, 0.10 |
| `MIN_DELTA_E`, `MIN_DELTA_S` | 0.02 R, 0.015 R |
| `KD3_FLOOR_R` | −40 R per arm |
| `BOOT`, `MEAN_BLOCK_DAYS`, `SEED` | 10,000, 5, 20261129 |
| `FUTILITY_DATE` | 2027-06-30 |

## 12. Rulings needed (none assumed)

**Quant.**
- **Q1.** Is the frozen, outcome-free, per-fold encoder (and its PCA) exempt from the Riley charge, with only the head
  columns charged, under the three conditions of §3?
- **Q2.** Pooled n_eff: is the charge A (uniqueness across arms, 2,507 at fold 2010-13), or a between-arm ρ_arm
  measured by the D-12 method on the already-read H-101 labels (0 K)? This one ruling sets every head's columns and
  the forward power.
- **Q3.** The residual design: the v4 offset columns are charged per arm and the dp block at pooled n_eff, with
  cross-fitted offsets.
- **Q4.** Does each head get the full allowance, or do E1, S1 and the X heads share one?
- **Q5.** R11 (no judged direction model where break-even IC exceeds the best replicated IC) refuses sub-hour for the
  SEQ-1 label head. Does it bind an embedding block added to signed sub-hour sr-v4 filters? If it does, E1 serves
  RBR15 only, and S1 and X serve all nine.
- **Q6.** Is the GBT comparator inside the same read 0 K, and does Δ ≥ GBT − 0.005 R meet ADR 0106 §3 for demo
  gating, with "beats GBT" required only at promotion (P6)?
- **Q7.** Is the e-BH family E1 + S1 + the exits card's heads, as one policy?
- **Q8.** Reconcile sr-v4 §7's "confirm is powered" with H-104 S0-3 (149 graded gold confirm days).
- **Q9.** Is excluding test_old from the outcome-free corpus the right default, and is admitting learn_old 2003-05
  acceptable?
- **Q10.** The 40-feature cap counts the PCs used plus the v4 columns, not the 64 × 13 window cells. This needs the
  quant and the CTO.

**Trading-safety.**
- **T1.** `size_scale` = f ∈ [0, 1], clamped in RiskGate plain code. It only scales the RiskGate's own risk cap down,
  and is ignored off demo.
- **T2.** Every exit template carries a broker-side stop at entry. A stop is never widened. Template 0 is the fallback.
  Exits are never gated.
- **T3.** The fallback ladder of §7, including refuse when V4 is missing.
- **T4.** Template explore at 10 % of sent trades.
- **T5.** KD3 counts every fill.
- **T6.** DP and V4 as separate positions on the same account (stacked exposure on one candidate).

**CTO.**
- **C1.** Where the fits run: the Mac (12 h) or the ops VM (about 1.5 days), given the 2026-11-23 rule.
- **C2.** Torch-free numpy inference in services, with a parity test (services load no torch today).
- **C3.** Disk: 27 GB free. dp-v1 needs < 1 GB with no design materialisation. Cleanup of `~/tmp/dense-labels`
  (146 GB) and `~/tmp/feature-store` (75 GB) is a data-engineer and CTO call.
- **C4.** ADR 0106 §3 scope: does demo learning-class gating count as "deployed"? (With the quant, Q6.)
- **C5.** 2h stays out of the encoder until TF-2h lands.

**CFO:** no spend. **Owner-only:** none is taken. Real money, sizing limits and live unlock are untouched.

## 13. Literature (separating replicated from single-paper)

| Claim | Source | Sample, instrument, costs | Status |
|---|---|---|---|
| Pooled deep models across many assets beat asset-specific ones, and the learned features transfer to assets not in training | Sirignano, J. & Cont, R. (2019). Universal features of price formation in financial markets: perspectives from deep learning. *Quantitative Finance* 19(9), 1449-1459. https://arxiv.org/abs/1803.06917 | NASDAQ order books, about 1,000 stocks, 2014-2017 *(sample from memory, unverified)*; direction accuracy, **not net of costs** | single paper (venue verified) |
| Volatility is forecastable from its own recent history | Corsi, F. (2009). A simple approximate long-memory model of realized volatility. *J. Financial Econometrics* 7(2) *(unverified this session)* | many assets; a forecast, no P&L | replicated widely |
| Scaling exposure by inverse volatility raises Sharpe | Moreira, A. & Muir, T. (2017). Volatility-managed portfolios. *J. Finance* 72(4) *(unverified this session)* | US equity factors, monthly, 1926-2015; costs discussed | single paper, contested |
| ... but not reliably out of sample | Cederburg, S., O'Doherty, M., Wang, F., Yan, X. (2020). On the performance of volatility-managed portfolios. *J. Financial Economics* 138(1), 95-117. https://econpapers.repec.org/RePEc:eee:jfinec:v:138:y:2020:i:1:p:95-117 | 103 equity strategies; real-time versions mostly underperform; structural instability | single paper (verified) |
| Volatility targeting lowers tail risk across asset classes; the Sharpe gain is mainly in risk assets | Harvey, C. et al. (2018). The impact of volatility targeting. *J. Portfolio Management* 45(1) *(unverified this session)* | 60+ assets incl. commodities, daily, 1926-2017 | single paper |
| A linear probe on a frozen pretrained encoder can beat fine-tuning out of distribution | Kumar, A. et al. (2022). Fine-tuning can distort pretrained features and underperform out-of-distribution. *ICLR 2022* *(unverified this session)* | vision and NLP benchmarks; not finance | single paper, out of domain: a design argument only |
| Purging, embargo and average uniqueness | López de Prado, M. (2018). *Advances in Financial Machine Learning*, Wiley, ch. 4 and 7 | method | standard |
| Anytime-valid sequences, e-BH | Howard et al. (2021) *Ann. Statist.* 49(2); Waudby-Smith & Ramdas (2024) *JRSS-B* 86(1); Wang & Ramdas (2022) *JRSS-B* 84(3) *(unverified this session)* | method | standard |

None of these is evidence for gold. The design takes from them only that pooled representations transfer and that
volatility is predictable. It takes nothing about P&L.

## 14. Known failed in this area (do not re-test)

| Item | Result |
|---|---|
| H-101 zoo-v1 (B1-B5, F1-F3; 40 inputs; W2 bps; keep 2/3) on these arms | NULL, K 8 |
| H-104 SEQ-1 label head, zoo-v2, RL-X1 (fitted-Q exits), agg-v1, CAS-1/2 on gold | UNTESTABLE (S0-3), K 0. **dp-v1 does not refit any of them** |
| sr-v3 gold dense bodies, 15m-4h | intercept-only, keep 0 |
| sr-v2 live-only per-arm logit | rows insufficient |
| F1A and RB1H filters | dropped at 0 K (sr-v4 §12) |
| H-62 meta-labeller; specialists' LightGBM retrain | retired 2026-11-13 (shadow AUC 0.44) |
| R-15 box break and close 15m; H-99 RB1H/RB4H take-all | net −0.297 / −0.159 / −0.162 R |

## 15. What I would stop doing

- Stop fitting label-facing deep networks on gold. No ruling in §3 allows one: the deep part is the encoder.
- Stop expecting entry filters on these arms to carry the money. The likely value is in exit geometry and size, where
  the counterfactual labels are complete and the paired variance is low.
- Stop counting pooled arms as independent before the quant rules on Q2. On one gold path, nine arms are worth about
  as much as the best single one.

## References

The in-house references are:
- ADR 0073, ADR 0085, ADR 0098, ADR 0106 and ADR 0111;
- the sr-v3 and sr-v4 cards (`prereg-2026-11-29-sr-v4-history-replay-filters.md`);
- H-104 (`prereg-2026-11-28-zoo-v2-dl.md`, PR #521, §13);
- U2 (`prereg-2026-11-28-u2-pooled-body.md`, PR #523);
- `docs/data/sufficiency.md`;
- PR #535 (counts);
- the `goldbot/research/seq1.py` and `seq1_embed.py` modules;
- the handoff `2026-11-28-seq1-embed-first-fit.md`.

External references are in §13.
