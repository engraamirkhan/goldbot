# Addendum 2026-12-30: rulings on the readings the cohort note leaves open

Adds to `note-2026-12-24-g3-cohort-basis.md`, which stands unedited. Finding COHORT-EXECUTION-READ, script
`scripts/research/cohort_execution_read.py`. Written 2026-12-30, before any result of this read was computed: only the
script's row counts have been run on the real stores. The rulings are the quant-reviewer's; the data-engineer wrote
them down. K 0.

## Rulings
1. **Interval: CHANGE.** The day-clustered 95 % interval is `cost_of_record.day_clustered_ci`: the mean plus or minus
   t(G-1) times the wider of the CR1 and CR2 errors over G opportunity days (22:00 UTC). The day is the send day for
   entry slippage, cost per fill and the gap, and the exit day for exit slippage and stop overshoot. A one-day cell has
   no interval. The percentile bootstrap (83 to 91 % coverage on 9 to 14 unequal days) and the normal interval are
   rejected for under-coverage. The interval is descriptive only.
2. **`explore_sample` fills: ACCEPT.** The seven RBR15 fills of this evidence class are kept. The note defines the rows
   by account, arm, `taken = 1` and closed.
3. **A stop exit with no recorded fill price: ACCEPT.** The one such fill (Z3D, adopted) is left out of overshoot, as in
   cost_of_record.py. Its exit leg is also left out of exit slippage, because the note bars initial-stop exits there;
   cost_of_record.py itself would keep that leg. The fill is counted in both places.
4. **`trusted`: ACCEPT.** It is the cost_of_record.py test on all gold stop exits of broker icm (icm-probe and icm-demo)
   in the window. When false, it labels overshoot and the overshoot part of cost per fill as a demo artefact. It removes
   no figure.
   With fewer than 20 stop exits (`MIN_STOPS_FOR_TRUST`) it reads "not tested".
5. **Stale quotes: ACCEPT.** The stale-quote rule is not applied. It could touch only the 46 exits that are neither
   initial stops nor targets. Its effect is unknown, and the report says so.
6. **Moved stops: ACCEPT.** A stop exit more than 0.50 USD better than the initial stop is not overshoot. Its leg is exit
   slippage of kind "stop".
7. **Tier-1 column: ACCEPT** for cost per fill too. Its sides carry no 30-fill floor, show their own n and are never
   quoted as a cell figure.
8. **Window: ACCEPT.** `sent_utc` in [2026-11-24, 2027-01-15) UTC.
9. **Epoch: ACCEPT.** A missing epoch tag reads as capped. The 48 untagged fills end on 11-25 at 13:05 UTC and the 516
   tagged ones start at 13:32 UTC. Any other tag is excluded and counted.
10. **Four rules that matched zero rows: ACCEPT.** A non-positive spread is a quote error; an exit stamped while the
    market is closed is a missing cost part; a fill with several exit legs has no single exit part; an r2 label that
    never entered counts as 0 R.
11. **Held-out rule: ACCEPT.** The nightly learner's in-memory held-out rule is left out. On the snapshot it finds nothing.
12. **r1: ACCEPT.** It is shown only on r2 pairs that also have r1, with its own n, and decides nothing.

## Limits of the approval
- It applies only to inputs sha256 `f40b3bd90332825a10bc3281cdb0a2d709265f06590f5230099a9df26f52353e`, as the counts
  mode prints it.
- The asia 1m cells hold exactly 30 fills. No later change may alter that count.

## Added limit of the data
The engine's deal reader (`goldbot/execution/deals.py`) takes a commission missing on only some of a position's deals as
zero, so a stored commission could be understated. The report states this and counts the fills with zero commission.

## What had been seen before these rulings
- **Quant-reviewer:** per-arm mean fill R of S1B and Z9D and one vantage P&L, in the 2026-12-11 disclosure. No figure by
  cell. Also the pre-cohort ICM cost per oz of control fills quoted in `cost_of_record.py` comments, and the disclosure's
  shifts in mean fill R without window fills. Seen after the rulings, while re-checking the merge: per-arm fill R, P&L or
  twin figures of most cohort arms in removed comments of config/exploration_arms.yaml, among them the fill-versus-label
  gap of Z9D and fill and label R of RBR15 and Z10D. Any further judgement call on this read goes to a reviewer who has
  not seen them.
- **Data-engineer (author of the script):** the same 2026-12-11 disclosure, which quotes mean fill R for some arms. Of the
  cohort's rows, the script's counts, and small queries on tags, dates, evidence class, exit type and which fields are
  missing. No price, cost, slippage, R or P&L of a cohort row, and no figure by cell.

## Signatures
- Quant-reviewer: SIGNED 2026-12-30 on the script at 3082a61b886c6349fb5725f513826599e8297920 (blob 4d089044), inputs
  sha256 f40b3bd90332825a10bc3281cdb0a2d709265f06590f5230099a9df26f52353e, rulings 1 to 12 with the "not tested" reading,
  the in-memory read-path check of counts mode, and the holdout refusal. K 0. Not blind at arm level: after the rulings,
  while re-checking the merge, I saw per-arm fill R and P&L of cohort arms in removed comments of
  config/exploration_arms.yaml, including the fill-versus-label gap of Z9D and fill and label R of RBR15 and Z10D. No
  figure by cell, and no cohort USD slippage, overshoot or cost per fill, was seen. No ruling was changed afterwards.
