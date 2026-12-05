# Pre-registration: `dp-v1`, a deep policy for entry, size and exit on a frozen self-supervised encoder, served on demo (H-109)

Principal ML researcher, 2026-11-29. This card answers the owner directive of 2026-11-29: every trading decision is
learned, covering entry, exit, stop, target, trailing and size. It was written **before any dp-v1 label, fit, score or
outcome statistic exists**. Everything behind it is outcome-blind:
- the decision and horizon timestamps of PR #535 (`~/tmp/hr-counts-1129/learn/rows_learn.parquet`, columns `window`,
  `arm`, `tf`, `decision_utc`, `side`, `horizon_end_utc`, `session_day`; it has no label column);
- the outcome-free SEQ-1 embedding run of 2026-11-28 (`~/tmp/seq1-embed-2026-11-28b`, its pretext losses and wall
  times);
- the hardware, disk and brain-host facts below.

No label was read.

**Status: proposed, revision 2.** Real money is untouched (§9). It books **K 2 at fit** (§10): E1 and S1. The exit heads
belong to xl-v1 (H-110, PR #540).

**Revision 2 (2026-11-29)** applies three reviews on #541 exactly:
- **Quant CHANGES** (comment 7254004519):
  - rulings Q1-Q10;
  - changes 1-8;
  - Q8 as a 0 K text amendment to sr-v4, in this PR: `prereg-amendment-2026-11-29-sr-v4-confirm-untestable.md`.
- **Trading-safety CHANGES** (comment 7253957108): HIGH-1, HIGH-2, MEDIUM-3, MEDIUM-4 and LOW-5, plus the new §9a
  "Code guarantees before serving".
- **CTO SIGN with conditions** (comment 7254022843, ADR 0113 in PR #543): C1-C5.

Still open before any step that needs them:
- the quant re-verifies the text of changes 1-8;
- trading-safety re-verifies §9a;
- **Phase B does not start until trading-safety has re-verified** (CTO).

## 0. Frame: what is known, and the honest reading of the directive

| Fact | Value | Source |
|---|---|---|
| Labelled gold arm candidates | gross +0.038 R, cost 0.074 R, net −0.036 R | sr-v4 card §0 |
| H-101 `zoo-v1`, 10 retired gold arms, 40 inputs | NULL. Edge vs no-model +0.004 to +0.0065 R, shuffled AUC 0.497-0.502, K 8 | `prereg-2026-11-25-multi-tf-learning.md` §0a |
| H-104 zoo-v2, SEQ-1 label head, RL-X1, agg-v1 on gold | 0 of 38 cells started, **UNTESTABLE** (S0-3: gold confirm has 149 graded days, all in 2018), K 0 | `prereg-2026-11-28-zoo-v2-dl.md` §13 (PR #521) |
| sr-v4 per-arm capacity | 2-7 columns per arm (Riley at n_eff, fold 2010-13) | sr-v4 card §3 |
| SEQ-1 outcome-free embedding, gold, 2026-11-28 | 1h: 47,280 windows; pooled 1h-1d: 87,252. Out-of-fold pretext loss 0.881, against 0.977 for the best constant: about 10 % better. 5-seed linear CKA 0.925. 65.5k windows fitted in 100.6 s on 8 threads | handoff `2026-11-28-seq1-embed-first-fit.md`; `~/tmp/seq1-embed-2026-11-28b/*/summary.json` |
| **Pooled gold n_eff across the 9 sr-v4 arms (outcome-blind, §3; quant reproduced it)** | **charge A, ρ 0.268: 4,914 on 2010-17, 2,387 on fold 2010-13, so 5 columns including the intercept.** The per-arm sum is 41,043 / 21,103, but it does not count as information (Q2) | this card §3 |

**The directive asks for deep learning in every decision. At these sample sizes the honest version of that is:**
1. **The deep part is the encoder.** Its outcome-free data is large in rows: windows from every graded instrument and
   timeframe. It never sees a label, and the quant exempts it from the per-input rule on the conditions in §3 (Q1).
2. **The decision layers are small.** The heads that see labels are linear on the principal components of the frozen
   embedding. **Each head carries 5 columns including the intercept** (Q2, charge A). With FX10 rows, learning
   versions carry 7 (C′). There is no setting in which a trainable MLP head is honest on gold.
3. **"Effectively unlimited" holds for the encoder's rows, not for information about P&L.**
   - Pooling the 9 gold arms buys less than the best single arm: on one gold path, a long and a short open at the same
     time are duplicates for a side-signed slope (Q2).
   - Pooling 11 instruments multiplies n_eff by 11/(1 + 10·ρ_inst), which is 1.375 at ρ_inst 0.7.

**Where I expect value (P4, stated before any data).**
- **Entry:** expected NULL, the same as H-101 and sr-v4. The embedding mostly encodes recent volatility and range, and
  R11 binds E1 below 1h (Q5).
- **Size:** expected small and positive on risk-adjusted terms. Volatility forecastability is widely replicated, but
  the evidence that volatility-scaled size pays out of sample is mixed (§13). R is already scaled by ATR.
- **Exits:** xl-v1's domain. History replay labels every action on every candidate, so its paired test has low
  variance.
- **Prior that a dp-v1 head passes forward promotion (§8) by 2027-06-30:** E1 about 1 % (RBR15 only, Q5); S1 about
  10 %.

**Why run it anyway.**
- It is the owner directive.
- It puts one shared, point-in-time representation behind entry and size, with logged propensities, rollback and kill
  rules, on demo within days.
- Its evidence needs no fills: forward replay labels score every head counterfactually (§8).

## 1. Card

| Item | Value |
|---|---|
| Config | spec `dp-v1`, `objective_id = obj-v1` (offset form, ADR 0098). Encoder `seq1-emb-v2` (§2). Heads E1 entry and S1 size. Exit heads are **xl-v1** (H-110), which consumes the same encoder. Gold Dukascopy XAUUSD 1m replay of the 9 sr-v4 arms |
| Arms × timeframe | the sr-v4 nine: Z1P 1m, Z2P 1m, Z9D 5m, Z10D 5m, Z5P 5m, Z3D 5m, S1A 5m, S1B 5m, RBR15 15m. F1A and RB1H stay dropped (sr-v4 §12). **E1's promotion and confirm read: RBR15 only** (Q5) |
| Encoder timeframes | 1m, 5m, 15m, 30m, 1h, 4h, 1d, with 1w pooled into 1d. **2h stays out** until TF-2h has a bar rule of record, and then only as a new encoder spec (CTO C5) |
| Economic reason | The arms lose to cost, not to gross. A shared representation of the recent path, at three scales (native tf, 1h, 1d), separates high-dispersion states from low-dispersion ones. That sets **size** (risk per unit of expected dispersion) better than direction. Entry is kept only where predicted gross beats the known decision-time cost |
| `research.yml` inputs | new settings block `research.deep_policy_v1` with the constants of §11, tighten-only validators |
| P4 screen expectation | E1 NULL against the sr-v4 control; S1 small positive |
| Gates | history screen §6; demo serving §7; promotion §8; kill §9; code guarantees §9a |
| Trial cost | **K 2** (E1, S1), booked at fit after the brain registry's `check_budget` (§10). About 12-16 h of Mac CPU (§4). **£0 spend** |
| Aims served (ADR 0106) | aim 2 (protect capital: size scales down only, fail-closed ladder); aim 5 (adapt: learning refits, rollback); aim 7 (point in time: per-fold encoders, windows that raise); family A (encoder) with F-style volatility (S1); D (RL) is not used |
| Owners | ml-researcher (encoder and heads, report); implementer ×2 (encoder v2 and numpy inference; trainer and serving); data-engineer (parity, FX10 replay rows, cleanup co-sign); exits-researcher (xl-v1); trading-safety-reviewer (§9a); SRE (brain PRC, census); evaluator (budget, K, reads); quant (re-verify); CTO (ADR 0113) |

## 2. Architecture

```
bars (1m..1w, UTC, as of available_utc)
   │  three causal windows per decision or in-trade bar close: native tf, 1h, 1d (64 closed bars each, ATR-scaled OHLC + valid)
   ▼
E: seq1-emb-v2 (frozen, outcome-free, next-bar pretext)    causal TCN trunk of seq1-v1 (40 ch, k 3, dilations 1..32, ~58k params)
   │  8-dim bottleneck per view  →  z = [z_native, z_1h, z_1d] ∈ R^24
   ▼
P: label-free PCA (fit on the training span's corpus windows) → PC_1..PC_p, standardised
   ▼
Heads (the only parameters that see labels; 5 columns each including the intercept, §3):
   E1 entry   ĝ(x) = ĝ_v4,arm(x) + b + γᵀ u(x)              keep iff ĝ(x) − cost(x) > 0   (u = PC1, side·PC1, PC2, side·PC2)
   S1 size    log σ̂²(x) = a + δᵀ PC_{1..4}(x), on (gross − ĝ_v4,cross-fitted)²;  size_scale f = clamp(σ_ref/σ̂, F_MIN, 1)
   xl-v1      exit heads per H-110, reading the charged PCs of the same E and P
```

**2.1 Encoder E (`seq1-emb-v2`).** It has the same trunk, loss, regularisation and seeds as `seq1-emb-v1`
(`goldbot/research/seq1_embed.py`). Five rules, each frozen at the code sha that merges:
1. **Pretext target: the next bar only**, at the window's own tf (its close move and range). It is never a multi-bar
   forward quantity (Q1 condition 4).
2. **Timeframe channels 1m-1d** for the embedding only. `seq1.judged_tf` keeps refusing sub-hour for the label head
   (R11).
3. **Multi-instrument corpus, streamed** from the raw 1m parquet through `resample_bars`. No design `.npz` is
   materialised: 2M windows would be about 7 GB.
4. **No instrument id and no tick volume.** Dukascopy and broker bars stay comparable.
5. **Three views per decision** (native, 1h, 1d), 24 dims in all. The PCA artifact (`PcaArtifact`, sha pinned) is fit
   on the training span's corpus windows, label-free.

**Corpus (fixed now; Q9).**
- Members:
  - XAUUSD (Dukascopy) and the FX10 pairs (HistData 1m), on A or A-consistent months, at every encoder tf;
  - XAUEUR, XAGUSD, indices and energy at 1d and 1w only, on B months (B is daily-only under r11-v2.1);
  - the served tiers file is sha256 ff653ea7....
- **Windows (raising checks, not `assert`):**
  - learn_old 2003-01..2005-12 is admitted (Q9);
  - learn is 2010-01..2017-12;
  - any bar in test_old (2006-02..2009-12) or in 2006-01 raises;
  - **any bar in 2018-01..2026-09 raises, always.** That covers confirm, 2025, and the holdout 2025-10-01..2026-09-30;
  - test_old is excluded because the pretext is near-outcome information there (Q9).
- Sampling: about 2.0M windows per fit, equal across (instrument, tf) cells, and all bars where a cell has fewer. The
  seed is fixed.

**Per-fold encoders (R-c; Q1).**
- Every outer fold (OOF 2014, 2015, 2016, 2017) fits its own encoder and PCA on corpus windows that clear the
  **fold embargo**: max(window × tf + the arm's longest hold, xl-v1's longest action horizon 2×H). Both cards'
  heads consume the same fold encoders (Q1 condition 5, quant change 5).
- The served v0 encoder is fit on the full corpus: 2003-05 + 2010-17.
- Per fold, the in-sample against OOF pretext loss is reported, descriptive only (Q1 condition 6). Embeddings of
  training rows come from an encoder that saw those rows' next bars, which biases OOF Δ **down**.
- The served embedding is the pre-named first seed. The other four seeds feed the CKA stability report only (pass bar:
  mean CKA ≥ 0.85). No seed is selected.

**2.2 Head E1, entry (residual on the sr-v4 control).**
- **Offset.** ĝ_v4,arm is the sr-v4 ridge of the same fold, cross-fitted on training rows over 5 inner day-block folds
  with the same purge. OOF scoring uses the fold's full-training v4 fit (Q3).
- **Inputs.** u(x) is PC1, side·PC1, PC2, side·PC2, plus one pooled intercept b: 5 columns. It is a closed-form ridge
  with λ = 540 effective rows, uniqueness weights normalised to Σw = n_eff, and the gross r2 label clipped at ±10 R.
- **Keep rule.** Keep iff ĝ(x) − cost(x) > 0, with cost(x) at decision time only. There is no threshold and no
  calibration map.

**2.3 Head S1, size (volatility, not edge).**
- **Label.** log((gross − ĝ_v4,cross-fitted)² + 0.01), regressed on PC1..PC4 (symmetric only) plus an intercept: 5
  columns, ridge λ 540.
  - The residual comes from the cross-fitted v4 offset, **never from E1's output** (Q4: no head trains on another's
    output).
  - The label and Δ_S are in **template-0 (xt-v1) R units**, whatever exit is served (quant change 8).
- **Size fraction.** σ_ref is the 25th percentile of σ̂ on the training fold. f = σ_ref/σ̂, then clamped as below.
- **Why inverse σ, separate from E1:** attribution is clean, it is the robust form, and E1's noise stays out of size.
- **How the size is applied (TS HIGH-2, binding):**
  - S1 travels as a **separate `size_scale` field**. It is **never** `Intent.multiplier`, whose clamp
    (`multiplier_bounds = (0.25, 1.5)`) allows 1.5×.
  - The RiskGate applies it **after** `sizing.effective_risk`: `target = min(eff.target, eff.target × f)`.
  - Before that it checks `math.isfinite(f)`. A non-finite f takes the S1 fallback level (f = 1, logged). Then f is
    clamped to [F_MIN 0.25, 1].
  - `size_scale` is ignored unless, **at check time**, `is_demo(...)` holds and `real_money()` is false. Config load
    alone is not enough.
- **The minimum lot.** S1 cannot size below `volume_min`, so it **does nothing on arms already at the minimum lot**. The
  realised f after lot rounding is logged on every order.

**2.4 Exits: xl-v1 governs (quant change 6; TS MEDIUM-4).** This card serves no exit head of its own. On every exit
point it defers to xl-v1 (H-110, `prereg-2026-11-29-exit-learning.md`, PR #540) and its HC1-HC7.
- **Binding until xl-v1 is amended to serve on `<ARM>DP` trades and is signed:** every DP trade runs **template 0 (the
  arm's xt-v1 bracket) only.** Nothing in this section serves on its own authority.
- **Once xl-v1 is amended and signed, the four points that defer to it:**
  1. **Population.** The xl-v1 exit heads run on `<ARM>DP` trades (#540, finding 2).
  2. **Fallback.** It is "`M` if served on that arm, else template 0". An open trade keeps the stop it already has. It
     never re-applies a stop, because that could widen it (TS LOW-6).
  3. **Template explore and propensity.** xl-v1's scheme is control 0.20, explore 0.08, head 0.72, and its logged
     propensity (explore 0.10 / |A_feasible|). This card has no `EXPLORE_T`.
  4. **Inputs.** X heads read the **charged PCs** of E and P, not raw z.
- **Stop cap, at every template and explore draw (TS HIGH-1, xl-v1 HC1):**
  - `RiskGate.max_stop_distance(intent, st)` (read-only) gives d_cap from the minimum-lot arithmetic **without the ADR
    0097 demo `free` exception**. Actions with d > d_cap are removed **before** they are scored or drawn.
  - The chosen stop is re-checked against the gate's floored `gd.stop_distance`. If that is above d_cap, the trade uses
    template 0, or is not sent if template 0 also fails. It is never sent wider.
  - At the minimum lot a wider stop risks more £. A wider stop keeps the same R at risk only for lots above
    `volume_min`.
- **One module.** The `size_scale` and exit interfaces land in one `goldbot/engine/exit_policy.py` (xl-v1 item 5). It
  writes the bracket and `size_scale` into the `Intent` **before** `RiskGate.check`.

## 3. Capacity: the arithmetic and the rulings

**The rule (house Riley, sr-v4 §3):** columns ≤ (1 − 430/n)·(n + 540)/430, on the smallest training fold (2010-13),
with n = n_eff.
- n_eff = min(Σu, Kish(u)) / [1 + (m̄ − 1)·ρ].
- u is the López de Prado uniqueness over [decision, horizon end), with concurrency counted across all 9 arms.
- m̄ = Σm²/Σm of the per-day uniqueness mass.
- The intercept is a column.

**Q2 (ruled): charge A.**
- ρ is the Σu-weighted D-12-xt binding across tfs, floored at 0.25. That is **0.268**.
- That gives fold 2010-13 n_eff **2,387**, so **5 columns including the intercept**.
- Why A is correct, not only conservative (quant): for a side·PC slope, a long and a short open at the same time on
  one gold path give the same (x, y) up to sign, so they are duplicates. The same holds for S1's squared residual.
  The independent-arms count overstates head information by about 8×.
- A measured ρ_arm is declined for v0 and for learning versions. It could return only as a card amendment signed
  before any dp-v1 or xl-v1 label is read.
- FX10 learning versions use **C′ (ρ_inst 0.7)** until U2 records a measured ρ_inst. Then that value applies.

**Pooled n_eff, outcome-blind.** Computed from `rows_learn.parquet` timestamps: 142,924 native-tf learn rows, 2,068
session days. The quant reproduced Σu 20,848, m̄ 13.10, fold Σu 8,305 and m̄ 10.25.

| Charge | n_eff 2010-17 | n_eff fold 2010-13 | Columns, fold 2010-13 (incl. intercept) | Use |
|---|---|---|---|---|
| **A, ρ 0.268 (ruled)** | **4,914** | **2,387** | **5** | v0 and gold-only learning versions |
| **C′: A + FX10 rows, ρ_inst 0.7 (×11/8)** | 6,757 | 3,282 | **7** | FX10 learning versions only (until U2 measures ρ_inst) |
| A′ (ρ 0.447), B (arms independent), C, D | 3,253 / 41,043 / — | 1,617 / 21,103 / — | 3 / 49 / — | **not ruled; for reference only** |

**Q1 (ruled): the frozen encoder is exempt from 430 per input** on six conditions:
1. The encoder spec, corpus, views, dimension and PCA are frozen before any dp-v1 label is read. A change after a read
   is a new spec at K +1.
2. Per-fold refits (§2.1).
3. There is no fine-tuning of E on labels, ever. That would need nested cross-fitting and its own card (R-c).
4. The pretext target is the next bar only.
5. The fold embargo is max(window × tf + the longest hold, xl-v1's 2×H).
6. The in-sample against OOF pretext loss is reported per fold.

The exemption covers E and P only. Every label-facing parameter downstream is charged, including any trunk in xl-v1.

**Q3 (ruled): approved.** The v4 offset is charged per arm at the signed sr-v4 counts. The dp block is charged at
pooled n_eff. Offsets are cross-fitted.

**Q4 (ruled): each head gets its full allowance** (5 columns), on three conditions:
- no head trains on another head's output;
- each read isolates its head: E1 against V4 keep, S1 take-all, X against template 0;
- the composite DP P&L is never evidence.

**Q10 (ruled): the 40-feature cap** counts the **distinct inputs of the composite policy acting on one trade**: the v4
columns, every PC used by any head, and the xl-v1 state inputs. The encoder's window cells are not counted.
- Per trade that is at most (c_arm + 1) + 4 PCs + the xl-v1 inputs, within 40. `check_feature_cap` asserts it per arm
  at serve time.

**Columns (frozen):**

| Head | Columns (5) |
|---|---|
| E1 | intercept, PC1, side·PC1, PC2, side·PC2 |
| S1 | intercept, PC1, PC2, PC3, PC4 |
| E1 / S1 learning versions with FX10 (C′, 7) | E1 adds PC3, side·PC3; S1 adds PC5, PC6 |

## 4. Compute, storage and build steps (CTO ADR 0113)

**Hardware (checked 2026-11-29).**
- **Mac:** Apple M2 Pro, 12 cores, 16 GB RAM, about 27-28 GiB free. The MPS GPU is present but **never used for a
  record fit**, because its results are not guaranteed reproducible (ADR 0106 §7). CPU only,
  `use_deterministic_algorithms`.
- **Brain:** A1.Flex, 2 OCPU, 12 GB. Hourly CPU max p95 is 98.7 % (CTO).
- **goldbot-ops:** does not exist.

**C1 (ruled): fits run on the Mac, never on the brain.**
- Per-fold checkpoints, so a run resumes after a sleep.
- Run under `caffeinate`, with at most 8 threads.
- Never alongside a full `ci_local`.
- **Pause if free disk falls below 15 GiB.**
- Only artifacts copied to the brain and sha-verified against their manifest (ADR 0109) are served.

**Recurring work (C1).**
- **Weekly ridge refits** of E1 and S1 run **on the brain**, outside the London and New York sessions, under
  `CPUQuota=50%` and `nice 19`. They start only after a brain measurement shows that engine pass p95 moves by ≤ 10 %
  during a refit. Until then the parent version serves.
- **The monthly encoder refit** (ADR 0106 §7) needs `goldbot-ops`, due 2027-01-04. Until then it is a tracked gap. It
  is not moved onto the Mac or the brain.

**C2 (ruled): torch-free numpy inference.** The serving PR ships only with a PRC **measured on the brain**:
- aarch64 parity at atol 2e-6 (the Mac alone does not count);
- per-candidate latency p50 and p95. "About 1 ms" is not claimed until it is measured;
- added RSS;
- engine restart to first pass, before and after the change;
- a missing or sha-mismatched artifact **switches DP off and falls back to V4**, and never crashes or blocks the engine
  (tested);
- the rollback (DP off by config) is run on the brain and timed, with persisted state intact.

The deploy goes to the brain only, outside sessions, with the 10-minute trading check per account.

**C3 (ruled): disk.**
- dp-v1 needs < 1 GB and reads raw/ in place, so it is not blocked.
- The 114 GiB cleanup (`disk-cleanup-1129.sh`, tiers A and B) is approved by the CTO once two things are done: the
  data-engineer co-signs that sr-v4 and history-replay read no tier B partition, and `dp_v1_train`, `seq1_emb` and
  `history_replay` are added to the script's busy regex. Running `--apply` is the owner's permission step, not an owner
  decision.

**Throughput, measured 2026-11-28.** About 5,200 window-epochs a second for the 58k trunk on 8 threads.

| Step | Work | Mac CPU wall (8 threads) | New disk |
|---|---|---|---|
| Encoder fit | 2.0M windows × ≤ 8 effective epochs (cap 30) | about 55 min (budget 1 h 15) | 0.3 MB artifact |
| Fits | 4 OOF-fold encoders (1 seed) + served v0 (5 seeds) = 9 | **about 9-11 h**, overnight, checkpointed | about 3 MB |
| Embedding inference | 143k candidates × 3 views × 5 encoders, plus in-trade bar closes for xl-v1 | < 15 min | about 100 MB |
| Head fits, OOF report, 10,000-draw bootstrap | closed-form ridge | < 30 min | about 30 MB |
| Leak suite (§5) | including truncation at the decision and in trade | about 45 min | — |
| FX10 replay rows of the 9 bodies | `history_replay` on HistData 1m | about 2-4 h | about 100 MB |
| **Total** | | **about 12-16 h** | **< 1 GB** |

**GPU route: not needed.**
- Head capacity binds (5 columns), not encoder size.
- A free cloud GPU would mean uploading market data to a third party.
- **Spend: £0.**

**Build steps.** Each step starts on completion of its inputs. Dates are the earliest if every dependency lands.

| # | Step | Owner | Duration | Earliest done |
|---|---|---|---|---|
| 1 | Re-verify: quant on changes 1-8; trading-safety on §9a (text); CTO ADR 0113 merged (#543) | quant, TS, CTO | 1 day | 2026-11-30 |
| 2a | `seq1-emb-v2`: next-bar pretext, tf one-hot 1m-1d, streamed corpus, tier mask, raising windows (2018-01..2026-09 always), three views, `PcaArtifact`, fold embargo with 2×H | implementer A | 1 day | 2026-12-01 |
| 2b | Torch-free numpy forward + PCA; parity against torch on the Mac (atol 2e-6) | implementer A | 0.5 day | 2026-12-01 |
| 2c | `dp_v1_train.py`: cross-fitted v4 offsets, E1/S1 ridge, the frozen columns, folds, purge, embargo, manifest, rebuild | implementer B | 1.5 days | 2026-12-02 |
| 2d | Serving through `exit_policy.py`: shadow scorer `dp-v1`, `<ARM>DP` arms (learning, not cohort), the separate `size_scale`, template 0 only, fallback ladder, DP+V4 bound, harm sequences, the §9a tests | implementer B | 2 days | 2026-12-04 |
| 3 | Encoder fits (9) on the Mac under C1, with the CKA and per-fold pretext report. Outcome-free, 0 K | ml-researcher | about 10 h overnight | 2026-12-02 |
| 4 | **Dependency: sr-v4 v0 fits exist** (its steps 2-5) | per sr-v4 | event-driven | assumed 2026-12-03 |
| 5 | Parity of the PCs, Dukascopy against both brokers, 2026-10-01 onward, features only | data-engineer | 0.5 day | 2026-12-03 |
| 6 | The brain registry's `check_budget` recorded; then **K 2 booked** (2026Q4, or 2027Q1 if it raises) | evaluator | 1 h | 2026-12-03 |
| 7 | Leak suite, then E1/S1 fits and the training report | ml-researcher | 0.5 day | 2026-12-04 |
| 8 | **Brain PRC (C2)** and the deploy outside sessions | SRE, implementer | 1 day | 2026-12-05 |
| 9 | **Phase A, shadow on demo**: v0 scores every candidate; the forward clock starts | ml-researcher, ops | on 7 + 8 | **2026-12-06 (Sunday open)** |
| 10 | **Phase B, gating on demo**: `RBR15DP` on icm-probe (E1, S1, template 0); icm-demo after 7 days if no breaker trip, hook error or fail-closed share ≥ 5 % | ops | on 9 + **TS re-verify of the §9a code** | **2026-12-08** |
| 11 | FX10 replay rows; the first C′ learning version (0 K) | data-engineer, ml-researcher | 2-4 days | 2026-12-10 |
| 12 | Phase C: 1m/5m `<ARM>DP` once sr-v4 F3 holds per cell, with the measured brain latency charged | ops | on F3 | event-driven |
| 13 | xl-v1 exit heads on DP trades, once xl-v1 is amended and signed | exits-researcher | per xl-v1 | event-driven |

The CTO reports that SSH from the Mac timed out on the brain and the MT5 hosts at 09:40 UTC on 11-29. Steps 8-10 need
that fixed (SRE).

## 5. Validation (Stage 0, 0 K; every item must pass before the history read)

**Windows.**
- Labels: decisions **and horizon ends** in 2010-01-01..2017-12-31 23:59 UTC. A raising `WindowBreach` fires for any
  row at or after 2018-01-01 or before 2010-01-01.
- Tests: a fixture decided 2017-12-29 whose horizon ends 2018-01-02 raises, and so does a 2018 row.
- Encoder corpus: the §2.1 raising checks. A test plants a 2019 bar and a holdout bar, and both raise.
- Confirm, test_old and the holdout stay sealed.

**Purged, embargoed walk-forward.** sr-v4 §4 applies: expanding yearly folds, OOF 2014-17, purge on horizon end, and
the per-arm embargo. Added here:
- the fold encoder and PCA embargo of §2.1: max(window × tf + the longest hold, xl-v1's 2×H). For the 1d view that is
  64 daily bars, about 90 calendar days, plus the hold;
- v4 offsets cross-fitted on 5 inner day-block folds with the same purge.

**Leak suite.**
- Every sr-v4 §4 test, run on dp-v1 scores: label truncation invariance, feature shift ±1 bar, day-block shuffle with
  OOF AUC inside 0.5 ± 4·SE, a planted 1-bar look-ahead and a planted 0.52-AUC leak that must fail, and an oracle
  canary of +0.05 R that must be recovered.
- **Truncation at the decision**, for 500 random decisions per tf at 1m, 5m, 15m, 30m, 1h, 4h, 1d and 1w: all three
  views on bars truncated at the decision equal the full-store views bit for bit.
- **Truncation in trade (quant change 2):** for 500 random **in-trade** bar closes per native tf (1m, 5m, 15m), the
  native, 1h and 1d views on bars truncated at t equal the full-store views bit for bit. A 1h or 1d bar enters only at
  open + tf.
- **Trunk causality:** perturbing bars after position t leaves position t unchanged.
- **Encoder freshness:** the fold-2014 encoder's corpus holds no bar inside the fold embargo (raises).
- **Pretext canary:** a corpus with one planted test-year month is refused before the fit.

**Parity, Dukascopy against broker, on level, scale and rank** (the sr-v4 R2 bounds, per PC used):
- Data: bars from 2026-10-01, both brokers, UTC-aligned before windows are cut, features only.
- Bounds: rank ≥ 0.9; |mean difference| ≤ 0.1 broker sd; sd ratio in [0.8, 1.25].
- A failing PC is replaced by the next in the order, so the count is unchanged. A head passes parity only if every
  column passes. Otherwise it serves at the largest passing prefix, or intercept-only.
- The code-parity oracle (batch against serving, numpy against torch) runs on ≥ 2,000 decisions per arm tf on the Mac,
  and on aarch64 on the brain (C2).

**K booking (quant change 3).** Before booking, the evaluator records the output of `TrialRegistry.check_budget` from
**the brain registry**: quarter used, cap, and requested (2 + the xl-v1 cells).
- The local mirror is stale since 2026-11-07 and already shows 3,353 of 3,500. It is not the record.
- If the check raises, booking moves to 2027Q1. **The cap is never raised without the owner.**
- Then the two rows (`dp-v1:E1`, `dp-v1:S1`, rule_ref this file) are written before any OOF statistic.
- The R7 check is re-run on the brain. The count found on the local mirrors is 0.

## 6. History reading rule (written before any label; a seen screen, never evidence)

Gold 2010-17 replay is seen (H-101), so every result here is a screen. It is pooled over the 9 arms on OOF 2014-17,
with the stationary day-block bootstrap: 10,000 draws, mean block 5 days, seed 20261129.

| Head | Statistic (per candidate, r2 net R, template-0 units) | SCREEN-POSITIVE | HARMFUL (not gated on demo) |
|---|---|---|---|
| E1 | Δ_E = mean((keep_dp − keep_v4)·net), against the control. Pooled, with the RBR15 subset reported beside it | Δ_E ≥ +0.02 R with one-sided 95 % lower bound > 0; kept mean net > 0; gross skill ≥ 0; Δ_E ≥ 0 at 2× cost with the keep set fixed; ≥ 100 rows where the keep decisions disagree, over ≥ 30 days | Δ_E one-sided 95 % upper bound < 0 |
| S1 | Δ_S = mean((f/f̄ − 1)·net) over **all** candidates (take-all, independent of E1). Also reported: per-trade Sharpe of f·net against net | Δ_S ≥ +0.015 R with lower bound > 0, and the risk-adjusted ratio ≥ 1 in ≥ 3 of 4 OOF years | upper bound < 0 |

**Also required, every head:**
- seed stability: the SD of Δ over 5 cross-fit seeds is < 0.01 R;
- a ±10 % change in λ and in F_MIN moves Δ by less than half its value;
- **the GBT comparator (Q6, 0 K):**
  - LightGBM with the G-cw recipe, fixed and fit-only, sealed, given **the same charged inputs as its head**: the v4
    columns plus E1's 4 PCs, or S1's 4 PCs. Never all 24.
  - For demo gating: Δ_head ≥ Δ_GBT − 0.005 R.
  - For promotion (P6): point Δ_head ≥ Δ_GBT.
  - The training report gives the comparison. Per C4, it does not gate Phase A or B.

The training report gives, per arm and pooled: counts, n_eff, parity removals, the leak suite, the per-fold pretext
losses, OOF AUC/IC of ĝ, calibration-in-the-large and slope per year, keep share, Δ split into gross skill and cost
avoidance, score deciles, per-year Δ, the f distribution, realised-f rounding, and the CKA.

**Power of the history screen at charge A** (σ 1.2 R; OOF n_eff 2,527; MDE at 80 % power, one-sided α 0.05):
- E1: power 0.95 for S > 0 at a true +0.05 R;
- E1 paired Δ MDE 0.027 R, with a disagreement share of 0.2;
- S1 Δ MDE 0.021 R, with sd 0.42 R;
- C′ learning versions: OOF about 3,475, so the MDEs shrink by about 15 %.

**Confirm: none.** H-104 S0-3 governs, and the sr-v4 §7 sentence is struck by this PR's amendment
(`prereg-amendment-2026-11-29-sr-v4-confirm-untestable.md`). Any E1 or S1 confirm entry is recorded UNTESTABLE unless
D-1 grades more gold months.

## 7. Demo serving

**Arms (TS LOW-5).**
- Each served arm gets `<ARM>DP` (for example RBR15DP), with the arm's frozen rule body, **`role: learning`, and not a
  cohort member**. The learning loss cap (realised loss + open risk + this trade) then counts every fill.
- **The control and twin is `<ARM>V4`** (sr-v4), together with the arm's random control.
- The retired row stays retired, and its replay-only row records every candidate.

**DP + V4 on one candidate (TS MEDIUM-3).**
> Amended 2026-12-01: the first bullet below is withdrawn and replaced by "one candidate, one order" across the base
> row, DP and RL (`prereg-amendment-2026-12-01-family-one-order.md`).
- The combined open risk at the stops of `<ARM>DP` and `<ARM>V4` on one candidate stays within **one** arm's runaway
  room (`ARM_RUNAWAY_FRAC`). The second order is cut to fit, or refused.
- **On a netting host the second order is refused.** Netting hosts are refused, not deferred, so that one policy never
  modifies another's volume.
- **Exactly one stop-mover per ticket, asserted.** No H-80 runner trail and no xl-v1 X2 runs on a ticket that another
  policy owns.

**Fallback ladder.** Each level is logged as `fallback_level`:

| Missing or stale | Entry | Size | Exit |
|---|---|---|---|
| nothing | E1 | S1 | template 0 (xl-v1 per §2.4 once it is amended and signed: `M` if served on that arm, else template 0) |
| S1, or a non-finite f | E1 | f = 1 (logged) | as above |
| E1 or the encoder, or an artifact missing or sha-mismatched (C2: DP off) | **V4's own trade only; DP sends nothing** | — | — |
| V4 also missing | **refuse** (propensity 0) | — | — |

- An open trade keeps its stop in force. It never re-applies template 0's stop, because that could widen it.
- Exits are never gated.
- The evidence read scores dp-v1 v0 on **every** candidate, whatever was served.

**Entry explore, with propensity on every candidate.**
- `explore_u(candidate_id) < 0.10` sends a model-rejected candidate.
- Propensity is 1.0 for kept, 0.10 for explored, and 0 for fail-closed.
- **Explore never sends while the ladder has failed closed.**
- There is no size explore: the counterfactual size is exact from replay.
- Template explore exists only under xl-v1's scheme (§2.4), after it is amended and signed.
- Explore orders pass the RiskGate at f ≤ 1 and count toward every cap, halt, kill switch and the learning loss cap.
  They are excluded from edge reads.

**Learning versions (0 K, never evidence; sr-v3 ruling 4).**
- E1 and S1 are refitted weekly **on the brain under C1** on 2010-17 history plus resolved live rows (`LIVE_UPWEIGHT`).
  From step 11 they add FX10 rows at **C′**.
- The encoder is not refitted weekly.
- **The monthly encoder refit** (on goldbot-ops once it exists) adds graded months **only inside 2003-01..2005-12 or
  2010-01..2017-12, or decided on or after 2026-10-01.** 2018-01..2026-09 always raises (quant change 4). It serves
  only as a learning version, after PC parity.
- Pre-serve check, otherwise the parent stays:
  - fail-closed load;
  - sha verified on the brain;
  - parity on the last 500 vectors;
  - a deterministic artifact;
  - keep share within ±50 % relative of the parent's;
  - median f within ±0.15 of the parent's.

**Anytime-valid harm rollback.** Each is an empirical-Bernstein confidence sequence, α 0.05, on per-day sums of replay
labels:

| Test | d per forward candidate | Fires (upper bound < 0) → |
|---|---|---|
| H-child, per head version against its parent | E1: (keep_c − keep_p)·net; S1: (f_c/f̄_c,pred − f_p/f̄_p,pred)·net | rollback; quarantine |
| H-v0, per head against the control | E1: (keep_dp − keep_v4)·net; S1: (f/f̄_pred − 1)·net | that head goes to its fallback level |
| Label-free breaker | E1 keep share and S1 median f, over the trailing 50 candidates or 5 days | revert to the parent |

**Scope.**
- dp-v1 acts on the first unit of a new entry only: keep or drop, and `size_scale` ≤ 1.
- It never touches a cap, kill switch, pyramid add, stop or exit.
- **Learned fills are never edge evidence.**

## 8. What live evidence promotes a head

**Evidence object.** The frozen v0 of E1 and of S1, scored on forward replay candidates decided after Phase A. Fills
are used only for P4. **"Deployed" in ADR 0106 §3 means promoted** (C4): replacing a live model, any path to real money,
or an edge claim.

| # | Condition (all must hold, per head) |
|---|---|
| P1 | ≥ 30 days since activation. E1: ≥ 200 forward **RBR15** candidates, ≥ 100 where keep decisions disagree. S1: ≥ 500 forward candidates |
| P2 | An e-process for the head's paired d > 0 rejects under **e-BH at q 0.10 over one family, defined the same in both cards: {E1, S1} ∪ every registered xl-v1 cell, served or not (e = 1 if never read), m = 21** (Q7; the quant's #540 ruling). **E1's e-value is computed on RBR15 candidates only** (Q5) |
| P3 | Point estimates: E1 (RBR15) Δ ≥ +0.02 R per candidate, and kept − random control ≥ +0.05 R; S1 Δ ≥ +0.015 R |
| P4 | Fill check: mean(fill net − replay net) on DP fills has a 90 % CI holding 0, or > −0.05 R. Otherwise the reads are repeated on fills with IPW (amended 2026-12-01: read only on candidates the base did not send, P5 on the replayed standalone DP policy; `prereg-amendment-2026-12-01-family-one-order.md`) |
| P5 | ADR 0106 §2: the trades, sized at ≤ 1 % risk under the real-money limits, never breach the 2 % daily loss and stay under the 15 % drawdown |
| P6 | ADR 0106 §3: point Δ_head ≥ Δ_GBT on the same forward candidates, with the same inputs |

**Forward power, charge A** (anytime-valid, 80 %, α 0.05).
- Pooled n_eff per day is 2.4-3.0 for S1. For E1 on RBR15 it is about 1.0-1.7.

| Head and effect | n_eff needed | Session days |
|---|---|---|
| S1 Δ +0.03 R | 2,990 | about 1,000-1,250 |
| E1 (RBR15 only) paired Δ +0.05 R | 1,760 | about 1,000-1,800 |

- **No dp-v1 head is powered for promotion before 2028.** The independent-arms figures (B) are not ruled; for
  reference, S1 would take about 120-150 days under them.
- Serving on demo is unaffected. Promotion grants a demo strategy arm and an evidence version, **never real money**.

## 9. Kill rules and real money

| # | Trigger | Action |
|---|---|---|
| KD1 | H-child fires | that head rolls back to its parent; quarantine |
| KD2 | H-v0 fires for a head | that head goes to its fallback level. If it fires for E1, `<ARM>DP` sends nothing (V4 continues). A new head needs a new card (K +1) |
| KD3 | **Every DP fill counts** (kept, explore, fallback, any f), through the learning loss cap (`role: learning`, not a cohort member) and an anytime-valid CS on mean fill net R per trade: upper bound < 0, or cumulative ≤ −40 R per arm | `<ARM>DP` stops sending; shadow scoring continues; review |
| KD4 | Futility: 2027-06-30 with no head promoted, or an anytime upper bound below the P3 minimum with ≥ 2× the P1 counts | the head is retired in `hypotheses.md` |
| KD5 | Family: E1 and S1 both NULL or HARMFUL at §6 **and** KD4 for both | "frozen-SSL-embedding heads on the retired gold arms" is retired |
| KD6 | Operational: breaker trip, a missing or sha-mismatched artifact, a parity breach, a hook error | DP off and fall back to V4 (§7); refuse if V4 is also missing |

**Real money is excluded in code.**
- At **every decision**, the dp path requires `cfg.mode == "demo"`, `is_demo(...)` true and `real_money()` false.
- `deep_policy: true` is refused at load on any non-demo account.
- The RiskGate ignores `size_scale` unless both check-time tests hold.

## 9a. Code guarantees before serving (TS; each with a named test; trading-safety re-verifies before Phase B)

> Amended 2026-12-01: G3 is restated in `prereg-amendment-2026-12-01-family-one-order.md` (one order per candidate
> across base, DP and RL; one family runaway room; family netting refusal; one stop-mover per ticket).

| # | Guarantee | Test |
|---|---|---|
| G1 | `size_scale` is a separate `Intent` field, never `Intent.multiplier`. It is `isfinite`-checked, clamped to [F_MIN, 1], applied after `sizing.effective_risk` as `min(eff.target, eff.target × f)`, ignored unless `is_demo` and not `real_money()` at check time, and the realised f is logged | `test_size_scale_clamps_and_demo_only`: f = 1.5, NaN, +inf, −1, 0.1, a live account, and a min-lot arm (no-op) |
| G2 | `RiskGate.max_stop_distance(intent, st)`, without the ADR 0097 `free` exception, filters every template and every explore draw, and is re-checked on the gate's floored `gd.stop_distance`. Above d_cap: template 0, or no send | `test_stop_cap_no_free_exception_and_floor_recheck` |
| G3 | DP+V4 combined open risk per candidate stays within one arm's runaway room; the second order is refused on a netting host; one stop-mover per ticket is asserted | `test_dp_v4_candidate_bound_and_netting_refusal`, `test_single_stop_mover_per_ticket` |
| G4 | The demo, `is_demo` and `not real_money` checks run at every decision; `deep_policy: true` is refused at load off demo | `test_deep_policy_never_acts_off_demo` (a non-demo account never gates, samples, scales or sends a DP arm; WARN raised) |
| G5 | Every ladder level is logged as `fallback_level`; the refuse level sends nothing; explore never sends while the ladder has failed closed; a missing or sha-mismatched artifact turns DP off without blocking the engine | `test_dp_fallback_ladder_and_fail_closed_explore`, `test_dp_artifact_missing_engine_continues` |
| G6 | Every DP order carries SL/TP in the request, and its client id is persisted before the send (as `cost_probe._place`) | `test_dp_order_has_sltp_and_persisted_client_id` |
| G7 | `<ARM>DP` is `role: learning` and not a cohort member, so the learning loss cap counts every fill | `test_dp_arms_learning_not_cohort` |
| G8 | DP trades use template 0 only until xl-v1 is amended and signed for DP | `test_dp_template0_until_xl_signed` |

## 10. K and integrity

| Item | K |
|---|---|
| Encoder v2 fits (per fold and served), PCA, CKA, parity, leak suite, capacity arithmetic | 0 (outcome-free or label-blind) |
| **E1 v0** (pooled; promotion read on RBR15, Q5) | **+1** |
| **S1 v0** (pooled) | **+1** |
| GBT comparators inside the E1 and S1 reads | 0 (Q6) |
| Exit heads | xl-v1's K |
| Learning versions, harm sequences, rollbacks | 0 (sr-v3 ruling 4) |
| Forward promotion read | 0 more |
| Confirm | none (UNTESTABLE; amendment) |
| Any human choice after seeing a dp-v1 outcome | +1 each |

- **Total: K 2**, booked in 2026Q4 if the brain registry's `check_budget` passes, otherwise in 2027Q1 (§5). The cap is
  never raised without the owner.
- **Not a re-test.**
  - **H-101:** dp-v1 adds a new information block (a multi-instrument, multi-scale outcome-free representation), the
    offset objective, and capacity at pooled n_eff.
  - **H-104:** dp-v1 never trains the encoder on labels, judges arm candidates rather than dense bars, and claims no
    confirm power.

## 11. Frozen constants (a change is a new `SPEC_VERSION` and new K)

| Constant | Value |
|---|---|
| `SPEC_VERSION` | `dp-v1`; encoder `seq1-emb-v2` |
| `ARMS` | the sr-v4 nine, native tf; E1 promotion read on RBR15 only |
| `LEARN` | 2010-01-01 ≤ decision and horizon end < 2018-01-01 |
| `CORPUS_WINDOWS` | 2003-01..2005-12 and 2010-01..2017-12; later additions only on or after 2026-10-01; test_old, 2006-01 and 2018-01..2026-09 always raise |
| `CORPUS_MEMBERS` | XAUUSD + FX10 (A or A-consistent months, all encoder tfs); XAUEUR, XAGUSD, indices, energy (B, 1d/1w only) |
| `PRETEXT` | next bar only, at the window's own tf (close move and range) |
| `ENC_TFS` | 1m, 5m, 15m, 30m, 1h, 4h, 1d (1w → 1d); no 2h |
| `VIEWS` | native, 1h, 1d; 8 dims each → 24 |
| `ENC_TRUNK` | seq1-v1: window 64, hidden 40, kernel 3, dilations 1..32, dropout 0.1, wd 1e-4, lr 1e-3, batch 512, patience 3, max 30 epochs. Validation: the latest `val_share` of corpus windows by decision time (row share), 1-day gap, windows starting after the last fit decision (changed from seq1-emb-v1's calendar span before any recorded fit, because of the 2006-09 hole; 0 K text amendment 2026-11-29, quant ruling 2 on #556). Each fold's `summary.json` reports the validation date range and the count per tf |
| `FOLD_EMBARGO` | max(window × tf + the arm's longest hold, xl-v1's 2×H) |
| `CORPUS_N` | 2,000,000 windows per fit, equal per (instrument, tf) cell, seed 20261129 |
| `ENC_SEEDS` | seq1-v1's five; served = the first |
| `CKA_MIN` | 0.85 |
| `CHARGE` | **A, ρ = the Σu-weighted D-12-xt binding floored at 0.25 (0.268); fold 2010-13 n_eff 2,387; 5 columns including the intercept; learning versions with FX10 at C′ (ρ_inst 0.7) until U2 measures ρ_inst** |
| `COLS_E1` | intercept, PC1, side·PC1, PC2, side·PC2 (C′: + PC3, side·PC3) |
| `COLS_S1` | intercept, PC1..PC4 (C′: + PC5, PC6); label residual from the cross-fitted v4 offset, in template-0 R |
| `LAMBDA_ROWS`, `RILEY_PER_PARAM` | 540, 430 |
| `KEEP_RULE` | ĝ_v4 + b + γᵀu − cost(x) > 0 |
| `F_MIN`, `SIGMA_REF_Q` | 0.25, 0.25; a separate `size_scale`, never `Intent.multiplier` |
| `EXPLORE_P` | 0.10 (entry). No template explore of its own (xl-v1's scheme) |
| `ALPHA_HARM`, `Q_EBH`, `EBH_FAMILY` | 0.05, 0.10, {E1, S1} ∪ every registered xl-v1 cell; m = 21 |
| `MIN_DELTA_E`, `MIN_DELTA_S`, `GBT_TOL` | 0.02 R, 0.015 R, 0.005 R |
| `KD3_FLOOR_R` | −40 R per arm |
| `DISK_FLOOR_GIB`, `FIT_THREADS` | 15, 8 |
| `BOOT`, `MEAN_BLOCK_DAYS`, `SEED` | 10,000, 5, 20261129 |
| `FUTILITY_DATE` | 2027-06-30 |

## 12. Rulings record

**Quant (comment 7254004519, CHANGES; applied).**
- Q1: exempt, on six conditions (§3).
- Q2: charge A at ρ 0.268, n_eff 2,387, 5 columns; ρ_arm declined; FX10 learning versions at C′.
- Q3: approved.
- Q4: full allowance per head, with no cross-head training; S1's residual from v4.
- Q5: R11 binds E1 below 1h, so E1 serves all 9 as learning class, but its promotion read covers RBR15 only.
- Q6: 0 K; same charged inputs.
- Q7: one family; m = 21.
- Q8: the sr-v4 amendment in this PR.
- Q9: test_old out; learn_old 2003-05 in.
- Q10: the cap counts the composite policy's distinct inputs per trade.
- Changes 1-8 are applied in §§2-11 and in the H-109 row.

**Trading-safety (comment 7253957108, CHANGES; applied).**
- HIGH-1 is in §2.4 and G2.
- HIGH-2 is in §2.3 and G1.
- MEDIUM-3 is in §7 and G3.
- MEDIUM-4 is in §2.4 and G8.
- LOW-5 is in §7, KD3 and G7.
- LOW-6 is noted in §7.
- Re-verification of G1-G8 is pending, and Phase B waits for it.

**CTO (comment 7254022843, ADR 0113 on #543; signed with conditions; applied).**
- C1 and the recurring work are in §4.
- C2 (the brain PRC) is §4 and step 8.
- C3 is in §4.
- C4 ("deployed" = promoted) is in §6 and §8.
- C5 (no 2h) is in §1 and §11.

**CFO:** no spend. **Owner-only:** none taken. The only owner step is the permission to run the approved disk cleanup
(C3). Real money, sizing limits and live unlock are untouched.

## 13. Literature (separating replicated from single-paper)

| Claim | Source | Sample, instrument, costs | Status |
|---|---|---|---|
| Pooled deep models across many assets beat asset-specific ones, and the learned features transfer to assets not in training | Sirignano, J. & Cont, R. (2019). Universal features of price formation in financial markets: perspectives from deep learning. *Quantitative Finance* 19(9), 1449-1459. https://arxiv.org/abs/1803.06917 | NASDAQ order books, about 1,000 stocks, 2014-2017 *(sample from memory, unverified)*; direction accuracy, **not net of costs** | single paper (venue verified) |
| Volatility is forecastable from its own recent history | Corsi, F. (2009). *J. Financial Econometrics* 7(2) *(unverified this session)* | many assets; a forecast, no P&L | replicated widely |
| Scaling exposure by inverse volatility raises Sharpe | Moreira, A. & Muir, T. (2017). *J. Finance* 72(4) *(unverified this session)* | US equity factors, monthly, 1926-2015 | single paper, contested |
| ... but not reliably out of sample | Cederburg, S., O'Doherty, M., Wang, F., Yan, X. (2020). *J. Financial Economics* 138(1), 95-117. https://econpapers.repec.org/RePEc:eee:jfinec:v:138:y:2020:i:1:p:95-117 | 103 equity strategies; real-time versions mostly underperform | single paper (verified) |
| Volatility targeting lowers tail risk across asset classes | Harvey, C. et al. (2018). *J. Portfolio Management* 45(1) *(unverified this session)* | 60+ assets incl. commodities, 1926-2017 | single paper |
| A linear probe on a frozen pretrained encoder can beat fine-tuning out of distribution | Kumar, A. et al. (2022). *ICLR 2022* *(unverified this session)* | vision and NLP; not finance | a design argument only |
| Purging, embargo and average uniqueness | López de Prado, M. (2018). *Advances in Financial Machine Learning*, ch. 4 and 7 | method | standard |
| Anytime-valid sequences, e-BH | Howard et al. (2021) *Ann. Statist.* 49(2); Waudby-Smith & Ramdas (2024) *JRSS-B* 86(1); Wang & Ramdas (2022) *JRSS-B* 84(3) *(unverified this session)* | method | standard |

None of these is evidence for gold.

## 14. Known failed in this area (do not re-test)

| Item | Result |
|---|---|
| H-101 zoo-v1 on these arms | NULL, K 8 |
| H-104 SEQ-1 label head, zoo-v2, RL-X1, agg-v1, CAS-1/2 on gold | UNTESTABLE (S0-3), K 0. dp-v1 refits none of them |
| sr-v3 gold dense bodies, 15m-4h | intercept-only, keep 0 |
| sr-v2 live-only per-arm logit | rows insufficient |
| F1A and RB1H filters | dropped at 0 K |
| H-62 meta-labeller; specialists' LightGBM retrain | retired 2026-11-13 |
| R-15; H-99 RB1H/RB4H take-all | net −0.297 / −0.159 / −0.162 R |
| sr-v4 confirm route | not powered (H-104 S0-3); the amendment in this PR |
| dp-v1 encoder route (`seq1-emb-v2`, `seq1-emb-v3`) | Stage-0 FAIL, K 0, route CLOSED 2026-12-05 (v2 CKA 0.690; v3 CKA 0.648); see the kill note in `prereg-amendment-2026-12-02-dp-v1-encoder-v3.md` |

## 15. What I would stop doing

- Stop fitting label-facing deep networks on gold. Five columns per head is the honest budget.
- Stop counting pooled gold arms as independent: on one path they are duplicates for slopes.
- Stop expecting entry filters on these arms to carry the money. Size and exits are where the information is.

## Erratum 2026-12-01 (0 K, label-blind, written before any dp-v1 K row is booked)

This erratum comes from the quant review of the H1 heads trainer (`goldbot/research/dp_v1_train.py`). It was written
from timestamp counts only. No dp-v1 label, fit or OOF statistic exists, and no K row is booked.

**F1c, capacity per fold (ruled by the quant-reviewer 2026-12-01, 0 K, label-blind, before any K).**
- Each fold f (OOF 2014-2017 and v0), and every later learning version, fits each head with c_f = min(5, floor((1 − 430/n)(n + 540)/430)) columns including the intercept. n is the pooled charge-A n_eff (ρ 0.268) of that fold's realised training design: the 8 arms, after the r11 tier, unquoted and full-view drops.
- The columns are the first c_f of the frozen order:
  - E1: intercept, PC1, side·PC1, PC2, side·PC2;
  - S1: intercept, PC1, PC2, PC3, PC4.
- c_f < 1 refuses the fold (`CapacityRefused`).
- The count is recomputed from the design at fit time and again at rebuild. The label-free capacity record below is the expected value.
- On the pinned build that gives E1 and S1 c = 1 / 2 / 3 / 3 / 5 for 2014 / 2015 / 2016 / 2017 / v0. A 1-column E1 is ĝ_v4 + b. A 1-column S1 is constant, so f ≡ 1.
- This rule is part of spec dp-v1. It is not a new version and it costs 0 K.
- C′ learning versions use the same rule capped at 7.

**Reading rule, stricter only (§6):**
- (i) E1 SCREEN-POSITIVE also needs the point Δ_E > 0 on the pooled OOF folds with c_f ≥ 2. S1 SCREEN-POSITIVE also needs the point Δ_S > 0 on those folds.
- (ii) In S1's "risk-adjusted ratio ≥ 1 in ≥ 3 of 4 OOF years", a fold where S1 has c_f = 1 counts as not met.
- (iii) The GBT comparator of each fold gets the same charged inputs as its head in that fold: the v4 columns plus the head's first c_f − 1 PC columns.
- (iv) The training report gives c_f, Δ_E and Δ_S per fold.
- (v) The capacity record adds the pooled OOF test-row n_eff and the §6 MDEs restated at it. A NULL whose 95 % upper bound is above MIN_DELTA is recorded "NULL (underpowered)".

**F2, cross-fit seeds.** Cross-fit seed s ∈ {0..4}: the training session days are cut into 20 contiguous runs, and
run r goes to inner block π_s(r) mod 5, where π_s is drawn with seed 20261129 + s. s = 0 is the 5 contiguous blocks.
The same purge applies. §6 reads s = 0, and stability is the SD over s = 0..4. These are robustness refits: 0 K,
never recorded as artifacts.

**F3, views.** E1 and S1 reads (§6 and §8) are on candidates with full views. Candidates without them are DP fallback
(V4 only), counted per arm and year, and reported with V4's keep share and net on them.

**F5, §2.3.** The residual is clip(gross) − ĝ_v4,cf, ±10 R, in the offset's units.

**F6, record.**
- The §11 constants are module constants of `dp_v1_train` (`FROZEN`). `build` refuses any other value, so no
  `research.deep_policy_v1` settings block exists.
- The arm set is sr-v4's 8 `ARMS`: Z1P was dropped at 0 K by sr-v4 rev 6.
- n_eff restated: the §0 / §3 figures (4,914 on 2010-17, 2,387 on fold 2010-13) were computed on the 9 arms before
  the r11 tier drop and the full-view drop. The realised figures are below.

**Capacity record (label-free; `scripts/research/dp_v1_train.py capacity`, 2026-12-01).** Each fold's pooled training
design for the 8 arms is built from timestamps, session day and the full-view mask, at ρ 0.268:

| Rows read | Drops | n_eff 2014 / 2015 / 2016 / 2017 / v0 | floor(Riley) 2014 / 2015 / 2016 / 2017 / v0 |
|---|---|---|---|
| the pinned rows build (`hr-rows-1130/cache_native_1129.parquet`, sha256 f025cff1…) | r11 C/F/P tiers, unquoted, full views | 759.5 / 1,037.8 / 1,388.4 / 1,712.8 / 2,181.5 | 1 / 2 / 3 / 3 / 5 |
| `hr-counts-1129/learn/rows_learn.parquet` (sha256 920ec4f8…) | r11 C/F/P tiers, full views | 1,026.5 / 1,373.4 / 1,839.5 / 2,289.1 / 2,935.3 | 2 / 3 / 4 / 5 / 6 |
| the same | full views only (no tier drop) | 2,176.0 / 2,767.7 / 3,377.0 / 3,982.8 / 4,615.8 | 5 / 6 / 7 / 9 / 10 |

The quant's estimate (n_eff about 2,150 on fold 2014) matches the last row. The r11 tier drop, which sr-v4's rows apply
and so the heads inherit, removes 40-45 % of the rows. The first row is the realised design: on the pinned build,
RBR15 has 50,418 learn rows against 13,602 in the 11-29 counts file, and its concurrency raises m̄.

**Capacity record per fold, pinned build (`scripts/research/dp_v1_train.py capacity`, 2026-12-01; the expected
c_f, recomputed at fit and at rebuild):**

| Fold | Training rows | n_eff | Riley | c_f (E1 and S1) |
|---|---|---|---|---|
| 2014 | 33,750 | 759.5 | 1.311 | 1 |
| 2015 | 45,269 | 1,037.8 | 2.149 | 2 |
| 2016 | 59,688 | 1,388.4 | 3.096 | 3 |
| 2017 | 73,664 | 1,712.8 | 3.924 | 3 |
| v0 | 91,513 | 2,181.5 | 5.081 | 5 |

Reading rule (v) on the same build:
- The pooled OOF test rows (2014-2017, full views) number 57,763, with n_eff 1,426.9.
- The §6 MDEs restated at that n_eff (80 % power, one-sided α 0.05; σ 1.2 R, disagreement share 0.2, S1 sd 0.42 R):
  - E1 paired Δ: 0.035 R, against MIN_DELTA_E 0.02;
  - S1 Δ: 0.028 R, against MIN_DELTA_S 0.015.

Both MDEs are above their MIN_DELTA. So a NULL at these sizes will usually be "NULL (underpowered)" under rule (v).

Quant-reviewer: SIGNED 2026-12-01, principal quantitative researcher (methodology review), on 2cc56ab5 (erratum) and fc47ac4a (code). F1c per-fold capacity c_f = min(5, floor(Riley(n_eff))) and reading rules (i)-(v) ruled label-blind before any K is booked; no dp-v1 label, fit or OOF statistic has been seen. F2-F7 closers verified (5de9f238). Remaining pre-K conditions: the rows-manifest note on the RBR15 rule-body change, and the sr-v4 RBR15 c ruling landed and pinned.

## References

The in-house references are:
- ADR 0073, ADR 0085, ADR 0097, ADR 0098, ADR 0106, ADR 0109, ADR 0111 and ADR 0113 (#543);
- the sr-v3 and sr-v4 cards, and this PR's sr-v4 amendment;
- H-104 (PR #521, §13);
- U2 (PR #523);
- xl-v1 (PR #540);
- `docs/data/sufficiency.md`;
- PR #535;
- `goldbot/research/seq1.py` and `seq1_embed.py`;
- the handoff `2026-11-28-seq1-embed-first-fit.md`.

External references are in §13.

## Erratum 2026-12-02 (pointer only; 0 K, label-blind)

`seq1-emb-v2` failed §2.1 at Stage 0 (5-seed mean CKA 0.690 against CKA_MIN 0.85). It is terminal and recorded K 0.
The refit is spec `dp-v1.1`, encoder `seq1-emb-v3`, under
`prereg-amendment-2026-12-02-dp-v1-encoder-v3.md`, which governs where it differs from this card. Nothing above is
edited.
