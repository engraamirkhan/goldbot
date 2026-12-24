# 2026-11-04 to 11-19: vantage-demo ran on a gold quote up to 105 minutes old, nine nights

Status: open (fix shipped; the proof on a live box waits for a rebuild, SRE-VANTAGE-STALE)
Severity: S1 (software exits were delayed; entries blocked; demo account, broker-side stops stayed in place)
Author: sre, written 2026-12-24 (finding SRE-PM-VANTAGE-QUOTE; the 24 h rule was missed by five weeks). Reviewed by: not
yet reviewed.

## Summary
From about 23:15 to 01:00 UTC on nine trading nights, the vantage-demo engine worked from an old gold quote. A closed
dollar index held back the batched quote read for every symbol. Entries were refused, and three gold time exits closed
46 to 90 minutes late. An alert went out every night, and nobody acted on it for two weeks. PR #412 fixed it on 11-19.

**Two corrections to earlier accounts.** The finding dates the start to 11-09, but the first night was 11-04. PR #412 and
the 11-20 audit say the warning was never sent, but the alert log shows it was.

**Evidence limits.** The MT5 box and its logs are gone. [H] is the brain's alert log (one row per message sent), [A] the
account's trade records, [D] the deploy record, [Q] the engine's data-quality records. "Secondary" is a written account.

## Impact
- **Nights:** 11-04, 11-05, 11-09, 11-10, 11-11, 11-12, 11-16, 11-17 and 11-18 (the evening each began) [H]. That is
  about 1 h 45 min a night. The two Sunday nights, 11-08 and 11-15, show no such alert; why is not established.
- **Exits:** three gold time exits on vantage-demo closed late, just after the freeze ended [A]. Due times are the hold
  plus the 1 h daily break, a rule every other time exit in the period follows to within 2 min:

  | Due | Closed | Late |
  | --- | --- | --- |
  | 11-13 00:00 | 01:00:53 | 61 min |
  | 11-13 00:15 | 01:01:05 | 46 min |
  | 11-16 23:30 | 11-17 01:00:17 | 90 min |

  On icm-demo the matching trades due at 00:00 and 00:15 on 11-13 closed within 2 s of time [A]. The money effect was not
  measured. Whether any stop or trail was moved late is not established.
- **Entries:** refused while the quote was stale. How many would have been taken is not established.
- **Safe throughout:** the stops and targets resting at the broker; several positions closed on them during the freeze
  [A]. No real money.

## Timeline (UTC)
| Time | Event |
| --- | --- |
| 11-02 14:17 | `5398c0a7`: the engine reads all symbols' quotes in one batch, starting from the oldest symbol's last tick |
| 11-04 13:50 | Deploy of `b14bcc1f` [D], which carries `b02e0821`: ten instruments added on vantage-demo, among them the dollar index USINDEX |
| 11-04 23:21 | First sign and first alert: `engine:vantage-demo`, on Telegram and the dead man's switch; recovered 01:09 [H] |
| 11-05 to 11-17 | The same alert on seven more nights, recovering between 01:06 and 01:37 [H] |
| 11-16 23:20 | Alert reasons are now stored; this one reads "data-quality error (stale feed): entries blocked" [H] |
| 11-18 23:21 | Ninth night [H] |
| 11-19 04:21 | Diagnosed by then: the fix `aa9a046f` is committed. Who found it, and from what, is not established |
| 11-19 06:42 | Resolved: PR #412 (`7954e8da`) deployed to the brain [D] |
| 11-19 23:15 to 01:00 | First night with the fix: no stale-feed alert [H], and normal bar records again [Q] |

## Root cause
**Technical.** `QuoteFeed.refresh` asked the bridge for ticks since the oldest "latest tick" of any symbol. USINDEX has no
ticks from 21:59:59 to 01:00:01. Its last tick therefore pinned the start of the read for three hours. The bridge returns
at most 2,000 ticks per symbol, oldest first. After gold reopened at 23:00, its first 2,000 ticks filled the batch by
about 23:15, and each read then returned the same old ticks until the index reopened. (Mechanism from the pre-fix code and
the reproduction test in `tests/test_quotefeed_since.py`; the box's own tick log is gone.)

**Why the process let it through.**
- No test had one symbol closed while another traded.
- No check compared a new instrument's session with the others when the ten were added.
- The alert was one of many. The 11-20 audit counted 291 alert rows in 14 days and judged about 63% of them noise
  (secondary). This one recovered by itself each night and said "market closed ... stale feed", which reads as harmless.

## Detection
The check worked on the first night, about six minutes after the freeze began. The response failed: an alert at the same
time on nine nights never became a finding. A repeat at the same hour on a second or third night should open one.

## Recovery
Each night the freeze ended when the index reopened. The permanent fix needed only a brain deploy. If it recurs,
`quote_age:<account>` names the symbol and age (docs/RUNBOOK.md, `quote_age`).

## Prevention
| Item | Type (check / test / runbook / decision) | Where | Status |
| --- | --- | --- | --- |
| A closed or quiet symbol no longer sets the start of the read, and a backlog batch is replaced by the newest quote | code + test | `QuoteFeed`, goldbot/engine/books.py; tests/test_quotefeed_since.py | shipped (`aa9a046f`, `6c1a89a4`, PR #412), present in today's code |
| `quote_age:<account>` warns on Telegram when a traded or held symbol's quote is stale in its open session | check + test | goldbot/ops/checks/engine.py; tests/test_health_quote_age.py | shipped (PR #412). It fired on icm-probe on 11-26 [H], for a different fault |
| Proof on every account by the nightly reconcile and `quote_age` | check | SRE-VANTAGE-STALE | open (sre, 2027-01-15); it needs an MT5 box, and none exists |
| Fewer deploy-caused alerts | check | goldbot/ops/deploy_window.py | shipped (`b0a32c0c`, SRE-ALERT-NOISE) |
| An alert that repeats on three days opens a finding by itself | check | not built | open, no finding yet: proposed to the program-director (sre) |
| A session-overlap check when an instrument is added to an account | test | not built | open, no finding yet: the code fix removes this fault, the check would catch the class |

## Lessons
- **Went well:** the clean-data rule blocked entries, and the broker held the stops.
- **Did not:** "alerted" was not the same as "handled". Later write-ups then said no alert was sent; the log says otherwise.
- **Lucky:** a demo account, and only three exits fell due inside the freeze.
