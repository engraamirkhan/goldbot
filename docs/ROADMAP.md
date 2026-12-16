# goldbot program roadmap: focus on box-learn-v1

2026-12-15 · program director · base `3161fd5e` (main after #641). Replaces the 2026-11-23 roadmap in full (git
history keeps it). Aim, objectives and goals of record: [ADR 0125](decisions/0125-focus-box-learn-no-spend.md),
amending [ADR 0106](decisions/0106-aims-objectives-goals.md). Sources: the box-learn-v1 card
(`docs/research/prereg-2026-12-15-box-learn-v1.md`, H-114), the research-director focus ruling
(`docs/research/ruling-2026-12-15-focus.md`), the CTO focus removal plan of 2026-12-15, the scorecard of 2026-12-15.
Re-planned at the start of every session and on the day any date slips. One accountable role per row.

**The aim, in one line.** Trade every gold box break+close, learn from point-in-time indicators which entry, stop and
exit levels and which indicator combinations pay after realised costs on 15m, 1h and 4h, serve a winner on demo with
continuous retraining, and offer real money only after a demo forward pass. Every XAUUSD trade uses one adjustable
per-account lot setting, default 0.01; models never size trades. No added spend until a strategy is proven.
Everything else is removed.

**What is not guaranteed.** No strategy is profitable today. Demo is about -£1,185 cumulative (demo accounts only),
0 arms beat their random twin, geo-v1 read ABSTAIN (12-12), rl-v1 closed (12-05), 0 self-retrain models served. The
owner's rule was gross +0.030 R but net -0.297 R a trade on 15m. The card's own prior is P(learn PASS) about 8 % and
P(PASS through test_old and confirm) about 3 %. An ABSTAIN or NULL is a result, not a slip. Rails are unchanged: demo
only, the RiskGate the only path to an order, no limit loosened, live needs the owner's `unlock_live` and phrase.

## 1. Milestones

Waves W0-W5 remove what is not used (CTO plan); Stages A-C are the research line. They run in parallel: history work
(Stages A and B) runs on the Mac and waits for no wave. Demo arms start in a December restart round of their own
(DR), so data collection starts about two weeks before the January bridge-set round (W4).

