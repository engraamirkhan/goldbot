# Quant ruling 2026-12-24: box-learn rounds, the Stage B execution failure, and twin parity

Status: **signed by the quant-reviewer, 2026-12-24, outcome-blind.** No box-learn-v1 out-of-fold statistic exists, and I saw none. This ruling books no K and changes no risk limit. "Verified" means read from code, ledger or data on this date. Anything else is marked *unverified*.

**Authority.** The owner's directive of 2026-12-24 is relied on as relayed in the project memory note (*not verified first-hand*):
- keep training on history, round after round, until optimised for winning trades;
- on 15m, 1h, 4h and daily;
- use synthetic data so there is enough to train on.

It must be recorded under `config/owner_decisions/` before round 2 books K.

## Summary

| Question | Ruling |
|---|---|
| Stage B, second execution failure | v1 closes **NOT_READY (execution failure, not read)**. No third execution. Its learners enter round 2 as counted configurations |
| Is round 2 legitimate? | Yes, as a new card and family, `box_learn_v2`. The v1 record is not rewritten |
| Tuning windows | learn 2010-17 for every T. learn_old 2003-05 for 4h and 1d only |
| Sealed windows | test_old, 2018-01..2025-09 and the holdout. For 15m/1h/4h, only 2008-02..2009-12 of test_old is usable |
| Rounds | At most **3** (rounds 2-4), at most **2 new configurations** each, **one** nomination in total, end 2027-03-31 |
| K | At most 17 rows in round 2, 52 for the whole line |
| Q4 budget | Room for round 2 only (47 rows left on the 2026-12-22 registry copy) |
| Objective | Net profit after costs. Win rate is reported, never optimised |
| Synthetic | (a) shifted bar origins: admissible for 4h and 1d. (b) block-resampled paths: not admissible. (c) feature jitter: yes; price-path perturbation: no |
| 1d | Trained and **report-only**. No verdict, never pooled into one |
| TWIN-PARITY | Stays open. T1 and T2 do not exist, T3 **fails**, D0-D3 need a rebuilt box |

## 1. Stage B: the second execution failure

### 1.1 What happened (verified)
- The official ledger has 4 rows, sha256 `92d93a4b...`. For `box_learn_v1/model` it holds `started` (2026-12-16) and `resumed` (2026-12-24 07:18:10 UTC), key `6fc9a51d`. There is no `done`, no learn PASS row, and no `/rules`, test_old or confirm row.
- The output folder holds no `history_read.json`, `decisions.pkl` or `rules_read.json`.
- The crash was `ModuleNotFoundError: torch`, raised in `leak_suite` -> `shuffle_leg` -> `walk_forward` -> `_fold` -> `NN.fit_many`, seed 0.
- Code order confirms that no real-label fit ran:
  - `LEARNERS` starts with the NN, and `shuffle_leg` permutes labels before it fits.
  - The planted and truncation legs, which do use real labels, come later.
  - The scored walk-forwards come after the whole suite (`box_learn_model.py:1275-1278`, `1351-1360`).
- Only a stability selection on permuted labels ran. The log prints no statistic.
- Root cause: the read worktree's environment has LightGBM but no torch. The model worktree, where the learner was built, has it. Nothing tested the fit path in the read's own environment before booking.

### 1.2 What the text requires as written
Erratum 37: "After the resume is booked there is no further run: a crash with no saved verdict, or a failed model leak leg, is NOT_READY for every T and §10 applies." My ruling of 2026-12-21 (condition ii) said the same. As written, v1 is **NOT_READY on 15m, 1h and 4h**. The code agrees: `record_read_once` refuses a third row for this key.

### 1.3 Ruling: disposition (b)
- **Statistically, a third execution would be unbiased.** Nothing was observed, so nothing could be selected on.
- **I still decline it, for three reasons:**
  1. The clause was written, twice and before the event, for exactly this contingency. Waiving it the first time it binds makes every later "no further run" worthless.
  2. It would need the read-once ledger bypassed or edited.
  3. It buys nothing. The same learners can be read in round 2 under a new key, for 6 K rows, on corrected data (section 3).
