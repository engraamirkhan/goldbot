# 2026-12-21: all three MT5 boxes reclaimed by the provider (expected after the declined paid plan)

Status: open (rebuild deferred until a strategy is proven; P9-RECLAIM-EXPECTED item 5 waits on it)
Severity: S2 (a service down; demo only, no open position, no exit lost)
Author: sre (autonomous cycle). Reviewed by: program-director, trading-safety-reviewer (cycle read).

## Summary
At 08:46-08:48 UTC the provider stopped and disabled the three paid MT5 boxes (one per demo account: icm-demo,
icm-probe, vantage-demo). A start is refused ("instance is disabled"). This is the reclaim RUNBOOK 0.3f expects since
the owner declined the paid plan on 2026-12-15. No account can trade or record live replay rows until a box is
rebuilt, and a rebuild waits for a proven strategy (RUNBOOK 0.3f, no-spend rule).

## Impact
- 08:48 to 11:10 UTC: bridge, engine and entry_status FAILed on all three accounts (9 FAIL) until the reclaim was
  marked. From 11:10 health reads `reclaimed:<account>` (WARN) and 0 FAIL.
- Positions: 0 open on every account at the engines' last state (protection_check falls back to engine state when
  the bridge is gone). No exit, stop or target was lost. No order was pending; icm-demo and vantage-demo had no
  registered arm, and the six BXL/BXLC arms on icm-probe were replay-only.
- Evidence: the BXL replay recording on icm-probe stopped after about 11 hours of the first session (Sunday open to
  Monday 08:48). BXL-ORDERS-PRECONDITIONS (O2: five replay sessions) cannot be met while no box exists. The
  box-learn-v1 Stage B read runs on history and is not affected.

## Timeline (UTC)
| Time | Event |
| --- | --- |
| 08:46-08:48 | provider stops the three boxes (audit log: instance action with no user identity) |
| 08:48 | first `bridge:` FAIL on the brain; Telegram pages (deadman /fail) |
| 10:59 | detected by the autonomous cycle's health read (9 FAIL) |
| 11:03-11:08 | instance states read STOPPED; START refused: rate-limited, then "disabled" |
| 11:10 | RUNBOOK 0.3f step 1 (protection_check: 0 open) and step 2 (`reclaim mark`, engine and tunnel disabled) |
| 11:11 | health 0 FAIL, three `reclaimed:` WARN lines |
| 12-22 (cfo read) | all three instances now read TERMINATED (boot volumes remain); a start can no longer be tried, any rebuild is a new instance (hosting books s.9) |

## Root cause
The provider trial that paid for the three boxes ended; the account was not upgraded (owner decision, 2026-12-15,
no added spend until a strategy is proven). Not a fault: an expected state, prepared for in RUNBOOK 0.3f and
finding P9-RECLAIM-EXPECTED.

## Detection
Health and Telegram caught the bridges in minutes, but nothing marked the reclaim for 142 minutes: the brain holds no
provider credentials and cannot tell a reclaim from a crash, so the mark waits for an operator read (here the
4-hourly cycle). P9 pass item 1 (marked within 15 minutes) is therefore not met on this real reclaim.

## Recovery
RUNBOOK 0.3f steps 1-2 as written. Step 3 is this file. Rebuild (B1-B5) only once box-learn-v1 passes its
pre-registered read; then `reclaim clear <account>` and rule 4.

## Prevention
| Item | Type | Where | Status |
| --- | --- | --- | --- |
| Reclaim marked within 15 min (needs a provider read outside the brain) | check | P9-RECLAIM-EXPECTED item 1 | open: moot until a box exists again; revisit at rebuild |
| Wine backups present with terminal64.exe | runbook | P9 item 4, RUNBOOK 0.3f P2 | read 2026-12-21: all three parts ok, terminal64.exe in every wine dump, but dated 2026-12-12 (9 days, limit 8): the weekly P1 run of 12-19 was missed; nothing more can be backed up now |
| Second copy of each account's credentials | decision | P9 item 4, RUNBOOK 0.3f P4 | not confirmable without the owner: recorded "unknown"; failure mode = a new demo account at rebuild |

## Lessons
Went well: the prepared runbook worked as written; no position was at risk because no arm could place an order.
Did not: 142 minutes of FAIL before the mark, and the only live-data source for the BXL replay arms went with the
boxes, two days after they started recording. Lucky: it happened with no open position.
