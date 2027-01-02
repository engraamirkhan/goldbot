# goldbot program roadmap: maintenance

2026-12-28 · program director · base `8c2e8fa6` (main after #682). Replaces the 2026-12-15 roadmap in full (git history
keeps it). Aim of record: [ADR 0125](decisions/0125-focus-box-learn-no-spend.md). Each row has one accountable role.

**Where the program stands.** No strategy is profitable and none qualified. box-learn-v1 closed NOT_READY (its read
crashed before scoring) and [box-learn-v2 closed](research/close-2026-12-25-box-learn-v2.md) with no model qualified. No
research line is open. The provider [reclaimed all three MT5 boxes on 2026-12-21](incidents/2026-12-21-all-mt5-hosts-reclaimed.md),
so no engine runs and no order or fill is possible. No spend is added until a strategy is proven. This plan promises no
trading result.

**Self-retraining is off.** The owner set it as the core of the system; today that directive is not met. The focus
ruling of 2026-12-15 closed its spec, no learning job is scheduled, no model is served and no new trade labels arrive.
Section 3 says what would turn it on.

## 1. What runs, who watches it, what stops it

The kill/continue test (G3) reads on 2027-01-15 and is already ruled **MAINTENANCE** (ADR 0125, Consequences), effective
2027-01-16 00:00 UTC. The [G3 card](research/prereg-2026-11-26-g3-read.md), section G3-E, fixes what may run.

| Runs | How often | Accountable |
| --- | --- | --- |
| Work cycle: read health, fix faults and safety defects, work the findings register | once a day from 2027-01-16 (now every 4 h; the launcher switches by itself on that date) | program-director |
| Reconcile: broker against ledger. Nothing new to compare without a box; the last tie-out is 2026-12-20 | in the cycle | finance-auditor |
| Scorecard in `docs/process/scorecards/` | daily; the stopped-cycle alert depends on it | program-director |
| Dependency and security updates | in the cycle; no update PR open longer than 7 days | release-manager |
| Brain services, scheduled data jobs, nightly backup, weekly restore drill | on their own timers | sre |
| Money report on #34; finance review | Fridays; monthly | finance-auditor |

G3-E also lists the weekly self-retrain and the GD-1 read of 2027-02-16. Neither can run: the focus ruling of 2026-12-15
closed the first and retired the GD-1 arms. New cards (except the one in section 3), sprints, instruments, platform and UI
work stop.

**Watched by** brain health (Telegram, plus an outside dead-man alert if the brain goes silent) and the daily findings
check on #34. If the cycle stops, that check says so 3 to 4 days after the last scorecard (CYCLE-STOPPED). The faster
`work_cycle` health line warns on Telegram 48 h after the last good run, or once when the sign-in is about to end (then
CYCLE-STOPPED is the only later message); the launcher reports to it since 2027-01-02.

**Stopped by the sign-in.** The Claude sign-in under the cycle ends between **2026-12-31 and 2027-01-03**
(CYCLE-SIGNIN-EXPIRY). After that the brain keeps running, backing up and alerting; cycle work
stops until it is renewed. **Every date below assumes a working sign-in.** The cycle also runs on a laptop, so it pauses
whenever the laptop sleeps.

## 2. Milestones left

| # | Milestone | Accountable | Date | Exit criteria |
| --- | --- | --- | --- | --- |
| M1 | **Cycle sign-in renewed** | sre (only the owner can sign in) | Wed 2026-12-30 | A cycle log after 2027-01-03 without an authentication error |
| M2 | Dependency update #672 | release-manager | Fri 2027-01-01 | Reviewed, then merged or closed |
| M3 | Non-gold books off the demo configuration | research-director | Sun 2027-01-03 | TIER1-NON-USD-BOOKS closed: no account lists a non-gold book. The one stale non-gold ledger row is settled first |
| M4 | Cohort execution-cost read (descriptive) | research-director | script 2027-01-04, read Fri 2027-01-08 | Published, or recorded as not read by 2027-01-15; no extension |
| M5 | Cost table v3 rebuilt | data-engineer | after the 2027-01-02 bar pull, fallback from 2027-01-09 | Published and signed by the quant-reviewer |
| W2 | Research-only code deleted (section 4) | cto | Thu 2027-01-14 | Section 4 |
| G3 | **Kill/continue read** | evaluator | snapshot 2027-01-10; read Fri 2027-01-15 12:00 UTC | Read as signed and posted on #34 the same day. A missing input gives MAINTENANCE, never a delay. With no cycle, the findings check states the default on #34 on 2027-01-16 |
| W5 | Docs and worktrees tidied (section 4) | cto | Fri 2027-01-15 | Section 4 |
| M6 | **Maintenance starts** | program-director | Sat 2027-01-16 | Cycle set to once a day; one statement on #34 |