- **NOT_READY here is no evidence either way.** It is never cited as "box breaks failed", nor as a near-pass.
- **K:** trials 3474-3480 (7 rows, K_eff 46 with the rules row at 40) stay counted. No refund.
- **test_old, confirm and holdout:** untouched by box_learn_v1. v1 can no longer open them.
- No commit is authorised to rerun key 6fc9a51d. The round 2 branch could not reproduce it, because its model, label and feature code differ. Its v1 label-pin tests fail correctly and stay until v2 pins replace them.

### 1.4 Erratum text for the v1 card (item 45)
> **45. (2026-12-24, quant-ruled, outcome-blind.)** The resume booked 2026-12-24 07:18 UTC under key 6fc9a51d stopped in the shuffle leg (torch missing from the environment) before any fit or statistic on unpermuted labels. By item 37 the verdict is **NOT_READY for 15m, 1h and 4h: execution failure, not read**. There is no further run under this card, for `/model` or `/rules`. Trials 3474-3480 stay counted. test_old and confirm were not opened. The closure in §0, §9 and §10 ("closes every bar-derived box model, no further directive exception") is superseded, from this date forward only, by the owner's directive of 2026-12-24 and `ruling-2026-12-24-box-learn-rounds.md`. Continuation is only under the new card box-learn-v2 with its own K.

### 1.5 Rule for v2, so an environment fault cannot spend a read
1. **Preflight before any booking,** in the same worktree, environment and commit: record the lock-file hash. Then run the **whole** read path on permuted labels, every T and both learners, through `history_read` to exit 0. Include torch and shap; shap is also missing from the v1 read environment.
2. Persist the decisions **before** scoring. Failing to save them is fatal, not a log line.
3. **The look is spent when the `scoring` ledger row is written,** immediately before the first out-of-fold statistic on real labels. An earlier crash is logged and may be rerun with an identical key. After that row, only deterministic re-scoring from the saved decisions is allowed.
4. Leak legs print booleans only.
- State at `d117356b`: a library preflight exists before booking (read, tests not run by me). It meets part of item 1. The full permuted-label run, the lock hash and items 2-3 are still open.

## 2. Is round 2 legitimate?
- **After a non-PASS (the case that applies): yes.** The owner may fund another attempt. He cannot turn 2014-17 into fresh evidence, so learn-window results in every round are **development scores**, never a PASS.
- **After a PASS (now moot, recorded for v2):** a passing T is frozen and goes straight to its sealed reads. It leaves the rounds. Tuning a passing cell further, or holding its sealed read back until a better version exists, is refused.
- **It re-tests R-15/R-20 with no new information source.** `RETIRED_EXPLORATION = 1` is not raised. The rows carry `retired_id R-15/R-20` and are reported as over-cap. My 2026-12-15 line "no further bar-derived box-family exception" is superseded by the owner's directive, not by evidence.
- **G3 is unaffected.** It reads MAINTENANCE on 2027-01-15 unless its own conditions are met. A history result never counts there.
- **1d is within ADR 0125 §1** (a variant "where the card allows"). ADR 0125 needs a dated amendment that names box-learn-v2, the round cap and the end date.

**Required before any round 2 fit** (branch `research/box-learn-round2`, 0e03dc15):
- `SPEC_ID`, `FAMILY`, the read keys and `CARD` in `box_learn_model.py:82-86` and `box_learn_candidates.py:36-37` still say v1. They must become v2, with a new label hash and new read-once entries. Otherwise round 2 writes under the v1 identity.

## 3. Windows: what is really unspent

| Window | Checked | Status for this family |
|---|---|---|
| learn 2010-17 | H-50 (2010-25), ML-M2, H-99 (both timeframes STOP) | **Spent.** Tuning only |
| learn_old 2003-05 | Quant data ruling of 2026-11-09/10: intraday bars fail quality, 4h/1d usable. zoo-v1 used none of it | Tuning, **4h and 1d only.** Dropped for 15m and 1h |
| test_old 2006-02..2009 | H-99 "confirm and test_old not read". No box entry read in the registry copy or in the mirrored brain ledger (2026-12-23) | **Unspent for box entries and net results**, with the limits below |
| 2018-01..2025-09 | H-80 R2 read box breaks at 15m-4h; sprint-3000 read its confirm | **Seen.** Veto only. The bars also have no usable quality grade from 2019 |
| holdout 2025-10..2026-09 | Refused in code | Sealed. Never evidence here |

