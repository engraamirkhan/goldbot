# Pre-registration: `box-learn-v2`. Box break+close on 15m, 1h, 4h and 1d: tuning rounds on history, one final test

**Status: FROZEN 2026-12-24, signed below. No K booked and no fit on real labels run.** Successor of `box-learn-v1`, closed NOT_READY
on 2026-12-24 (execution failure, not read). Binding ruling: `ruling-2026-12-24-box-learn-rounds.md` ("the ruling").
Where this card is silent the v1 card and errata 1-44 apply; where they differ from the ruling, the ruling wins.
The quant review of 2026-12-24 (SIGN WITH CHANGES, 10 changes) is built in; section 11 lists its rulings.

> **Signed: quant-reviewer, 2026-12-24, outcome-blind.** Card and code reviewed at 9af87716. Valid only with the LightGBM planted leg at `min_data_in_leaf` 3,600 caught in C0 and C1 on rehearsal labels. No K is booked before the label rebuild, the pinned hashes, the prefix leg (500 real, 100 synthetic per T), the full rehearsal at the read's commit and a fresh budget count.

**Planted leg, 2026-12-24:** LightGBM at `min_data_in_leaf` 3,600 on rehearsal labels: caught in C0 and in C1. The condition holds.

## 1. Owner's directive (2026-12-24)
- "keep traiing the models on historical data until the models are optimized for winning trades"
- "for 15 min, 1hr , 4hr and daily"
- "use synthetic data to have enough data for traniing"
- "just use best judegmen and go ahead"

Read as: maximise net profit after costs per candidate, in ATR of T, a skipped break counting 0. Win rate is reported
beside its break-even rate and is never the objective.

Recorded in `config/owner_decisions/2026-12-24-box-learn-rounds.md`.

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
  300. The parity check has only ever covered group D, at any T. They stay in for research; **no model is served at any T
  until groups A, B, B', C, C', E and F pass parity there.**
- **At 1d 38 columns are masked:** the 37 of group D and `tier1_event_2h`, missing on every 2003-05 row and on almost no
  2010-17 row, a marker of the era like group D. At 4h it stays, with the same pattern.
- `room_htf_box_atr` and `box_pos_atr_k1` are missing on every 2003-05 1d row and on about half the later ones. They stay.
- **1d bars include short Saturday bars:** 44 of the 748 breaks of 2010-17 are decided on a Saturday. A hold of 10 bars is
  therefore a little under two trading weeks.
- Real breaks, 2003-05 + 2010-17: 15m 86,450, 1h 19,398, 4h 5,076, 1d 921. Under section 3, 15m and 1h train on 62,747
  and 14,459.

## 5. Models and configurations of round 2
- Learners: the v1 NN and LightGBM, one shared model over the four T, v1 hyperparameters but one: LightGBM's
  `min_data_in_leaf` is **3,600** cells instead of 50, in selection too. An event has at most 180 cells, so a leaf holds at
  least 20 events. With equal weight per T one 1d event of fold 2012 weighs as much as about 46 of 15m, and 50 cells
  would let it own a leaf. No extra K: nothing has been scored. If the planted leg fails in rehearsal the quant rules.
- **Equal total loss weight per T in every fit** (selection, NN, LightGBM, NN early stopping). The unit is the loss cell, a
  feasible and labelled template of a row; real cells weigh the same within a T; the mean weight is 1. Fixed here, not
  tuned: 15m would otherwise carry about 77 % of the weight.
  Measured cost on made-up data at 60 events per T and year, at a leaf size of 20 cells, not the card's 3,600: the planted-leak z falls from 2.8 to 1.8 on average; at 100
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
- **Point in time on real data:** 100 seeded synthetic breaks per T are rebuilt from the minutes known at their decision,
  bit-identical, as the 500 real ones are; the fill check covers them too.
- **Overlap, never a sample size:** 91 % of real 4h and 94 % of real 1d breaks of 2010-17 have a same-side synthetic break
  within one bar. Purge, embargo and real-only scoring cover it; early stopping may run slightly long.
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
- The ledger holds the nominee, and only the candidate of its round's verdict can be nominated. The final reads refuse any
  other. The veto is computed in code (net > 0, better than C_rand, net > 0 over 2021-22, on every nominated T) and its
  result is a ledger row; test_old stays shut unless it passed.
- **Both final reads take the whole window:** the events must match the count and id sha256 of the candidate build's
  manifest, both kept in the ledger, and the results must be one row for each of them.
- When nominating, the evaluator states the comparison across every scored round.
- **Before any nomination** the final reads get their own rehearsal on made-up labels, with decisions saved before scoring.
  Until then a crash of the confirm read leaves test_old shut.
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
**The key** covers the commit, the spec, the code and the sha256 of the lock file and of every input file. The registry is
hashed in the booking but not in the key, because it may grow.
**One ledger of record,** fixed by path and by the rows it held when v1 closed. A copy or a new file is refused.

**Rehearsal first,** enforced: `read` needs a completed rehearsal of the same commit, lock file and inputs. It runs the whole
path, every T, both learners and configurations, to exit 0. Its labels are moved between events within T and
feasibility class, then each event's net gets a random sign: moving alone would leave the real averages visible. It
writes that it completed and how long it took, no statistic.

1. The round is started under its key. A crash from here to step 3 may be rerun under the identical key.
   A repair before the look starts a new key: a `superseded` row and a committed note signed by the quant, 0 K. The note
   names the full key it gives up, every changed input and the reason. A note works once.
2. Leak legs (booleans only) and fits. **A failed leak leg is NOT_READY:** it closes the key, no look is spent, and it goes
   to the quant.
3. The decisions are saved and read back; a failure stops the read. Then the `scoring` ledger row spends the look.
4. Scoring, the verdict file, and one `verdict` row per round.
5. After a crash in step 4 only `rescore` is left: the same decisions, checked by sha256, on inputs identical to the booked
   ones. A repair may touch the scoring code alone; the reading rules (`verdict`, `keep_test`, `nominee`) and every constant
   are compared and must be unchanged. So must the bounds and controls (`cluster_bound`, `cluster_bounds`, `c_rand_draw`,
   `perm_expectation`, `_val`, `policy_value`): a repair of those needs a new ruling. It needs a committed note, signed by
   the quant, with the full key, what the crash showed, every changed line and that no formula changed. A note works once;
   its sha256 goes in the ledger. After a crash behind the verdict row only the combination table is written.

## 11. Quant rulings of 2026-12-24 on the draft
1. **C5 at 1d:** the other groups stay unmasked, `tier1_event_2h` is masked at 1d (section 4). Amends the ruling.
2. **Leaf size:** 3,600 cells (section 5).
3. **Keep test per learner:** yes.
4. **"Kept net > 0"** is the point estimate, with its lower bound printed beside it.
5. **Combination table:** the retained configuration of each learner, labelled "in-sample, training rows", `k_eff` 40.

**Before the freeze:** the quant re-checks the 10 changes.
**After it:** the card's commit goes in the label spec and the labels are rebuilt (about 6 minutes; features do not change); the
card and label hashes are pinned; prefix leg on 500 real and 100 synthetic breaks per T; the full rehearsal; the budget
recounted on a fresh registry copy; the evaluator books K.
