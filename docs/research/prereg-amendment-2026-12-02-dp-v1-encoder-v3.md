# Amendment: dp-v1 encoder refit, spec `dp-v1.1`, encoder `seq1-emb-v3` (H-109)

Amends `prereg-2026-11-29-deep-policy.md` §2, §2.1, §5, §10, §11 and §14, and the H-109 row. It merges the quant
ruling of 2026-12-02 (A1-A5) and the research director's ruling of 2026-12-02. The two agree. Where they differ, this
text takes the stricter.

**Status when written:** label-blind. No dp-v1 label, head fit or OOF statistic exists. No dp-v1 K row is booked:
`summary.json` records `labels_read 0` and `k_booked 0`, and the 2026-12-01 erratum records that no K row was booked.
The only thing seen is the outcome-free encoder's stability and its pretext loss. Neither is a trading outcome.

Signed text in the card is not edited. The card gets one pointer line at its end.

## 1. What failed (Stage 0, label-blind)

`seq1-emb-v2`, the v0 fold (full corpus 2003-05 + 2010-17, five seeds, 24-dim code), failed card §2.1. Its pass bar is
5-seed mean linear CKA ≥ CKA_MIN 0.85.

| Measure (frozen 20k v0 view sample) | Value | Bar |
|---|---|---|
| 5-seed mean linear CKA, 24 dims | **0.690** (pairwise 0.651-0.722) | ≥ 0.85 |
| CKA per view: native / 1h / 1d | 0.587 / 0.641 / 0.725 | none (diagnostic) |
| PC1 canonical correlation, mean over the 10 pairs | 0.85 | none (diagnostic) |
| PC1-2 span, mean canonical correlation | mean 0.82 (min 0.79) | none (diagnostic) |
| PC1-4 span, mean canonical correlation | mean 0.80 (min 0.71; worst pair, smallest canonical correlation 0.63) | none (diagnostic) |
| Seed 1's PC1-4 regressed on another seed's full 24-dim code | R² 0.58-0.78 | none (diagnostic) |
| Validation pretext loss per seed | 0.8889-0.8894 | none in v2 |
| Constant baselines on validation: fit_mean / trailing_range | 1.0046 / 1.1052 | none in v2 |

Evidence (local, never published, sha256):
- `~/tmp/seq1-emb-v2/fold-v0/summary.json` (d4a395f5…): the `cka` block, the losses and the baselines;
- `~/tmp/dp-v1-approve-1202/subspace_stability.json` (8b5b2a05…): the per-view, PC-span and R² diagnostics;
- `~/tmp/dp-v1-approve-1202/views_v0_20k.npy` (c9f3de86…, shape 20000 × 3 × 12 × 64, float32). This is the frozen
  view sample: `views[:20_000]` of the v0 `pca_views` 100k draw.

**Reading (ML researcher, not a verdict).** The encoder learns the pretext. Its validation loss is about 11 % below
the best constant, and the five seeds agree to within 0.0005. What fails is identifiability. Seeds converge to the
same loss but to different rotations and mixtures of a code wider than the signal. The top one or two directions are
nearly shared (PC1 canonical correlation 0.85). Directions 3 and 4 are not shared (worst pair 0.63). The heads read
exactly those directions: S1 uses PC1-4 and E1's C′ version adds PC3. A head fit on seed 1's PC3 would be fitting a
quantity that seed 2 would not reproduce. That is why v2 cannot be used, whatever its loss.

## 2. Rulings applied

**A1. Stage-0 gate (§5).** Card §5 gains this item:

> Encoder stability: the served encoder's 5-seed mean linear CKA ≥ CKA_MIN (§2.1), and every stability bar of the
> encoder version's own card.

For `seq1-emb-v3`, "every stability bar of its own card" means all of legs (a)-(f) in §4 below.

