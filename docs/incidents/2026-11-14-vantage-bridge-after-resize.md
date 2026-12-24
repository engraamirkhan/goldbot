# 2026-11-14: the vantage-demo bridge did not come back for 17 minutes after a planned box resize

Status: open (why the restart was slow is not established; the resize tool is not in the repo, see Prevention)
Severity: S2 (one demo account's bridge down on a Saturday, market closed; no trading impact)
Author: sre, written 2026-12-24 (finding SRE-PM-1114-VANTAGE; the 24 h rule was missed by five weeks). Reviewed by: not
yet reviewed.

## Summary
On Saturday 11-14 at 17:48 UTC we resized the vantage-demo box, which reboots it. The bridge answered again at 18:05,
after 17 minutes, against a 10-minute limit in the script and 3 minutes on the icm-probe box that morning. The outage ended
that evening. **It did not spill into the Sunday open**, as the finding's title says.

It is not the icm-probe outage of the same day
([2026-11-14 icm-probe](2026-11-14-icm-probe-latched-login.md)).

**Evidence limits.** The box and its logs are gone. [J] is the brain's journal, [H] the brain's alert log, [O] the
operator's script log, [A] the account's trade and decision records.

## Impact
- vantage-demo had no bridge from 17:48:39 to 18:05:39 [J]. The market was closed, and the account had 0 open positions
  when the script checked at 17:47:30 [O]. No trading was lost.
- **The "3,313 minutes, into Sunday's open" figure is wrong.** The 11-20 audit measured from the 17:54 alert to the next
  row that said only "recovered", on 11-17 01:07. The real recovery is at 18:14:25 on 11-14, in a row that mixes one new
  alert with two recoveries [H]. The 11-17 row ends a separate alert, the
  [nightly stale quote](2026-11-04-vantage-nightly-stale-quote.md).
- On Sunday evening the engine logged no bridge error from 21:30 to 01:10 [J] and recorded gold decisions from 23:45 [A].
- A second, short outage came on Sunday 11-15, 02:12-02:17, market closed [J]. Its cause is not established.

## Timeline (UTC)
| Time | Event |
| --- | --- |
| 17:47:28 | The resize script starts: market closed, 0 open positions [O] |
| 17:48:36 | The resize is sent; the provider reboots the box [O]. First engine error 17:48:39 [J] |
| 17:51:18 | The box runs again after 165 s [O]. The brain's tunnel reconnects, but nothing listens on the bridge's port [J] |
| 17:54:10 | Detected: `bridge:`, `engine:` and `tick_errors:vantage-demo` on Telegram; dead man's switch at 17:54:15 [H] |
| 17:58:35 | The script gives up at its 600 s limit: "bridge not answering ... ROLL BACK" [O] |
| 18:05:35 | Last refused connection [J] |
| 18:05:39 | Mitigated: `bridge ok` [J] |
| 18:06:44-18:06:51 | The port refuses connections again for 7 s [J]; why is not established |
| 18:14:25 | Resolved: `bridge:` and `engine:vantage-demo` recover [H] |

## Root cause
**The trigger was our own change:** the resize, made to end the CPU shortage behind the 11-12 to 11-14 slowdowns (BACKLOG
256), rebooted the box. **Why the bridge took 14 more minutes to listen after the box was up is not established.** The box's
journal, which would show the terminal's start and login, is gone.

**Why the process let it through.**
- The two boxes were resized with an operator's script outside the repo. It had limits and gates, but no test and no CI.
- Its limit was 10 minutes, and its only answer to a slow start was "roll back", which reboots the box again.

## Detection
By `bridge:vantage-demo`, 5.5 minutes after the bridge went down, within the 6-minute objective. The script saw it too.

## Recovery
What brought the bridge back at 18:05 is not established. The script's log ends at 17:58:35 and has no rollback entry, so
the prepared rollback was not run through it. Whether the box kept its new size is not established either. The documented
steps are docs/RUNBOOK.md "Terminal down" and the cold-restart test of the saved login.

## Prevention
| Item | Type (check / test / runbook / decision) | Where | Status |
| --- | --- | --- | --- |
| `bridge:<account>` FAILs and pages after 5 min without an answer | check | goldbot/ops/checks/bridge.py | already in place; it worked |
| The record of a bridge outage is created private, so an outage no longer fails preflight (found the same evening, when it rolled back the icm-demo box move) | code + test | goldbot/db/connection.py | shipped (`1f9237fd`, PR #396) |
| Bridge port wait of 30 s, then a loud exit | check + test | goldbot/execution/bridge.py | shipped (`1830bec4`, PR #421). It may not apply here: a held port is not shown for this outage |
| CPU steal on the MT5 boxes visible on the brain | check | docs/backlog.d/256-mt5-box-cpu-steal.md | open: the check reads only the brain today |
| Reboot-to-first-answer time measured on every rebuilt box, before it trades | test | RUNBOOK "Cold-restart test", rebuild readiness check | open: do it with BRIDGE-BIND-10013, which already asks for the restart time. No box exists |
| A resize or reboot of an MT5 box runs from a reviewed script in the repo, with the measured time as its limit | runbook | not built | open, no finding yet: due only when a box exists again (sre) |

## Lessons
- **Went well:** done on a Saturday, one box at a time, with a check for open positions first.
- **Did not:** the first box took 111 s from boot to its first answer, against the script's own 60 s target. That was a
  warning, and the next box was changed the same day.
- **Rule:** an outage length is read from the check's own recovery, not from the next row of the alert log.
