# 2026-11-15: a manual engine restart during the deploy watch rolled a good release back

Status: open (the RUNBOOK still tells the operator to restart straight after a deploy, see Prevention)
Severity: S3 (a deploy undone for about 3 minutes on a Sunday, market closed; no trading impact)
Author: sre, written 2026-12-24 (finding SRE-PM-1115-ROLLBACK; the 24 h rule was missed by five weeks). Reviewed by: not
yet reviewed.

## Summary
On Sunday 11-15 a healthy brain deploy was reported at 15:50:08 UTC. At 15:50:42 an operator session restarted the
icm-probe engine by hand. The deploy watcher treats any restart in the first 90 seconds as a crash loop, so it put the old
version back. The same release was deployed again and stayed. The release itself had no fault.

**Evidence limits.** None that matter: the brain still has its journal [J] and deploy record [D].

## Impact
- The brain ran the previous version from about 15:50:46 to 15:53:13 [J]. Each engine restarted two more times than
  needed, for up to about 20 s each.
- The market was closed. No entry, exit or alert was affected.

## Timeline (UTC)
| Time | Event |
| --- | --- |
| 15:31:19 | The first try is refused: CI had not passed on `ba73249a` (PR #401) yet [D] |
| 15:49:06 | The deploy of `ba73249a` over `9d1abbc7` stops the services; all three engines are up by 15:49:27 [J] |
| 15:50:08 | Reported `deployed_degraded` (only the expected bridge-version notices). The 90 s watcher starts [D][J] |
| 15:50:26 | An operator session writes the new arms' trial records with `scripts/record_learning_k_rows.py` [J] |
| 15:50:42 | The operator runs `systemctl restart goldbot-engine@icm-probe` [J] |
| 15:50:45 | Detected by the watcher, which starts the rollback [J] |
| 15:52:37 | Recorded `rolled_back`: "goldbot-engine@icm-probe.service restarted or stopped within 90 s of the switch" [D] |
| 15:53:13 | The same release is deployed again [J] |
| 15:54:15 | Resolved: `deployed_degraded`, no further rollback [D] |

## Root cause
**Technical.** The watcher rolls back when a service has restarted or is not active. It cannot tell a person's restart
from a crash. It did what it was built to do.

**Why the process let it through.** Our own instructions ask for this. docs/RUNBOOK.md, "Demo learning limits and the
learning class", says: deploy, write the trial records, then "**Restart** the three engines". It does not mention the
watcher. The operator's steps match that order. (That the restart was meant to load the new records is an inference; the
journal shows only the commands.)

## Detection
At once, by the watcher, and named correctly in the deploy record.

## Recovery
Deploy the same version again and touch nothing for 100 s. The records were already written, so no extra restart was
needed.

## Prevention
| Item | Type (check / test / runbook / decision) | Where | Status |
| --- | --- | --- | --- |
| The rule was not written down after this event, and **it happened again on 11-20**: `systemctl restart goldbot-engine@*` at 11:15:06 rolled back `45738db6` [J][D] | - | - | recorded here |
| The deploy wrapper states the rule and waits 100 s before it goes on | runbook + code | goldbot/ops/linux/goldbot-deploy-all.sh (`BRAIN_SETTLE_S`) | shipped (`fd416a92`) |
| "Never restart the engine inside the deploy watcher's 90 s window" in the DP serving steps | runbook | docs/RUNBOOK.md | shipped (`2614d758`), in that section only |
| **The learning-class steps say it too:** write the records before the deploy, or wait 100 s after it before the restart | runbook | docs/RUNBOOK.md, "Demo learning limits and the learning class" | open: still unchanged on 2026-12-24, no finding yet (sre) |
| The deploy record says whether systemd restarted the service or a person did | code + test | `watch_run`, goldbot/ops/linux/goldbot-deploy.sh | open, no finding yet (sre). Keep rolling back in both cases |

There has been no such rollback in the deploy record since 11-20.

## Lessons
- **Went well:** the rollback was automatic and complete, and the old version read the newer database without failing.
- **Did not:** an event that looked harmless was not written up, and it repeated five days later, on a Friday in market
  hours.
- **Lucky:** the first one fell on a Sunday.
