# 2026-11-14: the icm-probe bridge went down three times and its terminal login latched off

Status: open (the trigger is not established; a latch has recurred since the fix, see Prevention)
Severity: S2 (a bridge down, on a Saturday with the market closed; no trading impact)
Author: sre, written 2026-12-24 (finding SRE-PM-1114-PROBE; the 24 h rule was missed by five weeks). Reviewed by: not yet
reviewed.

## Summary
On Saturday 11-14 the icm-probe bridge lost its terminal three times: for 2, 8 and 6 minutes. In the third the terminal's
login was refused and latched off for about 6 minutes. The icm-demo bridge, on another box but the same broker, failed
within a minute of it each time. The trigger is not established. The market was closed and nothing was lost.

This is a different outage from the vantage-demo one the same evening
([2026-11-14 vantage bridge](2026-11-14-vantage-bridge-after-resize.md)): other box, other broker, other time.

**Evidence limits.** The box and its logs are gone. [J] is the brain's journal, [H] the brain's alert log, [O] the
operator's log. "Secondary" is a written account with no log behind it.

## Impact
- **icm-probe bridge** unusable 10:58-11:00, 13:01-13:09 and 15:44-15:51 [J]. The day's 08:36-08:39 gap was a planned box
  resize [O].
- **icm-demo bridge** unusable 10:57-10:59, 13:01-13:11 and 15:44-15:53 [J].
- **vantage-demo** had no bridge error in these windows [J].
- **Trading:** none lost, as the market was closed. icm-probe had 0 open positions when checked at 08:34 [O].

## Timeline (UTC)
| Time | Event |
| --- | --- |
| 08:35:56-08:38:56 | Planned resize of the icm-probe box; the bridge answers after 183 s [O]. The script then stops with "ROLL BACK", because `engine:` still showed the tick error the resize had caused [O]. What was done next is not established |
| 10:57:53, 10:58:27 | First sign: the icm-demo, then the icm-probe bridge answers `/health` with HTTP 503 [J] |
| 10:58:51-11:00:05 | The icm-probe port refuses connections; `bridge ok` at 11:00:34 [J] |
| 11:04:02 | Detected: `bridge:icm-probe` and `tick_errors:icm-probe` on Telegram, after the bridge was already back [H] |
| 13:01:15, 13:01:33 | Second failure: both bridges answer 503, then refuse connections (icm-probe until 13:09:10, icm-demo until 13:10:47) [J] |
| 13:08:01 | Alerts for both accounts [H] |
| 13:09:35, 13:11 | `bridge ok` on icm-probe, then icm-demo [J] |
| 15:44:54, 15:44:58 | Third failure: both answer 503 [J] |
| 15:50:06 | `terminal:icm-probe`: "MT5 login refused and latched on the MT5 box: it does not heal by itself" [H] |
| 15:51:02 | Mitigated: `bridge ok` on icm-probe [J]; icm-demo at 15:53 |
| 15:56:10 | Resolved: `terminal:icm-probe` recovers [H] |

The 11-20 audit gives 23 restarts of the bridge (secondary). The box journal that would show them is gone.

## Root cause
**The trigger is not established.** Two boxes at one broker failed together three times while the box at the other broker
did not. That fits a fault on the broker's side, such as weekend maintenance of its login service, which caused the latch of
[2026-11-01](2026-11-01-vantage-demo-transient-auth-latched.md). It is an inference: the terminal log that names the
reason is gone.

**The latch.** goldbot stops sending a password once the broker refuses it, so that the account is not locked out. The
same error code also means "service not available", so the login code reads the reason from the terminal's log first. That
morning `381a3dd4` (08:42) made it read the log a second time, because a slow box could write the line late. The box was
still on `ea2adc93` [J], without that change. Whether a late log line caused this latch is not established.

**Why the process let it through.** The brain could see neither the bridge's restarts nor the reason for a refusal, so both
were lost with the box.

## Detection
By health alerts. `terminal:icm-probe` came 5 minutes into the third failure, inside the 6-minute objective. In the second,
`bridge:icm-probe` came 6.5 minutes after the first 503, slightly over it.

## Recovery
The bridge came back by itself twice. What cleared the latch between 15:50 and 15:56 is not established: no log records a
command on the box. The documented steps are docs/RUNBOOK.md 0.3 (`goldbot-mt5 login <account> --retry-refused`, once,
after reading the reason) and "Terminal down".

## Prevention
| Item | Type (check / test / runbook / decision) | Where | Status |
| --- | --- | --- | --- |
| Read the terminal's log again after 1 s before a refusal latches | code + test | `JOURNAL_SETTLE_S`, goldbot/ops/login.py; `test_a_journal_line_written_late_is_read_once_more_before_a_refusal_latches` | shipped (`381a3dd4`, PR #395); on this box from about 18:30 that day [J] |
| A latch logs the reason it latched on | code + test | goldbot/ops/login.py; `test_a_latched_refusal_logs_the_journal_reason_it_latched_on` | shipped (PR #395), but only in the box's log |
| Alerts keep their reason | check | `health_alerts.reasons`, goldbot/ops/alert_log.py | shipped (PR #395); it kept the 15:50 text above |
| A terminal restart loop is named on the brain | check | `mt5_terminal:<account>` | shipped after the 2026-12-06 incident; install on the boxes tracked in MT5-LIVEUPDATE-LOOP |
| **The latch came back after the fix:** `terminal:vantage-demo` alerted on 11-27 15:17, 11-29 03:09 and 12-20 03:09 and cleared in 6 to 33 min [H]. Find the reason, and carry the scrubbed login reason in the `terminal:` alert so it survives the box | check + test | goldbot/ops/login.py, the bridge's `/health` | open, no finding yet: proposed (sre), before a rebuilt box trades |

## Lessons
- **Went well:** the latch did its job, and the alert said plainly that it would not heal by itself.
- **Did not:** no note was written while the box existed, so the trigger can no longer be found.
- **Lucky:** a Saturday. A latch in market hours blocks entries and engine-driven exits until it clears.
