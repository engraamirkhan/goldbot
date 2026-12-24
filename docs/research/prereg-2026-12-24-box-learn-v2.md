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
- C5 parity for the other groups at 1d runs before the freeze; a column untestable at 1d is masked at 1d only.
- Real breaks, 2003-05 + 2010-17: 15m 86,450, 1h 19,398, 4h 5,076, 1d 921. Under section 3, 15m and 1h train on 62,747
  and 14,459.

## 5. Models and configurations of round 2
- Learners: the v1 NN and LightGBM, one shared model over the four T.
- **Equal total loss weight per T in every training fold,** real rows equal within a T. Fixed here, not tuned: 15m would
  otherwise carry about 77 % of the weight.
- **C0:** v1 learners on the v2 data. **C1:** C0 plus synthetic rows (section 6).
- NN feature jitter is a separate configuration and is not in round 2.

## 6. Synthetic rows (C1)
- Generator: bar origins shifted by +1/2/3 h (4h) and +4/8/12/16/20 h (1d), then the same candidate, feature and label
  code on the real minutes. None for 15m and 1h. No resampled path, no perturbed price.
- Total weight per T x training year: 0.5 x that year's real rows, spread equally, inside the T's equal share.
- The ruling's section 6 conditions 1-8 apply, each with a test. Scalers, selection, C_best, early stopping,
  thresholds, scoring, controls and bootstraps use real rows only.
- Kept only if C1 beats C0 on 4h by the ruling's keep test.

## 7. K
Round 2 books at most 17 rows: C0 8, C1 8 (2 learners x 4 T each), combination table 1 (`k_eff` 40, descriptive). The
evaluator books them on a fresh registry copy after the freeze and signature. The line's cap is 52.

## 8. Stopping, nomination and final reads
As the ruling's section 4, unchanged: at most 3 rounds with 2 new configurations each, none after 2027-03-31; futility
after round 3; one nomination for the whole line among 15m/1h/4h; the 2018-25 veto, then the final test once at p <= 0.05
with Holm across nominated T. Failing either ends the line.

## 9. 1d
Trained and reported alone. No verdict, no nomination, no sealed read, never pooled into one. A flat result is
"underpowered", never "no edge".

## 10. Execution rules
Before booking, in the exact worktree, environment and commit of the read: the lock-file hash is recorded and the whole
read path runs on permuted labels, every T and both learners, to exit 0. Decisions are saved before scoring and a failed
save is fatal. The look is spent by the `scoring` ledger row, not by the start. Leak legs print booleans only. Mains
power, with a measured time estimate.

## 11. Open before the freeze
1. Folds, per-T weights and embargo in the fit code. 2. The shifted-origin generator and its tests. 3. The `scoring` row
and fatal save. 4. C5 at 1d. 5. The test_old lower bound of 2008-02-01 enforced in code. 6. v2 label, pool and card
hashes pinned. 7. Power per T. 8. Quant signature.
