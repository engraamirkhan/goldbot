# 2026-12-06: a broker MT5 build push looped both ICM terminals for 404 min (the unit's stop killed the updater)

Status: open (prevention shipped on branch ops/mt5-liveupdate-loop-1206; closes when it is installed on every MT5 box,
findings row MT5-LIVEUPDATE-LOOP, due 2026-12-11)
Severity: S2 (two bridges down, market closed, demo accounts only; no exit or position affected)
Author: sre. Reviewed by: program-director (pending); security-reviewer (pending, ExecStopPost hook and watchdog start).

## Summary
IC Markets pushed MetaTrader 5 build 6380 at about 00:53 UTC on Saturday. On both ICM boxes the terminal started its
LiveUpdate updater and exited with code 0, as MT5 does to update itself. systemd then emptied the terminal unit's cgroup
(the default KillMode=control-group) and killed the updater before it replaced terminal64.exe. Each restart found the
old build and did the same again: 42 restarts. The icm-demo and icm-probe bridges were unreachable for 404 min. The
Vantage box, on a different build, was unaffected.

## Impact
- icm-demo and icm-probe: no bridge for 404 min from about 00:53 UTC. No ticks, no entries and no position management
  by goldbot on those accounts in that time.
- The market was closed (Saturday) and both are demo accounts. No trade or exit was missed and no money was at risk.
  Broker-side stops and targets were in place throughout.
- During market hours the same failure would have left open positions on those accounts without goldbot's exits
  (time barrier, Friday cut, kill switch) until someone acted. It would have been an S1.