**A2. `seq1-emb-v2` is FAILED (Stage 0), and that status is terminal.**
- It has no learning-only status.
- Its artifacts are never used for heads, for §6, as a comparator, on demo, or for re-certification. That covers its
  five v0 seeds, the fold-2014..2017 encoders and every `pca.json`.
- H-109 records it as "**Stage-0 FAIL (encoder stability), K 0**". The hypotheses.md row is updated at signing (§8).

**A3. Diagnostic only.** A post-failure diagnostic of v2 is allowed but never makes a verdict. Its scope is three
measures: decoder row-space against null-space CKA, PC1-4 principal-angle overlap, and matched PC1/PC2 |corr|.
- Its output can be cited as a reason. It cannot change any bar in this amendment.
- It cannot select v3's design, seed or dimension. The design below is fixed now, before the diagnostic.

**A4. The refit is a new version, and K is booked once.**
- Spec `dp-v1.1` books **K 2 (E1, S1) in place of dp-v1's K 2, not on top of it**. dp-v1's K 2 was never booked,
  so it is withdrawn and never booked.
- Encoder fits, PCA, CKA, the stability legs and the information leg are 0 K, because they are outcome-free.
- There is **at most one primary design**: the one in §3. After any failure the line stops at Stage 0. There is no
  second design.
- **No seed or variant is selected by loss.** The served seed is the pre-named first seed, 20261126.
- **PCs ≤ 6** in every head, learning version and comparator.
- Every other constant carries over unchanged (§3).
- Fold encoders get **3 seeds each** (20261126, 20261127, 20261128; the first is served). Each fold is gated on its
  own (§4).

**A5. The run gate in code (before the fit, 0 K).**
- CKA_MIN and every bar in §4 become frozen module constants. The trainer refuses any other value, and no settings
  block exists for them.
