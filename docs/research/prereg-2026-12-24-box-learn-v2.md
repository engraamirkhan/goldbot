# Pre-registration: `box-learn-v2`. Box break+close on 15m, 1h, 4h and 1d: tuning rounds on history, one final test

**Status: DRAFT, not frozen, not signed. No K booked and no fit run.** Successor of `box-learn-v1`, closed NOT_READY
on 2026-12-24 (execution failure, not read). Binding ruling: `ruling-2026-12-24-box-learn-rounds.md` ("the ruling").
Where this card is silent the v1 card and errata 1-44 apply; where they differ from the ruling, the ruling wins.

## 1. Owner's directive (2026-12-24)
- "keep traiing the models on historical data until the models are optimized for winning trades"
- "for 15 min, 1hr , 4hr and daily"
- "use synthetic data to have enough data for traniing"
- "just use best judegmen and go ahead"

Read as: maximise net profit after costs per candidate, in ATR of T, a skipped break counting 0. Win rate is reported
beside its break-even rate and is never the objective.

## 2. Prior and disclosures
- Prior of passing through confirm: about 3 % (v1 card). More rounds improve the candidate, not that prior by much.
- No outcome statistic of v1 exists. For 1d, counts and statuses were read before this card, no net, R or win figure.
- Early-2010 features read 2008-09 prices as warm-up (560 days). Prices only, never outcomes.

## 3. Windows and folds
| Use | Window |
|---|---|
| Tuning, every T | learn 2010-17 |
| Tuning, 4h and 1d only | learn_old 2003-05 |
| Outer folds, expanding | 2012, 2013, 2014, 2015, 2016, 2017 |
| Veto, once, read first | 2018-01..2025-09 |
| Final test, once | 2008-02-01..2009-12-31 (15m/1h/4h) |

Inner selection uses years before the outer year only. Purge by each row's label horizon; embargo 5 days for 15m/1h/4h
and 14 days for 1d. Learn results are development scores, never a PASS.

## 4. Data and labels
- Candidates, entries, stops, exits and costs as v1, with **one label change: shorts pay 20 USD/lot a night at a gold
  price of 3900, scaled to the trade's price** (Wednesday x3). Longs keep 60. All four T are relabelled.
- **1d constants:** hold 10 bars, disaster stop 2 x ATR14, tail 35 days, purge fallback 2,016 minutes a bar, research
  feasibility cap GBP 150 at 0.01 lot (not an arm limit).
- **Group D is masked at 1d explicitly.** Left to the engine's 90,000-minute memory it is empty in 2010-17 but filled in
  2003-05, whose thin minutes stretch past 120 daily bars: a marker of the era, found while building.
- C5 masks all 37 group D columns at every T (v1 erratum 20), so the models see at most the other 60 columns.
- **C5 at 1d for the other groups cannot be tested:** the broker captures hold about 40 daily bars, a daily box needs about
  300. The parity check has only ever covered group D, at any T. Section 11, question 1.
- Real breaks, 2003-05 + 2010-17: 15m 86,450, 1h 19,398, 4h 5,076, 1d 921. Under section 3, 15m and 1h train on 62,747
  and 14,459.

## 5. Models and configurations of round 2
- Learners: the v1 NN and LightGBM, one shared model over the four T, v1 hyperparameters.
- **Equal total loss weight per T in every fit** (selection, NN, LightGBM, NN early stopping). The unit is the loss cell, a
  feasible and labelled template of a row; real cells weigh the same within a T; the mean weight is 1. Fixed here, not
  tuned: 15m would otherwise carry about 77 % of the weight.
  Measured cost on made-up data at 60 events per T and year: the planted-leak z falls from 2.8 to 1.8 on average; at 100
  events both versions catch it in 8 of 8 seeds.
- **C0:** v1 learners on the v2 real rows. **C1:** C0 plus the synthetic rows of section 6 in the loss.
- NN feature jitter is a separate configuration and is not in round 2.

## 6. Synthetic rows (C1)
- Generator (`box_learn_synth.py`): bar origins shifted by +1/2/3 h (4h) and +4/8/12/16/20 h (1d), then the same
  candidate, feature and label code on the real minutes. T's own bars move, the higher rungs keep their real bars. None for
  15m and 1h. No resampled path, no perturbed price. Group D is left empty (C5 masks it anyway).
- Built: 4h 15,074 and 1d 4,627 breaks, against 5,076 and 921 real ones.
- Total weight per T x training year: 0.5 x that year's real cells, spread equally, inside the T's equal share.
- **The ruling's conditions:** (1, 8) the rows are built once and purged per fold; cutting every minute after 2012-01-01
  leaves all 1,291 rows of three shifts bit-identical in the 47 decision columns and 97 features, and in every label whose
  horizon had ended. (2) They are purged by their own horizon with the T's embargo. (3) None is dated outside 2003-05 or
  2010-17 (`assert_fit_windows`). (4) Selection never sees them and the inner split purges by horizon, so no variant
  straddles either. (5, 6) Scaler, selection, C_best, early stopping, coverage, scoring, controls and bootstraps take
  real rows only; selection refuses a synthetic row. (7) The shift is not in the pool. Each has a test.