## Timeline (UTC)
| Time | Event |
| --- | --- |
| 00:53 | The broker pushes build 6380. The terminal log shows a line with source `LiveUpdate` and message `start "C:\users\mt5\AppData\Roaming\MetaQuotes\Terminal\<hash>\liveupdate\terminal64.exe" /update /path:"C:\MT5\ICMarkets" /portable`, then `Terminal exit with code 0`. systemd kills the rest of the cgroup, including the updater. |
| 00:53 onwards | Restart=always restarts the terminal on the old build. It starts the updater again and exits again: 42 times. Each bridge waits for a terminal it can attach to and cannot serve. |
| 00:59:03 | First Telegram page (alert log `health_alerts`): `bridge:`, `engine:` and `tick_errors:` for icm-demo and icm-probe go to FAIL ("unreachable"), 6 min after the loop began. Nothing names the terminal or the update. Nobody acted on the page overnight, and nothing recovers this state by itself. |
| 01:02:06 | Second page: `entry_status:` BLOCKED on both accounts. |
| 07:13-07:20 | A diagnostics run (health) shows both ICM bridges unreachable for 379 min. Diagnosed on the boxes from the terminal journal and the terminal's own log (UTF-16LE, `logs/YYYYMMDD.log`). |
| 07:16 (icm2), 07:28 (probe2) | Mitigated per box: stop the terminal unit; run the logged updater command as mt5 in its own transient unit (`systemd-run --uid=mt5 ...`). terminal64.exe is replaced within about 3 s. On the next start the log says "3 files updated ... build 6380 started". |
| 07:38 (icm-demo), 07:40 (icm-probe) | The bridges stay down. `goldbot-bridge@` has `Requires=goldbot-mt5-terminal@`, so stopping the terminal unit had stopped the bridge too. The bridge watchdog leaves an inactive bridge alone, so both bridges were started by hand. Service restored. |
| 07:44-07:48 | Recovery messages on Telegram; at 07:44 health shows only the unrelated `feedback_loop` FAIL. |
| 13:50 | Fix (PR #611) deployed to all hosts and its box files installed on all three MT5 boxes; `mt5_terminal:` OK for every running terminal at 13:54. |

Times come from the brain's alert log (`health_alerts` in aux.db), the boxes' journals and the terminal logs. Time to
detect: 6 min (page at 00:59). Time to act: about 6 h 20 min, because the page reached no one overnight. Time to
recover after acting: about 25 min. Outage: 404 min (icm-demo) and 406 min (icm-probe).

## Root cause
- **The terminal's self-update outlives the terminal, and the unit did not allow for that.** MT5 updates itself by
  starting a separate updater and exiting 0. Under systemd, the default KillMode=control-group kills every process left
  in the unit's cgroup once the main process exits. That includes the updater, which has not yet replaced the exe.
  Restart=always then restarts the same old build, and the cycle repeats forever. The unit was written for crash
  restarts (incident 2026-10-22, the lifecycle proposal). Nobody had considered a planned exit that leaves a child
  behind with work still to do.
- **Requires= couples the bridge's stop to the terminal's stop, but not its start.** That is correct for a restart, but
  the manual recovery (stop the terminal) left the bridge stopped. The watchdog treated "inactive" as "stopped on
  purpose" and did not start it.
- **Detection named the symptom, not the cause.** The brain sees a box only through the bridge, and the bridge was down
  with its terminal. `bridge:<account>` said "unreachable". The restart loop and the update line were visible only in
  the box's own journal and log.

## Detection
`bridge:<account>` paged the outage at 5 min, which meets the alert objective. Finding the cause took hours of manual
reading on the boxes, because nothing named it. The cause should be named on the brain: health
`mt5_terminal:<account>` now FAILs with "MT5 LiveUpdate loop" (or "restart loop") from the box's own report, within
about 10 min.

## Recovery
docs/RUNBOOK.md "MT5 LiveUpdate loop". On a box with this fix installed, the terminal unit's stop runs the updater
itself (`mt5-liveupdate.sh stop-post`), and the watchdog starts a bridge that a terminal stop left stopped. The manual
path is `mt5-liveupdate.sh apply` with the terminal unit and watchdog timer stopped. The ad-hoc script used on the
night had one bug: it ran `stat` on the exe as the login user, and that user cannot read mt5's 0700 home. Run every
check on mt5's tree as mt5 (`sudo -u mt5 ...`).

## Prevention
| Item | Type | Where | Status |
| --- | --- | --- | --- |
| The terminal unit's ExecStopPost re-runs a pending LiveUpdate inside the stop, as mt5, and waits for it (at most 75 s, under TimeoutStopSec=90s). Only after an exit 0, and only with a LiveUpdate line after the last start for this install. Drop-ins for a second install pass its own dir. | code + test | goldbot/ops/linux/mt5/mt5-liveupdate.sh, systemd/goldbot-mt5-terminal@.service, mt5-instance.sh; tests/test_mt5_liveupdate.py | shipped (branch ops/mt5-liveupdate-loop-1206); install on each box: open (sre, 2026-12-11) |
| The bridge watchdog starts an enabled bridge whose terminal unit is active and which went down no later than the terminal's current run. A bridge stopped while its terminal ran stays stopped. | code + test | goldbot/ops/linux/goldbot-bridge-watchdog.sh; tests/test_engine_watchdog.py | shipped (branch); install: open (sre, 2026-12-11) |
| Health `mt5_terminal:<account>` FAILs on a LiveUpdate loop or a restart loop, from the box's drift report (`terms`) | check + test | goldbot/ops/checks/mt5_terminal.py, goldbot-drift-report.sh; tests/test_mt5_terminal_loop.py | shipped (branch); install: open (sre, 2026-12-11) |
| RUNBOOK "MT5 LiveUpdate loop" (symptoms, log lines, recovery including the bridge start, the stat pitfall) | runbook | docs/RUNBOOK.md | shipped (branch) |
| Findings row so the rollout cannot be forgotten | register | config/findings.yaml MT5-LIVEUPDATE-LOOP | shipped (branch) |
| Rehearse it: on one box, with the market closed, make a terminal exit 0 with a pending LiveUpdate line (or wait for the next build push) and confirm the hook's journal line "terminal64.exe ... replaced" | drill | RUNBOOK "MT5 LiveUpdate loop" | open (sre, at the next attended box upgrade) |

## Lessons
- Went well: market closed, demo only, and the bridge outage paged on time. The manual fix was found and was reliable
  (the exe was replaced in about 3 s once the updater could run).
- Did not go well: a vendor self-update path had never been exercised under the unit. The watchdog's "inactive means
  on purpose" rule was right for the owner's stop, but wrong for a stop propagated by Requires=. The brain could not
  say why the bridges were down.
- Lucky: it happened on a Saturday. The Vantage box was on a different build, so one broker's push did not take every
  account down.