**Limits on test_old:**
- **2006-07 fails the intraday quality check, also after the refill.** The 4h/15m ATR ratio is 0.78 against a 0.85 floor. The standing ruling limits ≤4h to 2008-09, and H-99 used 2008-02. The v1 card's "2006-02..2009 binding" contradicted that, and I missed it when signing.
- **v2 uses 2008-02-01..2009-12-31 for 15m/1h/4h.** 1d could use 2006-02..2009, but has no verdict (section 7). Using 2006-07 would distort every ATR-scaled stop and cost, by about 20-25 % at 15m.
- **Partial exposure, disclosed:**
  - H-95 computed a pooled exit *uplift* on test_old across all gold arms, about 0 R. Whether box arms were in that pool is *unverified*.
  - GD-1 read gold direction on 2003-09.
  - Neither shows box-break results.
- Feature warm-up for early 2010 reads 2008-09 prices (560 days, against ADR 0067's 366). That is prices only, never outcomes. State it in the card.

**Folds for v2, fixed now:**
- Outer years **2012-2017**, expanding. This gives 2,922 4h breaks out of fold, against 2,001 on 2014-17.
- Inner selection uses only years before the outer year.
- Purge by label horizon. Embargo is 5 days for ≤4h and **14 days for 1d**, whose hold is 14 calendar days.

**1d constants:** hold 10 bars, disaster stop 2 × ATR14, tail 35 days and the 2,016-minute purge fallback are accepted. The 2013 smoke run did write 1d labels, and that nobody read them is *unverified*. The constants are frozen from today.

## 4. K, budget and stopping rule

**Counting**
- One row per new configuration × learner × T, **1d included**, because a reported cell is still a look.
- An inner search is one procedure only if its grid is frozen in the card, with at most 8 points. The grid size goes on the row as `k_eff`. Any hand-made choice after a look is a new configuration.
- Seeds, leak legs and preflight are 0 K.

| Item | Rows, at most |
|---|---|
| Round 2: baseline C0 (v1 learners, corrected data, 1d rows added) | 2 learners × 4 T = 8 |
| Round 2: C1 = C0 + synthetic (a) | 8 |
| Round 2: combination table (descriptive only, `k_eff` 40) | 1 |
| Round 3 | 16 |
| Round 4 | 16 |
| Final test_old read, one per nominated T | 3 |
| **Total** | **52** |

**Q4 2026.** Used **3,453 of 3,500** (`budget_used` on the 2026-12-22 registry copy), so 47 are left and no reserve is listed. Round 2's 17 rows **may be booked before 2027-01-01**, leaving 30, on these conditions:
- the v2 card is frozen and quant-signed;
- the count is redone on a fresh copy of the registry of record;
- the evaluator books the rows.

Rounds 3 and 4 must **not** be booked in Q4 to use spare room. Their configurations cannot be known yet.

**Q1 2027.** The cap in force is **20 with 8 reserved, so 12 open**. ADR 0099 accepted a ceiling of 250, but `config/settings.yaml` on main never received it. Round 3 (16 rows) fails closed until ADR 0099's own settings change is applied. That applies a recorded decision, not a new raise. RD and quant re-sign its item table, since most items there are closed.

**Stopping rule (fixed now)**
1. **At most 3 rounds,** none after 2027-03-31.
2. **Futility:** after round 3, stop if the one-sided 90 % upper bound of kept net is below 0 for the best configuration on each of 15m, 1h and 4h.
3. **One nomination for the whole line:** one learner, one configuration, and its qualifying T among 15m, 1h and 4h. If several qualify, take the highest mean per-candidate net in ATR across its qualifying T. To qualify on a T, all of these must hold on real outer-fold events:
   - kept net > 0 in own R and in ATR;
   - one-sided 95 % lower bound > 0 against C_best, C_rand and C_perm (the wider of ISO-week and day clustering);
   - at least 150 filled kept trades;
   - net positive in at least 4 of 6 years;
   - net > 0 at 1.5× cost.
4. **Final reads, in this order:**
   - *2018-25 veto:* net > 0, better than C_rand, and net > 0 over 2021-22.
   - *test_old, once:* p ≤ 0.05 on net and on the difference to C_rand, **Holm across the nominated T**, at least 150 kept trades. Fewer is NOT_READY.
5. **Failing any final read ends the line.** There is no second nominee.
6. The Bonferroni bound over all cells scored so far is reported beside every development score.

**Why repeated rounds cannot manufacture a pass:** tuning touches only spent data, and the fresh window is read once, for one candidate, at 5 % in total. That bound holds whatever the number of rounds.

**How "keep training" is honoured after the cap:** scheduled refits of a frozen procedure cost 0 K and may continue. New *design* rounds need new evidence, meaning a new information source or new unread data.

**What a pass earns:** Stage C on demo. Real money still needs the forward pass, DSR at full registry K, and the owner's unlock. The v1 card's prior for passing through confirm was about 3 %. More rounds improve the candidate, not that prior by much.

## 5. Objective
**Net profit after costs per candidate, in ATR of T, with 0 for a skipped break.**

Win rate is not an objective, because geometry alone can raise it. On a driftless path a 0.25 R target with a 1 R stop wins about 80 % of the time and still loses exactly the cost. Every table reports win rate **beside the break-even win rate**, (average loss + cost) / (average win + average loss). I read "winning trades" as trades that make money net.

**Costs**
- Spread, slippage and commission are charged once, in the label. Swap is charged at every rollover.
- **v2 label change:** shorts pay the item-43 swap rate instead of 0, on every T. At a full 1d hold, 10 trading nights plus two Wednesday triples make 14 charges. The present spec then flatters shorts by roughly 7 bp, **about 0.05 ATR(1d)** (*my estimate*). Longs stay on the conservative rate.
- The 1d labels built on 2026-12-24 (hash b87feceb2101) are a build test only. All four timeframes are relabelled under the v2 spec, because the short-swap change alters the label hash.

## 6. Synthetic data

| Generator | Ruling | Reason |
|---|---|---|
| (a) Shifted 4h/1d bar origins | **Admissible**, 4h (+1/2/3 h) and 1d (+4/8/12/16/20 h) | Real prices, real paths and real costs at other decision times. Highly correlated, so it adds robustness, not independent evidence |
| (b) Block-resampled paths | **Not admissible for training.** Allowed as a 0-K null check | Boxes need about 300 bars of memory. Resampling breaks the link between level and follow-through, so labels are either diluted to no effect or invented by the generator. It also replays the training years' drift as a long bias |
| (c) Small perturbations | **Feature jitter only:** NN, continuous inputs, sd 0.05 of the training-fold sd, never on cost or flag columns. **Price-path perturbation: no** | Moving prices changes which touches and stops fire, and so invents labels. Jitter is regularisation. It is never counted as data, and it is a configuration |

15m and 1h get no synthetic rows. They have 62,747 and 14,459 real rows in 2010-17.

**Weights, fixed and not tuned**
- Real rows weigh 1.
- For 4h and 1d, the synthetic rows of each T × training year together weigh **0.5 ×** that year's real rows, spread equally.
- Report real rows, synthetic rows and effective sample size separately. "We have N samples" may quote real rows only.

**Conditions, each with a test**
1. Generated inside the outer fold, from training years only. Seeds and recipe are in the spec hash.
2. The purge and embargo apply to synthetic rows by **their own** label horizon.
3. **No synthetic event is dated outside the training years.** Warm-up bars for 2010 lie in sealed 2008-09 and feed features only.
4. All variants of one real period share its ISO-week group. They never straddle an inner split or a stability-selection half-sample.
5. Scalers, imputation, feature selection, correlation pruning, C_best, early stopping and thresholds are computed on **real training rows only**.
6. Validation, scoring, controls and bootstraps use real rows only.
7. The bar origin is never a model input.
8. Tests: changing any bar after the fold cut leaves the synthetic rows bit-identical, and no real out-of-fold event id has a variant in training.

**Keep test (C1 against C0: same folds, seeds and real events).** Keep synthetic only if, on **4h**, all hold:
- the paired difference in net ATR per candidate is > 0;
- it is > 0 in at least 4 of 6 years;
- its one-sided 80 % lower bound is > 0;
- neither 15m nor 1h is worse by more than 0.02 ATR.

Otherwise real-only stands. The 80 % level is lenient on purpose: this chooses a candidate, and section 4 protects the claim. 1d differences are reported and decide nothing.

## 7. Daily timeframe
Claimed counts are **verified** from the Stage A files: 15m 86,450; 1h 19,398; 4h 5,076; 1d 921 (173 in 2004-05, 748 in 2010-17, none in 2003).

| 1d case (sd 1.2 R assumed, 80 % power, one-sided 5 %) | Filled trades | Smallest detectable edge |
|---|---|---|
| Every 2014-17 break taken and filled | 408 | 0.15 R |
| 2012-17 at about 32 % kept and filled | about 184 | 0.22 R |
| Needed to detect 0.10 R | about 890 | about 26-29 years of breaks at that rate |

These are optimistic: about four 1d trades are open at once, so the effective sample is smaller.

- **1d is trained in the shared model and reported on its own. It has no verdict, no nomination and no sealed read.** Failing to see an edge there is "underpowered", never "no edge".
- **No pooled "4h + 1d" verdict.** 4h supplies about 85 % of those rows and would carry the 1d label.
- Synthetic rows do not change this. Power comes from real scored trades.
- **Group D at 1d: do not build it.** Item 20 leaves D NaN on every T until parity passes. The broker captures cover 2026-10-01..11-25, about 40 daily bars against a 120-bar minimum, so parity at 1d cannot be tested. The 414,000-minute memory buys nothing now.
- Run C5 for the other groups at 1d before the freeze. A column untestable at 1d is masked **at 1d only** and must not remove it from 15m, 1h or 4h.

## 8. TWIN-PARITY

| Check | Needs | State on origin/main ec915154 |
|---|---|---|
| T1 null calibration | code | **Missing.** `tests/test_bxl_twin_null.py` does not exist. Can be written now |
| T2 same stop, label rule and cost | code | **Missing** as specified. On synthetic bars I confirmed the stop is k × ATR14 on both legs. Label rule and cost are not tested together |
| T3 live window equals history | code | **Missing for the BXL rules, and it fails today** (below). Only the retired `redbox_break` has such a test, on its last 3 candidates |
| D0 labels and cost hash | live rows | Not possible. The box was reclaimed after about 11 hours; the 48 rows are unlabelled |
| D1 geometry, D2 redraw and ratio, D3 spreads | live rows over 5 sessions | Not possible until a box is rebuilt. A history dry run is not a substitute |

**New finding: the live box window is too short (T3 fails).**
- `LOOKBACK_BARS` is 329 bars (`arm_rules_box_level.py`, `context_bars() + 17`). Channels are recomputed only on a bar that confirms a pivot. When the last pivot is older than the margin, the live window has stale or **no** boxes while history has them.
- On synthetic bars, one seed:

| T | Bars where the box set differs, 329-bar window | Of those, live window empty | 429-bar window |
|---|---|---|---|
| 15m | 5 of 400 (1.3 %) | 3 | 0 |
| 1h | 11 of 400 (2.8 %) | 3 | 0 |
| 4h | 0 of 150 | 0 | 0 |

- At candidate level, 2 of 80 arm candidates at 15m/1h disagreed: one break missing live, one wrong target.
- **Bias:** live silently misses or mis-targets about 1-3 % of breaks. The direction on profit is unknown and probably small. History labels, and therefore v2 training, are not affected.
- **Fix:** carry the channel state, or widen the margin **and** refuse a decision when no pivot was confirmed since the window filled. T3 should test at least 200 candidates per T and leg, not 3. The real-price rate is *unverified*.

**Disposition:** keep TWIN-PARITY **open, not passed and not moot**. Until it passes, neither the BXL-BXLC contrast nor the worse-than-twin kill is read, and O4 does not flip.

## 9. Register text

**BOXLEARN-READ-FAILED**: close as *not passed, superseded*
> done_on 2026-12-24. Not passed: pass item (3) was not met. The resume booked 2026-12-24 07:18 UTC (key 6fc9a51d) stopped in the shuffle leg because torch was missing from the read environment. No fit or statistic on unpermuted labels was computed. Verdict of record: NOT_READY on 15m, 1h and 4h, execution failure, not read (card erratum 45, ruling-2026-12-24-box-learn-rounds.md section 1). No third execution. The learners are re-tested only as counted configurations of box-learn-v2. Prevention is tracked in BOXLEARN-V2-PREFLIGHT.

**BOXLEARN-BOOK-BY-1231**: close
> done_on 2026-12-24. The booking condition was met: the single resume was booked 2026-12-24 07:18 UTC, before the deadline. The read did not complete, so v1 closes NOT_READY under erratum 37. The clause "any non-PASS closes every bar-derived box model on 5m-1w" is superseded from 2026-12-24 by the owner directive and ruling-2026-12-24-box-learn-rounds.md. It is replaced by that ruling's cap: at most 3 rounds, one nomination, end 2027-03-31.

**BOXLEARN-V2-PREFLIGHT** (new; ml-researcher, high, due before the round 2 booking)
> Pass: section 1.5 items 1-4 are built test-first. One full permuted-label run through `history_read` exits 0 in the exact environment and commit of the read, with the lock hash recorded. A test shows that a missing torch refuses before booking.

**BXL-LIVE-BOX-WINDOW** (new; implementer, high, due 2027-01-08; blocks any BXL order and Stage C serving)
> The live lookback (329 bars) can hold stale or no boxes where history has them. Pass: T3 is green for both rules on 15m/1h/4h with at least 200 candidates each, and a decision without a pivot confirmed in the window is refused and journalled.

**TWIN-PARITY** (re-date to 2027-01-15, with BXL-ORDERS-PRECONDITIONS)
> 2026-12-24 quant: open. T1 and T2 are not written. T3 fails on main (BXL-LIVE-BOX-WINDOW). T1-T3 are due 2027-01-08 and need no box. D0-D3 need 5 replay sessions on a rebuilt box: re-date with the rebuild decision and never waive. The bands are unchanged.

## 10. Order of work
1. Record the owner's directive, erratum 45, the ADR 0125 amendment and the register rows.
2. Freeze the v2 card with sections 3-7 copied in, then obtain the quant signature.
3. Preflight, then book round 2's K. Book by 2026-12-31 only if steps 1-2 are truly done; otherwise in Q1. **The quarter is no reason to rush a freeze.**
4. Run round 2.

**Not verified:** the owner's words first-hand; the registry after 2026-12-22; the brain ledger after 2026-12-23; whether H-95's pool held box arms; whether anyone read the 2013 1d labels; the T3 failure rate on real prices; v2 compute time.

**Files checked**
- v1 card and errata 1-44; ADRs 0067, 0073, 0088, 0099, 0125.
- `docs/research/`: `hypotheses.md` (H-50, H-80, H-95, H-99, H-114, R-15, R-20), `eval2-method-2026-11-09.md`, `prereg-2026-11-24-rb-history.md`, the 2026-12-18 ruling.
- `config/settings.yaml`, `config/findings.yaml`.
- `goldbot/research/`: `windows.py`, `registry.py`, `box_learn_model.py`, `box_learn_nn.py`, `box_learn_labels.py`, `arm_rules_box_level.py`, `arm_rules_redbox.py`; `scripts/research/box_learn_stage_b.py`.
- Round 2 commit 0e03dc15, Stage A manifests and candidate counts, the read log and ledger.

## Unasked gaps
1. **The fresh test window is short: 23 months in one crisis-and-rally regime.** At about 300 kept 4h trades it detects only about 0.21 R. *Fix:* state power per nominated T before the read, and start recording broker bars as the next untouched window. *Impact:* the difference between a real test and a coin flip on 4h. *Cost:* a few hours, no spend.
2. **15m supplies about 77 % of real rows and can dominate the shared model.** 4h, the timeframe v1 judged most likely to pass, may be fitted as an afterthought. *Fix:* freeze equal total loss weight per T in the v2 card, before the first fit. *Impact:* potentially the largest modelling gain for 4h and 1d. *Cost:* about an hour, 0 K if fixed now.
3. **No generic environment check exists for one-shot reads.** Two booked reads have now died on tooling. *Fix:* make the permuted-label preflight part of `record_read_once` for every family. *Impact:* removes this class of loss. *Cost:* about half a day with tests.

quant-reviewer, 2026-12-24
