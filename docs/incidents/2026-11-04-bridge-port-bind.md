# 2026-11-04: the icm-demo bridge could not bind its port after a deploy restart, silent for 27 minutes

Status: open (the retry now covers the recorded error code, but this is unproven under Wine; see Prevention)
Severity: S2 (one demo account's bridge down in the London session; broker-side stops stayed in place)
Author: cto, written 2026-12-24 (finding ENG-PM-1104-BRIDGE; the 24 h rule was missed by seven weeks). Reviewed by: not
yet reviewed.

## Summary
A deploy restarted the icm-demo MT5 bridge at about 08:32 UTC. The new process could not bind its port, the automatic
rollback hit the same fault, and the engine had no working bridge until 08:59, about 27 minutes. No new entry was
recorded on that account from 08:30 to 09:15. The release changed no bridge file, so the restart was not needed.

**Evidence limits.** The MT5 boxes no longer exist and their logs are gone. Times marked [J] are from the brain's
journal, [D] from the deploy record or the operator's deploy log, [A] from the account's trade and decision records.
Anything else is marked "secondary" (a written account, no log behind it) or "unknown".

## Impact
- **icm-demo:** bridge unusable from the first failed read at 08:32:19 to the first good compatibility read at 08:59:46
  [J]. Entries stayed blocked by the engine's clean-bar rule after that: decisions at 09:00 and 09:10 were refused with
  `tick_error`, and the first new entry was at 09:15:14 (the last one before was 08:30:27) [A]. That is about 45 min
  between entries. How many entries would have been taken is unknown.
- **Exits:** engine-driven exits and stop changes could not reach the terminal for the same 27 min. Five recorded
  positions were open at 08:32. One closed at its stop at 08:32:51, while the bridge was not answering; the other four
  were still open at 08:59 [A]. The money effect of the delay was not measured.
- **icm-probe, vantage-demo:** no `BridgeUnavailable` line in the window [J]. The deploy script stopped at the first
  failed box, so their bridges were not restarted [D]. Both engines had only the short restart of the brain deploy.
- **Safe throughout:** stops and targets already resting at the broker. Demo account, no real money.

## Timeline (UTC)
| Time | Event |
| --- | --- |
| 11-03, about 21:05 | The previous deploy (`ea2adc93`) records the icm-demo bridge taking 167 s to answer, against 40 s and 36 s on the other two boxes [D]. Not treated as a defect |
| 08:31:52 | Brain deploy of `19007b6c` (PR #328) restarts the three engines [J]; recorded `deployed` at 08:32:50 [D] |
| 08:31:58 | The icm-demo engine reads its bridge normally (the old process, on `ea2adc93`) [J] |
| 08:32:19 | First sign: a bridge read times out after 10 s [J]. The box deploy runs after the brain's; the exact second it stopped the bridge is unknown |
| 08:32-08:46 | Reads time out: 47 `ReadTimeout` lines, engine passes of about 100 s [J] |
| unknown | The new bridge fails to bind with `PermissionError [WinError 10013]` and restarts 4 or more times (secondary) |
| by 08:39 | Detected: the deploy script ends with exit 1. The bridge "stopped or restarted before it answered GET /health", the previous version was restored, and the restored bridge failed the same way [D]. The log's last write is 08:39; the start of the rollback is unknown |
| 08:46:41 | The failure changes from timeouts to refused connections: the brain's tunnel logs `connect failed: Connection refused`, so nothing listens on the box's port any more [J]. Why it changed then is unknown |
| 08:53 | A recovery script that restarts the terminal unit is written on the operator's machine (file time). When, or whether, it was run is unknown |
| 08:59:15 | Last refused connection [J] |
| 08:59:46 | Mitigated: the engine logs `bridge ok`, bridge still on `ea2adc93` [J] |
| 09:15:14 | Resolved: first new entry [A] |

## Root cause
**Technical.** The bridge opened its listen port once, at start, with no retry and no check that the port was free. The
recorded cause is that the old bridge process, or Wine's server on its behalf, still held the port (secondary: the CTO
role file committed at 08:59:06 that day, `151abe6a`). The brain's journal fits this: for 14 minutes connections to the
port timed out instead of being refused, so something still had it open. **Which process held it is unknown**, and so is
why it held on for so long.

**Why the rollback did not help.** The fault was in the restart, not in the new code. The rollback restarted the bridge
again and met the same port.

**Why the process let it through.**
- Every deploy restarted every bridge. None of the 25 files changed between `ea2adc93` and `19007b6c` is in today's
  bridge file set (`goldbot/ops/bridge_files.py`), so this restart gained nothing.
- The 167 s start the evening before was a warning on the same box, and the deploy was reported as a success.
- No test held the port, and CI does not run the bridge under Wine.
- icm-demo was the first box restarted, on a Wednesday in the London session, with positions open.

## Detection
The deploy script's own check found it within about 7 minutes of the first failed read. Whether an alert was sent is
unknown: a `bridge:<account>` check existed, but the stored alert history starts at 14:51 that day and the brain's
service journals show no alert for the window. Whether the owner noticed first is also unknown. It should be found by
`bridge:<account>`, which now FAILs after 5 min and is told at once.

## Recovery
The bridge answered again at 08:59. The likely cause is a restart of the terminal unit, which restarts Wine's server and
the bridge with it, because that is what the 08:53 script does. No log confirms it. The step is now in docs/RUNBOOK.md,
"Bridge port held (bridge exits 77)", step 3.

## Prevention
| Item | Type (check / test / runbook / decision) | Where | Status |
| --- | --- | --- | --- |
| The bind retries a port in use for up to 30 s with backoff, then exits 77 with an error naming the port | check | `bind_server`, goldbot/execution/bridge.py | shipped (`1830bec4`, PR #421, ENG-BRIDGE-BIND), **incomplete: next row** |
| **The retry must cover error 10013.** `1830bec4` retried only 98, 48 and 10048, while the error recorded for this incident is 10013, which was raised at once | check + test | `_ADDR_IN_USE`, goldbot/execution/bridge.py; `test_windows_port_access_refused_is_retried` | fixed in code 2026-12-24, not deployed (no MT5 box exists) and not proven under Wine: BRIDGE-BIND-10013 |
| Tests that hold a real port: `test_a_held_port_is_retried_with_bounded_backoff_then_exits_loudly`, `test_the_bind_succeeds_once_the_old_process_lets_go` | test | tests/test_bridge_bind.py | shipped (`1830bec4`); 5 of 5 pass on 2026-12-24, on macOS, not under Wine |
| A deploy that changes no bridge file restarts no bridge; one that does is refused Mon-Fri 07:00-21:00 UTC unless `--now` | check | goldbot-deploy.sh, ADR 0094 | shipped (`41217456`, SRE-DEPLOY-HOURS). The first half would have avoided this restart |
| Port-held steps for the operator | runbook | docs/RUNBOOK.md "Bridge port held" | shipped (`c7741904`) |
| Canary box first, bounded ssh, trading check per account about 10 min after a deploy | check | goldbot-deploy-all.sh, ADR 0119 | shipped (`fd416a92`); the rest is open under DEPLOY-BOUNDED (sre, 2027-01-15) |
| On a rebuilt MT5 box, before it trades: hold the port under Wine, record the error code, and measure restart to first answer against the 60 s budget | test | production-readiness check of the rebuild | open: BRIDGE-BIND-10013. No box exists to run it on |

## Lessons
- **Went well:** the deploy stopped at the first failed box, so two accounts kept trading. The clean-bar rule kept the
  engine from entering on stale data.
- **Did not:** a slow start was read as a success, a rollback that left the bridge silent had no next step, and this note
  was written after the box logs were gone. The fix was closed on a test of "address in use" without comparing it with
  the error code recorded for the incident.
- **Lucky:** it was a demo account, and the open positions had stops at the broker.