The former demo dates (shadow look, futility, forward pass) are void: they needed a box-learn model, and none qualified.
**Critical path:** M1, then M5, then W2 (the cost defaults move in its PR), then maintenance. G3 waits for none of them.

## 3. What would reopen the program

These restate rules in force, in the order they apply; this file loosens none. "Planned" marks this plan's own sequencing.

**A. Research reopens** on one new card at a time, when all of these hold:
1. It uses a **new information source that is not derived from price bars**, with live data proven to match its history
   (box-learn-v2 closing note). The best candidate, COMEX order flow, needs a paid live feed, so it is not started.
2. The quant-reviewer signs it before its read as new mechanism evidence, counted in the trial budget (G3-F, route 3).
3. It costs nothing to run. A line outside gold box breaks also needs the owner to amend ADR 0125.

Maintenance ends only when that card passes its pre-registered read. G3-F's other two routes, an active self-retrain and
a GD-1 promotion, cannot fire while both are closed.

**B. A box is rebuilt** only once a strategy is proven (RUNBOOK 0.3f): one account, on free capacity. The CFO's standing
trigger of 2026-12-21 named a box-learn-v1 pass or a G3 "continue". Neither can happen now, so the CFO and CTO must first
record a new dated condition tied to the card in A. A paid host is the owner's decision. Before the new box trades, close
BRIDGE-BIND-10013, SRE-REBUILD-ALERT-GAPS and P9-RECLAIM-EXPECTED.

**C. An engine starts, and an arm sends**, only on demo and only for an arm with evidence on record:

| Before | Findings that must be closed |
| --- | --- |
| Any engine starts | Required: NEWS-FEED-LATE, ORPHAN-BOOK-CLOSE, WIND-DOWN-MULTI-SYMBOL, and DECISIONS-FRESHNESS closed or ruled on. Planned: CONFIG-FAULT-STOPS-ENGINE, ENGINE-QUARANTINE-WARMSTART, wave W3. With several books: FOREIGN-QUOTE-READ-CLIENT |
| A second engine starts on one host | ENG-RELEASE-DIRS, DEPLOY-BOUNDED |
| Any arm sends | TIER1-NON-USD-BOOKS (closed 2026-12-28); EVIDENCE-LATER-REFUTED before its evidence row is added |
| A box-break arm sends | BXL-ORDERS-PRECONDITIONS, TWIN-PARITY, BXL-WINDOW-HOLE, LEDGER-EXPLORATION-CHECK |
| An arm with a 1h or slower exit policy or trail sends | EXIT-FAULT-RETRY |
| A Vantage arm, or an arm with a box-edge target, sends | TARGET-GUARD-QUOTE-AGE |
| An account leaves probe-only | ADR0031-PROBE-FLIP-GATE, ADAPTIVE-WITHOUT-VOL-REFUSED |
| A model scores orders | ENG-FEATURE-PARITY |

NEWS-WINDOW-DEMO-ENTRIES is read at the first major US release after orders resume.

**D. Self-retraining turns on** when a card from A names what is retrained, from which labels and how it is judged; its
labels arrive (from a rebuilt box, or a source the card names); and its job is scheduled. It counts as on only when health
shows new labels and weights (LEARNING-JOBS-PRODUCE), and as useful only when the model beats both no model and its
control out of sample.

