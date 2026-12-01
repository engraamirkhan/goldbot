# 2026-12-01: an edit script from another session ran on the brain as the service user (aborted, nothing written)

Status: closed on merge of feat/sre-1201 (prevention items 1-3 are the RUNBOOK rule; BACKLOG 290 is outside this incident)
Severity: S3 (near miss: unreviewed code ran in the production checkout; no service, exit, alert or file affected)
Author: sre. Reviewed by: program-director (verified the brain independently); security-reviewer next.

## Summary
During a read-only measurement for BACKLOG 288, an SRE session uploaded a Python file from the Mac's session
scratchpad to the brain and ran it as `goldbot` inside /opt/goldbot. The file was not the measurement script. It was
an edit script another session had left in the same scratchpad under the same generic name (`m3.py`). That script
tried to rewrite `goldbot/engine/exit_policy.py`, failed its first exact-match assertion and exited before writing.
Nothing changed on the brain.

## Impact
None. Verified twice:
- by the SRE straight after the run: `git status` showed no tracked change and HEAD was still b0d80037;
- independently by the program-director: no tracked changes, `git diff HEAD` empty, HEAD b0d80037, the recently
  modified files all come from the 09:58 UTC deploy checkout, and no service has failed.

No service was restarted and no job or engine read the script. Trading, exits and alerts were unaffected throughout.
The untracked `/opt/goldbot/<stdout>` (2.9 MB, dated 2026-11-26) is older than this incident and not part of it:
BACKLOG 290.

The exposure was real. If the other session's patterns had matched the brain's copy of exit_policy.py, the edit would
have landed in the production checkout as the service user. The running engines would not have loaded it until their
next restart.

## Timeline (UTC)
| Time (about) | Event |
| --- | --- |
| 10:07 | Read-only measurement starts: scripts written to the shared scratchpad as `m.py` and `m2.py`, uploaded with scp, run as `goldbot`, removed. |
| 10:10 | The command that should have written a new `m3.py` (a heredoc inside a compound command) is refused by the sandbox as too complex. The refusal stops the whole command, so the file is not written. An older `m3.py` from another session (12:56 local the same day) stays in place. |
| 10:10 | The next, separate command uploads `m3.py` and runs it on the brain as `goldbot` in /opt/goldbot. It prints an AssertionError naming `goldbot/engine/exit_policy.py`. |
| 10:11 | Detected from the traceback, which is not the expected output. The SRE checks the brain: no tracked change, HEAD b0d80037. It confirms locally that the scratchpad `m3.py` is the other session's edit script. |
| 10:12 | Measurement resumes. The script is written with the Write tool into a per-task directory (`sre1201/rlq.py`) and uploaded under a task-unique name; its first lines are printed on the brain before it runs. |
| ~10:25 | Reported to the program-director in the hand-back. The program-director verifies the brain independently: no impact. |

## Root cause
- **A generic file name in a scratchpad shared across sessions.** The Mac's session scratchpad is reused by
  concurrent and earlier Claude sessions. Short names (`m.py`, `m3.py`) collide. Nothing told the SRE session that a
  file with that name already existed.
- **A refused write left the old file in place, and the next step did not check.** The heredoc that should have
  written `m3.py` was refused as part of a compound command. The upload was a separate command that succeeded on
  whatever file was at that path. There was no check between "write" and "run", such as printing a hash or the first
  lines and comparing them with the file just written.
- **The upload-and-run pattern runs any file at a path.** `scp file brain:/tmp/x.py` followed by `python3 /tmp/x.py`
  runs what is on disk at the moment of the upload. It does not run what the operator thinks they wrote.

## Detection
Found at once, from the traceback. That was luck: the foreign script failed loudly. A script that succeeded silently,
or one that edited files without printing anything, would have gone unnoticed until an engine restart loaded the change
or someone ran `git status` on the brain. At the time, nothing on the brain reported an unexpected change in the
checkout between deploys. The new health check `checkout_drift` closes that gap. It WARNs, and tells the owner, on
any tracked change, or when HEAD is not the sha goldbot-deploy last recorded.

## Recovery
Nothing to restore. The checks that confirmed it were `sudo -u goldbot -H git -C /opt/goldbot status --short`,
`git diff HEAD` and `git log -1`. The two rules below are in docs/RUNBOOK.md, "Running a one-off script on the brain".

## Prevention
| Item | Type | Where | Status |
| --- | --- | --- | --- |
| (1) Ops scripts reach the brain only by stdin (`ssh … python3 - < file`) from a per-task directory, with the sha256 printed and checked before the run | runbook | docs/RUNBOOK.md "Running a one-off script on the brain" | shipped (this branch, feat/sre-1201) |
| (2) Never upload or run a file you did not write in this task | runbook | same section | shipped (this branch) |
| (3) A RUNBOOK line stating both rules | runbook | same section | shipped (this branch) |
| Detect a checkout that drifted between deploys: health `checkout_drift`, told on Telegram, never FAIL | check | goldbot/ops/checks/checkout_drift.py, tests/test_checkout_drift_health.py, RUNBOOK "Checkout drift" | shipped (branch feat/checkout-drift) |
| The same on each MT5 box: `checkout_drift:mt5:<name>` via a forced-command key and a read-only box report | check | goldbot/ops/checks/checkout_drift.py, goldbot/ops/linux/goldbot-drift-report.sh, tests/test_checkout_drift_mt5.py | shipped (branch feat/checkout-drift-mt5); install on the brain and boxes per RUNBOOK |
| Inspect and remove the older `<stdout>` file (outside this incident) | backlog | BACKLOG 290 | open (SRE) |

## Lessons
- Went well: the failure was loud, it was checked within a minute, and it was reported in the same hand-back with
  the exact verification commands. A second person verified independently.
- Did not go well: a refused command was treated as harmless. A refusal means nothing was written, and that is a
  state the next step has to check for.
- Lucky: the other session's exact-match edit did not match the brain's copy of the file. Prevention must not rely on
  that.