- **Keep test, per learner:** C1 stays only if on 4h the paired difference in net ATR per candidate is > 0, > 0 in at least
  4 of 6 years, its one-sided 80 % lower bound is > 0, and neither 15m nor 1h is worse by more than 0.02 ATR. An NN whose
  seed gate fails on 15m, 1h or 4h in either configuration has no keep test and stays C0.

## 7. K
Round 2 books at most 17 rows: C0 8, C1 8 (2 learners x 4 T each), combination table 1 (`k_eff` 40, descriptive). The
evaluator books them on a fresh registry copy after the freeze and signature. The line's cap is 52.

## 8. Stopping, nomination and final reads
As the ruling's section 4, in code (`verdict`, `nominee`, `final_test`, `windows.LEARN_ROUNDS`):
- At most 3 rounds (2-4) with 2 new configurations each, none after 2027-03-31; futility after round 3 on the one-sided
  90 % upper bound of kept net.
- **A cell QUALIFIES** (never PASS) on real out-of-fold rows when: kept net > 0 in own R and in ATR; the one-sided 95 % lower
  bounds against C_best, C_rand and C_perm are > 0 (the wider of ISO-week and day clusters); at least 150 filled kept
  trades; net positive in at least 4 of 6 years; net > 0 at 1.5x cost. v1's NOT_READY floors stay (400 candidates, 60 a
  year, coverage 0.80, NN seed gate). v1's P5 (NN against LightGBM) and its ABSTAIN and HARMFUL verdicts are dropped.
- The bounds at 0.05 / (every cell of the line scored so far; 16 after round 2) are reported beside every score.
- **One nomination for the whole line,** one learner and configuration with its qualifying T among 15m/1h/4h: the highest
  mean per-candidate net in ATR across them. The ledger refuses a second one, and any round after it.
- Final reads: the 2018-25 veto, then test_old once at p <= 0.05 (the larger p of net and of the difference to C_rand), Holm
  across the nominated T. Rows before 2008-02-01, at 1d or outside the nominated T are refused in code before booking.

**Power** (counts only; sd 1.2 R assumed, 32 % kept and filled, 80 % power, one-sided 5 %, overlap between trades ignored,
so optimistic):

| T | Out-of-fold breaks | Smallest edge seen on 2012-17 | Smallest edge seen on test_old | Same, first Holm step of 3 |
|---|---|---|---|---|
| 15m | 46,645 | 0.02 R | 0.04 R | 0.05 R |
| 1h | 10,671 | 0.05 R | 0.09 R | 0.11 R |
| 4h | 2,922 | 0.10 R | 0.17 R | 0.21 R |
| 1d | 574 | 0.22 R | no read | no read |

## 9. 1d
Trained and reported alone. No verdict, no nomination, no sealed read, never pooled into one. A flat result is
"underpowered", never "no edge".

## 10. Execution rules
Before the round starts, in the exact worktree, environment and commit of the read: the whole read path runs on permuted
labels, every T, both learners and both configurations, to exit 0 (`rehearse`), on mains power, with a measured time
estimate. The booking carries the commit and the sha256 of the lock file and of every input.
1. The round is started under its key. A crash from here to step 3 may be rerun under the identical key.
2. Leak legs (booleans only) and fits.
3. The decisions are saved and read back; a failure stops the read. Then the `scoring` ledger row spends the look.
4. Scoring. After a crash here only `rescore` is left: the same decisions, checked by sha256. If the crash was a fault in
   the scoring code, its repair needs the quant's note; every other part of the key must be unchanged.

## 11. Open before the freeze
**Built and tested:** folds, weights, embargo, generator, ledger rounds, saved decisions, qualification, keep test,
nomination, Holm, the test_old lower bound.

**For the quant to rule on:**
1. **C5 at 1d.** Read literally ("a column untestable at 1d is masked at 1d only") every own-bar column at 1d would be
   masked and 1d would train on almost nothing. Proposed: leave groups A, B, C and F unmasked at 1d, because C5 protects
   serving and 1d is report-only; a 1d model is never served before parity is shown.
2. **Leaf size.** v1's LightGBM `min_data_in_leaf` 50 counts cells, and one event has up to 180. With equal weight per T one
   1d event weighs many times a 15m event and can fill a leaf alone. Keep v1's 50 or fix a floor in events now?
3. **The keep test per learner,** as in section 6, or one decision for both?
4. **"Kept net > 0"** is read as the point estimate, with lower bounds only on the three controls, as the ruling is worded.
5. **The combination table** describes the retained configuration of each learner, on training rows only.

**Mechanical, after the ruling:** freeze the card; put its commit in the label spec and rebuild the labels (about 6 minutes;
features do not change); pin the card and label hashes; prefix leg on 500 events per T; the full rehearsal; K on a fresh
registry copy, booked by the evaluator.
