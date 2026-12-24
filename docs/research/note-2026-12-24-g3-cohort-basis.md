# Evaluator's note 2026-12-24: the basis of the icm-probe cohort read, and its place in G3

Status: signed by the evaluator, 2026-12-24. K 0. Owed since 2026-12-21 under EVIDENCE-AT-LOAD, so three days late.
It fixes a basis before the read. It computes nothing and changes no signed rule.

**Ruling.** The register asks me to record that "the G3 read of the icm-probe cohort is decided on replay data". I decline: the
signed texts do not allow it. Two different reads share the date 2027-01-15:
1. **G3 (kill or continue)** has no cohort read. The cohort cannot count for or against it, on fills or on replay.
2. **The cohort's own execution read** is decided on its **frozen broker fills**, each paired with the replay label of the
   same candidate. Replay is the comparator, never a substitute for a missing fill.

## Why
- **G3 card** (`prereg-2026-11-26-g3-read.md`). G3-A lists the ten cohort arms as "not eligible", because a raw re-read against a twin is
  a re-test. G3-C says cohort fill P&L is "reported next to" the verdict and never counts. G3-D bars any new route after 2026-11-27.
- **Replay's only way into G3 was route B:** an sr-v2 model ACTIVE after the 2027-01-10 run. The 2026-12-15 focus ruling closed sr-v2, so
  the 01-03 and 01-10 runs will not happen. Refitting now on stored replay rows would be a new route, not a late run.
- **Cohort card** (`prereg-amendment-2026-11-24-demo-learning-cohort.md`). Its metrics are cost per fill, slippage per leg, stop overshoot
  and mean(label_fill_r - label_sim_r). Each needs a broker fill, and a replay-only row has none. The card also says: "Any edge read
  is a new card with its own K."
- **The stop and the reclaim change the count, not the basis.** The fills ended a week before the boxes went on 2026-12-21.

## The cohort read: population and dates
- **Reader and date:** the research-director, once, by **2027-01-08** (focus ruling section 2). This meets the card, which says
  before 2027-01-15. The evaluator checks it. If it is not done by 2027-01-15 it is recorded as "not read", with no extension.
- **Rows:** account icm-probe; arms RBR15, Z3D, Z1P, Z9D, Z10D, S1A, S1B, F1A, Z2P, Z5P; `taken = 1`; closed.
- **Registered window:** since **2026-11-24**, until **2027-01-15**. The last fill was on **2026-12-14** (20:01 UTC, focus ruling
  section 5), so the sample is final. It is not topped up from replay, another account or a rebuilt box.
- **Epochs, never pooled** (`prereg-amendment-2026-11-26-cohort-unlimited.md`): *capped*, from 2026-11-24 to the flip; *unlimited*,
  after it. Each row's `limits_epoch` tag decides, not a calendar date. The flip was committed on 2026-11-25, so expect few capped fills.
- **Cells:** session x order type x timeframe, within one epoch, at least 30 fills each.
- **Replay label:** r2, because the card's Purpose defines the labels as "the r2 replay of every candidate". The stored column
  `label_sim_r` holds r1 (a flat slippage prior), so r1 is shown beside r2 and decides nothing. The fill label is `label_fill_r` (v1).
- **Reported with each cell:** fills, days and a day-clustered 95 % interval (descriptive; the card sets no pass threshold), and the
  tier-1 in/out-of-window column of the 2026-12-11 disclosure.

## Excluded rows (each group counted in the read)
- Replay-only rows of the ten arms, including all recorded after an arm stopped sending; and every LC*, F1C, RBRC15 and S0 control row.
- Every vantage-demo row (its cohort ended 2026-12-06), and on icm-probe GD1P, RBR15RL, BXL*/BXLC*, cost probes and any other arm.
- Unlimited-epoch fills where `evidence_exclusions.unlimited_market_state` is true (this includes unread market state), and rows
  already void or quarantined under the standing rules. No row is dropped by hand.
- **Kept:** the pre-change tier-1 window fills (2026-12-11 disclosure), and the fills sent while EVIDENCE-ONLY-ORDERS was breached. The
  breach is a compliance cost. Removing those fills now would be selection after the fact.

## Not readable
- A cell with fewer than 30 fills after exclusions. It is not rescued by pooling epochs, sessions, order types, timeframes or brokers.
- For the gap metric, a fill without both labels is left out and counted. The 30-fill floor applies to the pairs that remain.
- An epoch or metric with no readable cell is reported "not readable". That is neither a pass nor a fail, nor evidence of low cost.
- **Limits on what is readable:** the fills are a selected subset, and arms left the sample at different dates because of their results. r2 is
  charged from the broker's own fills, possibly these ones, so a small gap is partly built in. Demo fills do not prove real-money fills.

## Consequence
- **For G3: none.** It is read as signed on 2027-01-15 12:00 UTC (data cutoff 2027-01-08 21:00 UTC). Route A closed empty and route B's
  runs are missing, so G3-D gives **MAINTENANCE** from 2027-01-16 00:00 UTC. ADR 0125 (Consequences; section 8 leaves G3 unchanged) and the
  CTO and research-director rulings of 2026-12-21 agree. No cohort result can move it, and box-learn runs only under the owner's override.
- **For the cohort: it ends**, whatever the read shows. Renewal is stopped by G3-E, and no arm passed the self-retrain to fold into.
- **Use of the read:** descriptive execution cost only. It never supports an edge, promotion or real-money claim. The focus ruling meant it
  for box-learn-v1, now closed NOT_READY. It can reach box-learn-v2 only if that card names it before its freeze.
- **For EVIDENCE-AT-LOAD:** this note discharges the evaluator's item in corrected form. The row's other items stay open.

## What I had already seen
I ran no query. The documents I read quote cohort results: P&L, mean R and twin comparisons for several arms, and weekly loss totals. I
saw no cohort figure for slippage, overshoot, cost per fill or fill-minus-replay gap, which are the metrics of this read. The basis
comes from texts signed before this note. The r2-over-r1 choice is my reading of an ambiguous card, made without seeing either gap.