**E. Real money** comes after the demo forward pass of ADR 0125 F14 (at least 60 trading days and 3 calendar months, above
its controls and buy-and-hold) and a new card, with UNLOCK-LIVE-PREREQ-GATE, ADR0106-PROMOTION,
ADR0106-ROLLBACK-FLOOR, ADR0106-REAL-MONEY-MISMATCH-HEALTH and ADR0056-LANE-DRILL closed, the paper-to-tiny-live gate
recorded, and the owner's unlock phrase.

## 4. Code removal: what was delivered, what is left

The code grew after the focus decision. From 2026-12-15 to 2026-12-27 the Python in `goldbot/` went from 188,035 to
194,002 lines, and in `tests/` from 217,695 to 227,971.

| Wave | Delivered | Now |
| --- | --- | --- |
| W0, W1 | Rulings, 14 jobs off, arms retired (#644, 2026-12-16) | Done |
| DR (demo arms) | Merged 2026-12-17 (#648). The arms recorded for about 11 hours before the reclaim and never sent an order | Ended with the boxes |
| W2 research-only code | **Nothing.** Its date, 2026-12-22, passed | **Thu 2027-01-14**, one PR, full suite green. The cost defaults move in the same PR. Keeps every module the G3 and cohort reads import |
| W3 engine code | One item: the arm hot-load (#664, 2026-12-24) | **Dropped as a dated wave:** its acceptance needs a running engine to measure and check. Planned before the next engine start; until then ADR 0125's "removed, not kept but off" is not met |
| W4 second bridge restart | One item: non-box arms de-registered (#653, 2026-12-19) | **Dropped as a restart round:** there is no bridge to restart. Non-gold books go in M3; unused settings, commands and pages go in W2, or with W3 if the engine reads them. Model-serving wiring is dropped: there is no model |
| W5 docs and worktrees | Nothing | **Fri 2027-01-15:** RUNBOOK and guides match the code, merged worktrees pruned (171 worktrees listed on 2026-12-28), footprint measured. Modules W2 kept for the two reads go with W3 |

If W2 misses its date it is re-planned that day. From 2027-01-16 G3-E stops platform work, so a miss means deciding
whether removal continues at all.

## 5. Owner decision queue

| # | Decision | Recommendation | When |
| --- | --- | --- | --- |
| OD-1 | Real-money unlock (`unlock_live` and the typed phrase) | Not now: no strategy qualifies. Only after section 3 E | Not due; no date |

**Owner step, not a decision:** renewing the cycle's sign-in (M1), which no agent can do. Without it, section 1 says what
stops.

## 6. Risk register

| # | Risk | L | I | Owner agent | Mitigation |
| --- | --- | --- | --- | --- | --- |
| 1 | **The cycle stops** when its sign-in ends, and open work lapses unseen | High | High | sre | M1; the CYCLE-STOPPED alert; safety work and M3 ahead of cleanup until M1 is met |
| 2 | **The free brain host is reclaimed as idle.** Single reading on 2026-12-28: memory about 18 % used, almost no load | Unknown | High | sre | Measure a 7-day 95th percentile against the provider's idle limits; keep backups current; never invent load |
| 3 | **A brain rebuild takes longer than 1 h.** Only a partial drill has run | Med | High | sre | SRE-REBUILD-DRILL; treat the target as unproven until a full drill reaches clean health |
| 4 | **W2 breaks a money rail or a pending read** | Med | High | cto | One PR, full suite, trading-safety review; imports of both reads checked first |
| 5 | **Dormant safety code decays** and an engine later starts on old assumptions | Med | High | trading-safety-reviewer | Section 3 C; the rebuild checks in RUNBOOK 0.3f |
| 6 | **Twelve high findings fall due on G3 day** and get re-dated in bulk | High | Med | product-owner | Work what needs no box now; tie box-bound rows to section 3 B with the reason in the register |
| 7 | **Public repo leak** of an identifier or private figure | Low | High | security-reviewer | Pre-commit guards; security review before every push |