- Stability is computed **before** `pca.json` is written. If any leg fails, the trainer writes only
  `stability-failed.json` (every leg's value and bar, seeds, artifact shas, sample sha) and exits non-zero. It writes
  no `pca.json` and no served artifact pointer.
- `dp_v1_train.load_fold` refuses (`EncoderRefused`) any encoder that has no passing stability record. The record
  must match the encoder's artifact sha, its spec id `seq1-emb-v3`, the sample sha and the frozen bars.
- Named tests: `test_stability_gate_writes_failed_only`, `test_load_fold_refuses_without_stability`,
  `test_stability_constants_frozen`, `test_stability_sample_reproduces_frozen_sha` (the regenerated v0 draw's first 20k hashes to `STAB_SAMPLE_V0`; a mismatch refuses the fit), `test_information_leg_gates_every_seed` (a fixture where only a non-served seed exceeds the bar fails the gate and writes `stability-failed.json`).
- Code obligation, so that leg (e) can be computed: the `pca_views` sample carries a per-row instrument tag. The tag
  is label-free and is written with the sample. A test checks that it matches the instrument-major cut order of
  `build_corpus`.

## 3. Design: spec `dp-v1.1`, encoder `seq1-emb-v3`

**The only change: DIM 8 → 2 per view, 6 dims in all** (`z = [z_native, z_1h, z_1d] ∈ R^6`).

Unchanged:
- the corpus (members, tiers file sha ff653ea7…, windows);
- `CORPUS_N` 2,000,000, seed 20261129;
- the five seeds at v0 (folds per A4), the first served;
- the seq1-v1 trunk and every `ENC_TRUNK` value, including the validation split;
- the next-bar pretext;
- `FOLD_EMBARGO`;
- the raising checks, including any bar in test_old, 2006-01 or 2018-01..2026-09 raising, always.

The label-free PCA is fit on the 6-dim code. The heads keep their frozen column orders on it:
- **E1** reads PC1-2: intercept, PC1, side·PC1, PC2, side·PC2. Its C′ version adds PC3 and side·PC3.
- **S1** reads PC1-4: intercept, PC1..PC4. Its C′ version adds PC5 and PC6.
- The F1c capacity rule (c_f = min(5, floor(Riley))) and reading rules (i)-(v) of the 2026-12-01 erratum carry over
  unchanged.

**Why a narrower bottleneck, and not another fix (economic and statistical reason).** v2's own diagnostics show that
the shared part of the code is about two directions per decision, not 24. A 2-dim bottleneck per view forces each
seed onto its dominant directions, which are the ones that agree across seeds, instead of leaving it free to rotate
weak directions.
- What it adds: an identifiable, outcome-free summary of multi-scale price state that is the same object on every
  refit. E1 and S1 need this before any label can mean anything.
- What it costs: pretext information. The information leg in §4 measures that loss before anything else runs.

**No fallback.** None of these is admitted, now or after a failure:
- a consensus or Procrustes-aligned code across seeds;
- a gold-only corpus, or any other instrument subset;
- a new pretext;
- another DIM, or a different DIM per view;
- a dropped, replaced or re-weighted view;
- any change to the trunk, `ENC_TRUNK`, epochs or training schedule;
- more seeds, or other seeds;
- seed selection;
- a different or re-drawn stability sample;
- any change to a bar in §4 or §5.

## 4. Gate (Stage 0, 0 K): every leg is required, on every seed set

**Sample.**
- v0 is gated on the frozen 20k v0 view sample (sha256 c9f3de86…). The five v3 seeds each encode it, and each seed
  fits its own label-free PCA on its own codes.
- Each fold f is gated on `views[:20_000]` of fold f's own `pca_views` 100k draw. It draws only windows before that
  fold's cutoff, so no fold sees a later window, even label-free. Its sha256 is recorded before the fold's fit.

**Legs.** Pairs are the 10 seed pairs at v0 and the 3 pairs per fold.

| Leg | Statistic | Bar | Source |
|---|---|---|---|
| (a) | mean linear CKA of the 6-dim code over all pairs | ≥ 0.85 | director, A1 |
| (b) | minimum pairwise linear CKA | ≥ 0.80 | director |
| (c1) | mean over pairs of the mean canonical correlation between own-seed PC1-4 spans | ≥ 0.85 | director |
| (c2) | the same for PC1-2 spans | ≥ 0.85 | director |
| (d) | index-matched |corr(PC_k seed i, PC_k seed j)| for k = 1 and k = 2, in **every** pair | ≥ 0.90 | quant A3, director |
| (e) | mean linear CKA over all pairs on the gold-only rows of the sample (XAUUSD by the instrument tag) | ≥ 0.85 | director |
| (f) | mean linear CKA over all pairs on the stride sample `views[::5]` of the same 100k `pca_views` draw (v0 and every fold) | ≥ 0.85 | quant-reviewer sign-off 2026-12-02 (stricter only) |
| (g) information | v0: **every** seed's `loss_in_sample_validation` ≤ 0.894 **and** < `baselines_validation.trailing_range`. Folds: **every** fold seed's `loss_in_sample_validation` ≤ 0.890 × that fold's `baselines_validation.fit_mean` **and** < that fold's `baselines_validation.trailing_range`. Per-seed losses are each seed's artifact `val_loss`. `summary.json`'s scalar `loss_in_sample_validation` is the served seed only (`arts[0]`), so the v3 trainer writes `loss_in_sample_validation_per_seed` (one entry per seed, in `seeds` order) and the gate reads every entry. `baselines_validation` is one per fold, because all seeds share the fold's validation split; `loss_out_of_fold` is reported and never gates | as stated | director (v0); fold ratio 0.890 ≈ 0.894 / 1.0046 (0.88991, rounded to the v0 bar's three decimals), the v0 bar as a ratio to v0's fit_mean, quant-reviewer sign-off 2026-12-02 |

**Why leg (f) is added.** `build_corpus` cuts the view sample instrument-major in the order XAUUSD, AUDJPY, AUDUSD,
…. Recomputed from the v0 quotas (stride 20), `views[:20_000]` is about 8.9k XAUUSD rows, about 9.0k AUDJPY and about
2.1k AUDUSD rows. It holds no other FX pair.
- Legs (a)-(e) on that sample therefore test stability on gold and two pairs, not on the corpus.
- Leg (f) closes that gap at no cost. It can only make the gate stricter.
- Ruled binding by the quant-reviewer at sign-off. Before any v3 fit, the 100k draw is regenerated by `build_corpus` and its `views[:20_000]` must hash to c9f3de86b216e4329b1ba48505772b7ca8235964d1a381415121f06f94e797ad, or the trainer refuses. The sha256 of `views[::5]` is then recorded, for v0 and for each fold, before that fit.
- The frozen sample stays the primary one, because v2's 0.690 was measured on it.
- The gold-only subset in (e) is about 8.9k rows. That is enough for a CKA estimate; v2's pairwise spread on 20k was
  0.07.

**Notes.**
- At v0, leg (g)'s trailing_range clause (1.1052) does not bind once ≤ 0.894 holds. It is kept as the director wrote
  it. At the folds the absolute 0.894 does not apply. The binding bars are `VAL_RATIO_MAX_FOLD` (0.890 × the fold's `baselines_validation.fit_mean`) and the fold's `baselines_validation.trailing_range`. The ratio bar is the stricter of the two at every v2 fold.
- The validation loss is reported for every seed and is never used to choose one. For scale (diagnostic, v2): fold ratios 0.871-0.882, v0 0.885.

**Staging (binding).**
1. The five v0 seeds are fitted and gated first.
2. A fold encoder is fitted only after v0 passes every leg.
3. Folds 2014, 2015, 2016 and 2017 then fit 3 seeds each, and each fold is gated on the same legs on its own sample.
4. Head fits, §5's remaining items and K booking happen only after all five gates pass.

**Kill rule (written before any v3 fit).** If any leg fails at v0 or at any fold, **the dp-v1 encoder route closes**.
- A written null records every leg's value. It is filed as H-109 "Stage-0 FAIL (seq1-emb-v3 encoder stability or
  information), K 0".
- The route is not re-run, widened (no more dims, seeds or data) or renamed.
- No fallback in §3 follows.
- Only new evidence from outside this line can reopen a deep encoder for these heads, through a new pre-registration.
  A v2 or v3 diagnostic is not new evidence.
- Dates: the v0 gate is read by 2026-12-04 23:59 UTC and the fold gates by 2026-12-05 23:59 UTC. A gate not read by its date is reported to the program-director within 24 h with the cause and a new date. A missed date is never a pass.

**K stop.** The brain registry's `TrialRegistry.check_budget` runs before the fit. If it, or the quant-reviewer,
finds that the refit costs K +2 on top of dp-v1, rather than K 2 in total, **dp-v1 stops**. It does not book 4. The
cap is never raised without the owner.

## 5. Constants (card §11, superseded for dp-v1.1 only)

| Constant | Value |
|---|---|
| `SPEC_VERSION` | `dp-v1.1`; encoder `seq1-emb-v3` |
| `VIEWS` | native, 1h, 1d; **2 dims each → 6** |
| `N_PCS_MAX` | 6 |
| `ENC_SEEDS` | seq1-v1's five at v0, served = the first (20261126); folds: the first three, served = the first |
| `CKA_MIN` | 0.85 (legs a, e and f) |
| `CKA_PAIR_MIN` | 0.80 |
| `CANCORR_MIN` | 0.85 (PC1-4 and PC1-2 spans) |
| `PC_CORR_MIN` | 0.90 (PC1, PC2, every pair) |
| `VAL_LOSS_MAX_V0` | 0.894 per seed (`loss_in_sample_validation`), and < `baselines_validation.trailing_range` |
| `VAL_RATIO_MAX_FOLD` | 0.890 per fold seed (`loss_in_sample_validation` / the fold's `baselines_validation.fit_mean`), and < the fold's `baselines_validation.trailing_range` |
| `STAB_SAMPLE_V0` | `views_v0_20k.npy`, sha256 c9f3de86b216e4329b1ba48505772b7ca8235964d1a381415121f06f94e797ad |
| `STAB_SAMPLE_FOLD` | `views[:20_000]` of the fold's own `pca_views` 100k draw, sha recorded before the fit |
| `STAB_SAMPLE_STRIDE` | `views[::5]` of the same 100k draw (v0 and each fold); sha recorded before the fit; v0 draw verified against `STAB_SAMPLE_V0` |
| all others | as card §11 and the 2026-12-01 erratum |

## 6. K and multiple testing (card §10 for dp-v1.1)

| Item | K |
|---|---|
| `seq1-emb-v2` (Stage-0 FAIL) and its diagnostic | 0 |
| `seq1-emb-v3` fits (5 at v0 + 3 × 4 folds), PCA, stability legs, information leg | 0 (outcome-free) |
| E1 v0, S1 v0 of `dp-v1.1` | +1, +1 |
| dp-v1's E1 and S1 | withdrawn, never booked |
| Exit heads | xl-v1's K (see §8: xl-v1 must re-point its encoder first) |

- **Total for H-109: K 2.** This is unchanged from the card. It is booked only if every gate in §4 passes and the
  brain `check_budget` passes.
- The card's "+1 for any human choice after seeing a dp-v1 outcome" is not triggered. The choice here followed an
  outcome-free stability failure, was ruled by both signers before any label, and is a single pre-named design.
- Quant-reviewer ruling 2026-12-02 (sign-off): K 2 in place, the "human choice" clause is not triggered. The K stop in §4 still applies if the brain `check_budget` finds otherwise.

## 7. Cost, compute and expected value

- **Compute:** about 28 h on 8 threads if every gate is reached, re-derived from v2's wall times. v0 with five seeds took 25,351 s (7.0 h). The four fold fits at one seed took 26,831 s (7.5 h; fit time alone 24,270 s), so three seeds per fold is about 21 h. The earlier 14.5 h was the one-seed-per-fold figure. If v0 fails, the line stops at about 7 h. The narrower bottleneck leaves the cost per epoch unchanged; the number of epochs may differ.
- **Host:** the 11-23 rule puts research on the goldbot-ops VM. If this run happens on the Mac, the run log records it
  as **an exception to the 11-23 rule**, with the reason.
- **Expected value, cost-aware, stated plainly:** about **£0.3-5/day** on the demo-sized book if both heads later
  pass §6 and §8. **This is not the £50/day route.**
  - E1's prior stays about 1 % and S1's about 10 % (card §0).
  - S1 does nothing at the minimum lot, and the 2026-12-01 MDEs (0.035 R and 0.028 R) are above MIN_DELTA, so most
    NULLs will read "NULL (underpowered)".
- **My prior that v3 passes every leg:** about 30 % *(judgement, unverified)*.
  - Two dims per view should lift CKA well above 0.69.
  - The information leg allows only +0.005 over v2's 0.889 with a quarter of the width, and the native view, the
    least stable in v2, has to carry the 15m arms in 2 dims.
  - A failure closes the route cheaply. That is the point of staging v0 first.

## 8. Dependencies and flags

- **H-109 row (hypotheses.md):** at signing it is updated to "seq1-emb-v2 Stage-0 FAIL (encoder stability), K 0;
  refit as dp-v1.1 / seq1-emb-v3 under this amendment, K 2 in place". It is not edited in this commit: this commit
  touches only the amendment and the card's pointer line.
- **xl-v1 (H-110)** reads the charged PCs of the same encoder (card §2.4).
  - It cannot consume v2 (A2). It needs its own amendment to re-point to `seq1-emb-v3`, under the same gates, before
    any xl-v1 cell fits.
  - Until then, DP trades stay on template 0 (G8), which is unchanged.
- **Owner-only:** none is needed. The quarter cap is not raised, and nothing touches sizing, live trading, the
  holdout or instruments. If `check_budget` raises, booking moves to 2027Q1, as card §5 says.
- **Known-failed list (card §14), added:** `seq1-emb-v2` 24-dim encoder, Stage-0 FAIL (5-seed CKA 0.690), K 0;
  terminal.

## Signatures

Quant-reviewer: GO. Principal Quantitative Researcher (methodology review), 2026-12-02, sha e1990929. Ruled: leg (f) binding; fold information bar 0.890 × fit_mean on every seed's loss_in_sample_validation_per_seed entry (artifact val_loss); per-seed and per-pair rules upheld; K 2 in place, encoder fits 0 K, human-choice clause not triggered.

Research-director: SIGNED, 2026-12-02, sha e1990929. Matches my ruling of 2026-12-02 (one refit, DIM 2 per view, v0 first, kill on any leg, no fallback, K 2 in place) merged with quant A1-A5 at the stricter rule; leg (g) reads every seed's val_loss; compute re-derived at about 28 h.

## Slip note 2026-12-05 (read-by dates only; 0 K; no analysis change)

Added after signing. The signed text above (sha e1990929) is unchanged. This note moves the two read-by dates in §4
under §4's own rule ("reported to the program-director within 24 h with the cause and a new date") and records the
K-stop check. It was written before any v3 gate value, loss or CKA existed or was read.

- **Missed and moving dates.** §4 set the v0 gate read-by at 2026-12-04 23:59 UTC; it was missed. The fold read-by of
  2026-12-05 23:59 UTC cannot be met (the folds alone take about 21 h, §7, and start only after a v0 pass), so it is
  moved here, before it passes. Neither date counts as a pass (§4: "A missed date is never a pass"). Cause: the lane
  stalled on 2026-12-02 when the usage limit hit, and nothing was fitted until 2026-12-05. Reported to the
  program-director on 2026-12-05, within 24 h of the v0 miss.
- **Restart.** The recorded v0 fit started 2026-12-05 09:12:28 UTC from branch `feat/encoder-stability-gate` at
  47823f59, `scripts/research/train_seq1_emb_v2.py --record --folds v0 --threads 8`, 5 seeds, output outside the repo
  (never committed, ADR 0048). A first launch at 09:11 UTC was killed after about 40 s, in pass 1, before any sample
  or fit file was written: its interpreter had no torch. It left only an empty `fold-v0/` directory.
- **A5.** `fold-v0/stability-sample.json` was written at 09:20 UTC, before the first seed's fit: sample_sha256
  c9f3de86…97ad (= `STAB_SAMPLE_V0`), stride_sha256 ae88e8c1…5cc5, n_views 99,475, n_gold 8,891; file sha256
  2d412b8f…b3c4.
- **v0 ETA** about 2026-12-05 16:30 UTC: v2's v0 wall time (25,351 s, 5 seeds, 8 threads) from the first epoch, which
  took 359 s against v2's 370-390 s. Late bound about 19:00 UTC if the seeds run more epochs than v2's.
- **New read-by dates.** The v0 gate is read by **2026-12-06 23:59 UTC**. The fold gates (2014-2017, 3 seeds each,
  about 21 h, §7) are read by **2026-12-07 23:59 UTC**, assuming the folds start by about 2026-12-05 18:00 UTC after
  a v0 pass. If the folds start later than 2026-12-06 06:00 UTC, a new note moves this date before it passes, never
  in silence. A missed new date is still never a pass.
- **K stop (§4).** §4 says `TrialRegistry.check_budget` runs before the fit; it was not run before the 09:12 start.
  The encoder fits are 0 K, so no trial was spent without it. It was run read-only on the brain registry at
  2026-12-05 09:28 UTC (brain at 09618a09; registry sha256 unchanged by the read): quarter 2026Q4, cap 3,500,
  used 3,437, `check_budget(2)` passes; no `deep_policy_v1`, dp-v1 or H-109 row is booked. K 2 is therefore in total,
  not on top of dp-v1, and the K stop is not triggered. The evaluator runs `check_budget` again, under the registry
  lock, when it books the two rows after all five gates pass; if booking falls in 2027Q1, §8 applies.
- **Unchanged:** the bars (§4 legs (a)-(g), §5 constants), the staging (v0 first; folds only after every v0 leg
  passes), the kill rule (any leg failing at v0 or any fold closes the dp-v1 encoder route; H-109 null, K 0; no re-run,
  widening or fallback), and K 2 in place.

Quant-reviewer: GO. Principal Quantitative Researcher (methodology review), 2026-12-05, sha 7b4132ca. Re-verified:
signed text e1990929 unchanged (additions only below the signatures); fold-v0 held only stability-sample.json and a
checkpoint, no gate value read; A5 sample_sha256 = STAB_SAMPLE_V0 (main df5c94f1), file sha256 2d412b8f…b3c4; fit pid
started 09:12:28 UTC from a clean worktree at 47823f59 (tree identical to main); new dates follow from §7 with the
2026-12-06 06:00 re-slip trigger binding; brain 2026Q4 used 3,437 of 3,500, 0 dp-v1/H-109 rows, check_budget(2)
passes, registry sha unchanged by the read; the late K-stop check is a procedural lapse at 0 K, not a bias; bars,
staging, kill rule and K 2 unchanged; a missed date is never a pass.

Research-director: SIGNED, 2026-12-05. Re-derived from the raw record, not relayed: the fit process start
(09:12:28 UTC, cwd at 47823f59), the stability-sample.json content and file sha256, and the brain `check_budget`
result. The 09:11 aborted launch is taken from the lane's report and not re-derived. No gate value, loss or CKA was
read.

## Kill note 2026-12-05: `seq1-emb-v3` FAILED its v0 gate; dp-v1 encoder route CLOSED (0 K)

Added after the signatures and the slip note. The signed text (sha e1990929) and the slip note (sha 7b4132ca) are
unchanged. This is the written null that §4's kill rule requires. Evaluator verdict: **KILL**.

**Fit validity.** Five v0 seeds 20261126-20261130; stability sample sha256 c9f3de86…97ad = `STAB_SAMPLE_V0`
(A5 check passed before the first fit); stride sha256 ae88e8c1…5cc5; n_views 99,475, n_rows 20,000, n_stride 19,895,
n_gold 8,891; code_sha 47823f59, `code_dirty` false. Gate read 2026-12-05, inside the slipped v0 read-by
(2026-12-06 23:59 UTC).

**Result file.** `fold-v0/stability-failed.json` (outside the repo, ADR 0048), sha256
`4fa7c016b89f855eee936bffee592927eea72360ab2dee07e17889bdb4805463`. Every seed's artifact sha256 in it equals the
`sha256` field of that seed's encoder file.

| Leg | Statistic | Value | Bar | Result |
|---|---|---|---|---|
| (a) | mean pairwise CKA, 6-dim code | 0.648 | ≥ 0.85 | FAIL |
| (b) | min pairwise CKA | 0.626 | ≥ 0.80 | FAIL |
| (c1) | PC1-4 span mean canonical corr | 0.782 | ≥ 0.85 | FAIL |
| (c2) | PC1-2 span mean canonical corr | 0.793 | ≥ 0.85 | FAIL |
| (d) PC1 | min matched abs. corr over pairs | 0.798 | ≥ 0.90 | FAIL |
| (d) PC2 | min matched abs. corr over pairs | 0.687 | ≥ 0.90 | FAIL |
| (e) | gold-only mean CKA | 0.671 | ≥ 0.85 | FAIL |
| (f) | stride-sample mean CKA | 0.662 | ≥ 0.85 | FAIL |
| (g) | max seed val loss | 0.88975 | ≤ 0.894 | pass |
| (g) | max val loss / trailing_range (1.1052) | 0.805 | < 1 | pass |

8 of 10 legs failed. The 10 pairwise CKAs span 0.626-0.669. Re-derived by the research director from the raw file,
not relayed: mean of the 10 pairwise CKAs 0.64759, min 0.62556, max val loss 0.88975, ratio to trailing_range 0.80505.

**Consequences under §4 (binding, no judgement applied).**
- H-109: "seq1-emb-v3 Stage-0 FAIL (encoder stability), K 0". The dp-v1 encoder route is closed.
- No fold encoder is fitted (staging step 2 is never reached). No head is fitted. `dp-v1.1`'s K 2 is withdrawn and
  never booked, as was dp-v1's. Nothing serves; DP arms do not exist; template 0 and the sr-v4 arms are unchanged.
- No §3 fallback follows: no consensus code, gold-only corpus, new pretext, other DIM, view change, more seeds or seed
  selection. Not re-run, widened or renamed.
- Downstream: rl-v1 (H-112) is closed by dependency (its §3), K 0. xl-v1 (H-110) has no encoder to re-point to
  (§8); its exit cells cannot consume a DP representation.
- Reopening needs evidence from outside this line and a new pre-registration (§4). A v2 or v3 diagnostic is not that.

**Host.** The fit ran on the owner's Mac, **an exception to the 11-23 rule** (research on the goldbot-ops VM), as §7
requires the run log to record. Reason: the ops VM has no torch install and no capacity for a five-seed, 8-thread,
roughly 7 h fit, and the slipped v0 read-by was 2026-12-06. The slip note and #608 state no host reason; this reason
is the orchestrator's and is not re-derived here. Backlog item `trainer-host-exception` makes the trainer refuse
`--record` off the ops VM without a stated exception.

## Research-director reading 2026-12-05 (family level, 0 K, not a verdict)

- **Two identifiability failures in a row count against the family, not the version.** v2 (24 dims) reached CKA
  0.690; v3, narrowed to 2 dims per view precisely to force agreement, reached 0.648. Narrowing made it worse, which
  rules out "too many free directions" as the main cause. On this corpus, a frozen self-supervised encoder trained on a
  next-bar pretext does not produce the same object on reseeding: its validation loss sits about 11-12 % under the
  fit-mean baseline on every seed, yet the seeds encode that information in different subspaces. Labels attached to
  such a code would mean a different thing on every refit.
- **What a new deep-encoder card must bring.** Outside evidence (published or independent replication on comparable
  intraday FX/metal data) that the proposed pretext yields seed-stable representations, and an identifiability
  argument different from width (for example, a pretext with a unique optimum or a contrastive target tied to
  observable state). A v4 with another width, seed count, view set or corpus subset is a rename and is refused under
  §3 and §4.
- **Implication for the deep-learn-everything heads directive (2026-11-29).** Entry, size and exit heads do not get a
  learned representation from this line. Until a new card passes its own gate, any head uses hand features (the sr-v4
  and sr-v2 market columns, inside the 40-feature cap and the Riley capacity rule) and exits stay on template 0 (G8).
  Expected £/day from dp-v1 was £0.3-5 at best (§7); closing it costs no money route.
- **Next-best evidence path for G3.** Not another encoder. In order: (1) a new pre-registered card, K booked per arm, not
  eligible for the 2027-01-15 G3 read; (2) an ACTIVE self-retrain model (sr-v2 / sr-v2.1, H-111) with its
  gate-promoted versions read by counts and by net R against its control, which reads money already on the demo book
  and needs no new K beyond what its card holds. (Amended 2026-12-06, quant review of carrier/cycle-1206: point (1)
  read "an existing demo arm read against its random twin ... neither needs new K"; the cohort arms are retired and
  not G3-eligible, and G3 route A closed empty.)
