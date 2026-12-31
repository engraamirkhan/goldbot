# Ruling 2026-12-31: reclaimed accounts in the monthly review

Finance-auditor. Settles finding `MONTHLY-RECLAIMED-ACCOUNTS`. Applies to `goldbot/ops/monthly_review.py` and to rebuilds.

**A month without broker reads is never "reconciled". December stays unreconciled and flagged. A later full month with
no box is shown as "not tied out", without a flag, only when every condition in section 2 holds. Anything else flags.**

Terms. **Record:** the account's row in the reclaim record (`goldbot.ops.reclaim`); **marked:** its time, written by an
operator after the loss, so not the time of the loss. **Last read:** the account's newest balance snapshot of any date.

## 1. The month of the reclaim (December 2026)
Status `unreconciled`, one flag per account, as the code does today. While the record stands and was marked in the
month, the reason about uncovered days ends with "; broker box recorded as gone on 2026-12-21". It never removes the reason.

## 2. A later month with no box
Status stays `no_data`. No new status value: an older release must still read the row after a rollback. A new
optional field on the tie-out (marked time and last read time) carries the reading "box gone". It is set, and the
account raises no flag, only when ALL of these hold:

1. The account's mode is `demo`. Real money, or a mode not recorded, always flags.
2. The record is readable, stands at the build, and was marked at or before 00:00 UTC on the 1st of the month.
3. The account has a last read. It is before the 1st and before the marked time, so no read of any date follows the mark.
4. No daily ledger report is dated in the month.
5. The last read was flat: margin zero and equity equal to balance.
6. No closed record, learning close, unpriced close or balance deal (credit included) is dated after the last read.
7. `orders_<account>.json` exists and is readable, `open`, `closing` and `records_lost` are empty, and every order in
   `sent` is settled: filled, rejected or unfilled. (Amended the same day after code review: a box can die mid-order.)
8. No exploration or probe row sent after the last read has a position and no exit, or no answer at all (no fill, no
   definite reject, no look-up result; same amendment, it also covers the symbol books). An older one does not break the
   rule, because the flat read outranks it. It is counted in a note.
9. The trade sources were all readable (no `learning_errors`, no unreadable closed-trade line).

If one fails, the account flags as `no_data`: today's reason plus the first failed condition in words. All nine hold today.

## 3. Record problems and rebuilds
| Case | Reading |
|---|---|
| Record unreadable | No account gets "box gone". Each account that is not reconciled flags, with "the reclaim record cannot be read". An account that ties out is not affected. |
| Missing, cleared, or its cause not recognised | No excuse: `no_data` flags. |
| Marked again later | The new time counts, so that month flags once: the safe direction. |
| Record stands but a read follows the mark | Ordinary tie-out, plus the note "reclaim record still standing: clear it" on Telegram, for months that end after the mark. An old record can never excuse a second loss (condition 3). |
| Rebuilt in the month | Ordinary tie-out. The opening is the last read before the reclaim, never the first one after the rebuild. |
| `rebuild-monthly-review` of a "box gone" month | Judged on the record as it stands that day. After a clear or a new read it flags. |

**First month after a rebuild.** It may read reconciled only if the balance ties from the last read before the reclaim
to the month's closing read, with the same login fingerprint and currency, no baseline deal, and the usual tolerance.
Whenever a trading day lies between the opening read and the 1st, the verdict must show it, also in the public issue:
"reconciled from 2026-12-20 (no broker reads in between)". A new login flags once, and the old balance is then closed as
never verified. After 31 days without a read the daily ledger starts a new baseline, so this tie-out is the only
check across the gap. Limit: a deposit and an equal withdrawal inside a longer gap would not be seen.

## 4. What is shown, and the reminder
- **Every month:** "not tied out: broker box gone (recorded 2026-12-21), last balance read 2026-12-20, not verified
  since". The public issue shows dates only, never an amount. The owner's Telegram adds the last balance.
- **Headline:** with any "box gone" account, title, message and issue say how many accounts tied out, for example
  "ok, 0 of 3 accounts tied out". A bare "ok" would read as a pass. The title keeps its `issue_title` prefix.
- **Reminder:** the March, June, September and December reviews raise ONE flag for all "box gone" accounts together: "last
  balance not verified since <oldest date>: <accounts>; rebuild, verify or retire them". First: the run of 2027-04-01.

## 5. Tests required
1. December: marked mid-month, reads to 12-20: unreconciled, one flag, days and record date named.
2. January, all conditions met: `no_data`, field set, no flag; neither "reconciled" nor "unreconciled" in the account's line.
3. Each condition 1 to 9 broken alone: flags and names it. Marked at 00:00:00 on the 1st passes, one second later flags.
   A close after the last read but before the 1st flags.
4. An open trade row older than a flat last read: no flag, one note.
5. Record unreadable, missing, cleared, unknown cause: each flags; a reconciled account beside it stays reconciled.
6. An old record with a later read, then a month without reads: flags.
7. Rebuild in the next month, tied: reconciled "from" the old date. Not tied, new login, new currency, baseline deal: each
   flags. A box lost again in that month: flags the uncovered days.
8. Issue: no amount and no share of a balance for a "box gone" account; Telegram: balance and date. Headline counts in both.
9. March: exactly one reminder flag for three accounts. January and February: none. No "box gone" account: none.
10. A new flag on one account still flags the review while the others read "box gone". A stored row without the new
    field still loads, and a rebuild of it finds nothing new.

## Evidence (brain, read-only, 2026-12-31 12:35 to 12:50 UTC)
- All three records are marked 2026-12-21 11:10 UTC. The boxes stopped at 08:46 to 08:48 (incident 2026-12-21), 2 h 22 min
  or more earlier. Both fall in December, so the rule gives the same answer with either time.
- The last reads are 2026-12-20 23:25 UTC, flat on all three. The engines' records run to 12-21 08:45 with nothing open.
- Today's tie-out code gives December unreconciled on all three, only for the 8 uncovered trading days from 12-21 to
  12-31. To 12-20 the money ties within tolerance (11, 393 and 40 trades). January reads `no_data` on all three.
- icm-probe has one trade row, sent 2026-11-04, with a position and no exit (`ORPHAN-BOOK-CLOSE`). Condition 8 allows for it.