| # | Milestone | Accountable | Date | Exit criteria |
| --- | --- | --- | --- | --- |
| W0 | **Focus docs** | program-director | Wed 2026-12-16 | ADR 0125, the focus ruling (10 arms retired K-neutral, five specs closed, quant co-signed) and these docs merged; no deploy |
| F2 | **Card frozen** | research-director | Thu 2026-12-17 | box-learn-v1 revision signed by the quant-reviewer before any label exists; evidence ref and K rows named |
| W1 | **Turn off** (brain only, no MT5 restart) | sre | Thu 2026-12-17 (slot 10:15-12:15 or 16:00-19:30 UTC) | 14 jobs and the TradingView ideas service gone from the brain; arms retired; health reads "no armed strategy (focus 12-15)", no page; `bridge_files` diff empty |
| A0 | **Stage 0 cost table** (label-blind) | ml-researcher | Fri 2026-12-18 | Candidates per T x year x side, coverage, cost in R per T, C_all gross per ATR; no outcome read |
| DR | **Demo take-all arms live** (December restart round, data only) | sre; trading-safety-reviewer signs the rule first | **Mon 2026-12-21** (target, conditional on the review); restart after 21:00 UTC on a weekday or Sat 12-19 / Sun 12-20, one box at a time, icm-probe first | Take-all arms registered in `config/accounts.yaml` on 15m, 1h and 4h; the `box_level_break` rule places demo orders with a wide disaster stop and a time exit; every trade at the account's lot setting (default 0.01); nothing else rides the round; bridge answers within 60 s; rollback timed |
| A1 | **Stage A history labels** | data-engineer | Mon 2026-12-21 | Every box break+close on 15m, 1h and 4h (and the card's variants) labelled from the 1m path with no stop, holdout refused, coverage ≥ 0.80, leak suite green |
| W2 | **Delete research-only code** (brain only) | cto | Tue 2026-12-22 | About 35k product and 25k test LOC removed with their docs; mypy and the full suite green; no kept module imports a removed one |
| B1 | **Stage B verdict** | evaluator | Wed 2026-12-23 | PASS, NULL, ABSTAIN, HARMFUL or NOT_READY under the card's rule, written; the combination table (≤ 40 rules) with confirmed / descriptive labels; reported to the owner the same day |
| B2 | **test_old and confirm** (after a learn PASS only) | evaluator | Tue 2026-12-29 | Each read once; read-once ledger keys written; a fail ends at NULL |
| W3 | **Engine removal** (brain only) | cto; trading-safety-reviewer signs | Wed 2026-12-30 | HAR, sr-v4 inputs, weekend lane, pyramid, red-box week, hot-load, non-box rules and specialists, allocator gone; retired rows load with no rule and keep exits; engine pass time and RSS measured before and after |
| W4 | **Bridge set** (second MT5 restart round) | sre | restart Sat 2027-01-02 to Sun 01-03, one box at a time | Config, instruments, pages, commands and risk-based sizing removed; box-learn serve wiring shipped (dark unless B2 passed); bridge answers within 60 s; rollback timed |
| W5 | **Removal complete** | cto | **Fri 2027-01-15** | Everything unused deleted (code, tests, config, services, timers, jobs, pages, docs, feeds); RUNBOOK and guides match the code; register rows closed by reviewed check edits; worktrees pruned; footprint measured against the plan (services 14, jobs about 26, product LOC about -25 %) |
| G3 | **Kill/continue test** (ADR 0106, `prereg-2026-11-26-g3-read.md`, read as signed) | program-director | Fri 2027-01-15 | Route A closed empty (K 0); route B's 2027-01-03 and 01-10 sr-v2 runs were removed by the 2026-12-15 focus ruling, so by G3-D the verdict is MAINTENANCE, posted on #34 that day with this reason; the owner's 2026-12-15 focus directive is recorded as the G3-F override under which box-learn-v1 runs; the published verdict stays MAINTENANCE |
| M1 | **Program milestone review** (not G3) | program-director | Fri 2027-01-15 | A1, B1, DR and W4 met, or a written reason and a new date, on #34 |
| C1 | **Shadow look passes, champion serves on demo** (after B2 PASS) | research-director | earliest Mon 2027-02-01 | ≥ 20 session days, ≥ 200 rows, above C_best and C_rand on replay labels, coverage ≥ 0.80, no kill; nightly fine-tune and weekly refit running |
| C2 | **Futility** | research-director | 2027-03-31 | No champion by this date closes the card |
| C3 | **Demo forward pass** | evaluator | earliest Mon 2027-05-03 | ≥ 60 trading days and 3 calendar months as champion, meeting 0106's goals as if sized under the real-money limits, above C_best, the random control and buy-and-hold after costs |
| L1 | **Real-money card** offered to the owner | program-director | only after C3; no date promised | New card, BH at real K on live fills, paper-to-tiny-live gate recorded; the owner decides the unlock |

## 2. Critical path

```
card frozen (12-17) -> Stage 0 (12-18) -> Stage A labels (12-21) -> Stage B verdict (12-23)
   -> [PASS] test_old + confirm (12-29) -> serve wiring in W4 (01-02/03) -> shadow look (>= 02-01)
   -> champion on demo + nightly/weekly retraining -> forward pass (>= 05-03) -> real-money card -> owner unlock
   -> [ABSTAIN / NULL / HARMFUL] finding to the owner the same day; R-20 exception closes; no box model without a
      non-bar information source
trading-safety review of box_level_break + lot setting -> DR restart (12-19/20 or a weekday after 21:00 UTC)
   -> demo take-all fills from 12-21 -> fill-vs-label gap measured before any model serves
W1 (12-17) -> W2 (12-22) -> W3 (12-30) -> W4 (01-02/03) -> W5 (01-15)
```

The research line does not wait for removal, and removal never blocks a read. Trade-off (owner direction, ADR 0125
section 3): two MT5 restart rounds instead of one. DR carries only the arms, the rule and the lot setting, so demo data
starts about two weeks sooner; W4 carries the rest of the bridge set and the serve wiring.

## 3. Refused: outside the focus

Declined without a review round (ADR 0125 Consequences); only an owner amendment of ADR 0125 reopens any of them:
- Any research line other than box-learn-v1; new cards, generators, discovery runs, tournaments or sprints.
- Any instrument other than XAUUSD; any new data feed without a consumer named on the box-learn-v1 card.
- Any added spend (hosts, data, paid plans, compute) before C3.
- Keeping a removed subsystem "off but present" after its wave.
- Any loosening of the RiskGate, the limits or the demo-only phase.

## 4. Owner steps and cadence

The owner has **nothing to do and nothing to pay** until C3. Claude runs every deploy (W1-W4 and DR) and every read.

| Step | Due | Status | Chaser |
| --- | --- | --- | --- |
| None due. The next owner step is the real-money unlock, after C3 (section 5) | earliest 2027-05-03 | not yet due | program-director |

**Cadence (re-armed 2026-12-15).** Every 4 h while work runs: idle lanes, late items, reviewed work not in a PR.
Daily: the scorecard in `docs/process/scorecards/<YYYY-MM-DD>.md`, now reporting the box-learn-v1 stage, the wave
status and demo net £. Weekly on Fridays: roll-up on #34 with the combination table once B1 exists.

## 5. Owner decision queue

Only owner-only matters (real money, loosening a limit, spending, the owner's own credentials). Everything else is
decided by the team and reported.

| # | Decision | Recommendation | Deadline |
| --- | --- | --- | --- |
| OD-1 | Real-money unlock for a box-learn-v1 champion (`unlock_live` and the typed phrase), and any later raise of a real-money account's lot setting above 0.01 | Not before C3 and the real-money card; the team brings the card with its evidence | not yet due; earliest after 2027-05-03 |

## 6. Risk register

| # | Risk | L | I | Owner agent | Mitigation |
| --- | --- | --- | --- | --- | --- |
| 1 | **No edge:** Stage B reads ABSTAIN or NULL (prior about 92 %) | High | High | research-director | Pre-registered rule and kill; the finding goes to the owner the same day; no re-read, no "one more variant" |
| 2 | **Costs swamp the learned levels** (realised round trip 1.65x charged, 2.5x in New York) | High | High | microstructure-researcher | Stage 0 cost table before any fit; P4 at 1.5x cost; costs of record by session |
| 3 | **Removal breaks a money rail** (imports, health, exits on retired rows) | Med | High | cto | One wave per PR; W3 with trading-safety review and PRC; retired rows load with exits until W3; full suite and mypy per wave |
| 4 | **Silent engines read as an outage** after W1 (no armed strategy) | Med | Med | sre | W1 `entry_status` state "no armed strategy (focus 12-15)"; loop_check and health treat it as closed for a reason |
| 5 | **MT5 VM reclaimed** (upgrade declined) | Med | Med | sre | `reclaimed` health state, per-account entry halt, exits on surviving bridges, broker-side stops proven; rebuild only on free capacity |
| 6 | **Trial budget or retired-family cap refuses the 3 trials** | Med | Med | evaluator | `check_budget` in the quarter of execution; the over-cap note on the card; a raise is an owner decision, asked only if refused |
| 7 | **Bridge restart risk, twice** (DR in December, W4 in January; all three bridges restart on a bridge-set change) | Med | High | sre | DR carries only the arms, the rule and the lot setting; outside market hours, one box at a time, icm-probe first; the stale I0 book row reconciled before W4 |
| 8 | **Leak or look-ahead** in the take-all labels (no-stop 1m path, box replica) | Low | High | data-engineer | Leak suite green before B1; `asof_join` on `available_utc`; holdout refused |
| 9 | **Public repo leak** of identifiers or real-money figures | Low | High | security-reviewer | Pre-commit guards; never commit owner real-money records |
| 10 | **Scope creep back to breadth** | Med | Med | program-director | Section 3 refusals; ADR 0125 is the test for every proposal |
| 11 | **Fixed lot vs small real-money accounts** (one 0.01 lot to a wide disaster stop can exceed a small account's 2 % daily limit) | Low now, High at live | High | cfo | Demo only until C3; the real-money card states the worst single-trade loss at the set lot and the balance it needs; the gate refuses, never resizes |
