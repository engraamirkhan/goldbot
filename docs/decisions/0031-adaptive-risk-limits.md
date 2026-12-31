# 0031: Adaptive risk limits

**Superseded in part by [ADR 0125](0125-focus-box-learn-no-spend.md) (focus of record, owner 2026-12-15):** adaptive risk per trade no longer sizes trades; the lot is one adjustable per-account setting, default 0.01 (ADR 0125 section 4a); the limits stand as refusals.

Status: parked (2026-12-21): no demo account can trade (all MT5 boxes reclaimed) and ADR 0125 §4a sizes by lot; unpark only with a rebuilt box and >= 60 demo trades, and a volatility input and a cost input again (see "Volatility input removed 2026-12-25" and "Cost input removed 2026-12-26")
(research-director ruling 2026-12-21, finding ADR0031-REPLAY option b; incident docs/incidents/2026-12-21-all-mt5-hosts-reclaimed.md.)

Previous status: accepted (CTO, 2026-12-05; the controller and its wiring are implemented as written on main 1c9bab4e; the
pre-registered replay ran once on no evidence (Run 1, vacuous); the validation is still open, finding ADR0031-REPLAY; see "Status change 2026-12-05" at the
end). History: was proposed (implementer, 2026-10-18; rules frozen before any replay; Amendment A1 from the quant
review the same day, before any replay; needs trading-safety, quant re-review and CFO review). Lane A: the controller (`goldbot/risk/adaptive.py`) and its tables; lane B wires it into the runner.

Status note, lane B (implementer, 2026-10-18; needs trading-safety, quant and code review): wired in. The nightly
`limits_job` (goldbot/ops/limits_job.py, 23:05 UTC) decides the next risk day for each demo account with ceilings from
the full history since each strategy's freeze (a strategy is a registered model version, its freeze its
`promoted_utc`; demo fills without a version form one `unattributed` strategy, frozen at 0). The engine reads the
decision through ADR 0032's seam (engine/limits_apply.py `AdaptiveLimitsController`): it takes the decision at the roll
and only tightens within the day, restarts included. A decision that is not today's gives the floors, and so does a
drawdown of 4%. ADR 0032's `clamp` and 8% revert still bind. `risk.adaptive_limits: false` restores the static
ceilings. Readings made in lane B, each on the strict side:
(a) shadow trades count only when taken, of versions that went live, in R less the measured extra cost and the paid
swap;
(b) a demo fill without a net R, an unreadable record, or an engine file that is missing, older than 2 h or without an
equity and a mark gives no evidence (floors + dq_event);
(c) the ATR inputs need a year of 15m bars whose last bar is at most 9 days old (the weekly data refresh); else the
minimum-lot cap is off (removed 2026-12-25: the job computes no ATR15, so the cap is off; see the end);
(d) `cost_ratio_20d` is the 20-day measured cost/model series of `goldbot/ops/cost_ratio.py` (BACKLOG 90, R150; its
definition is fixed there before any replay): None below 20 measured demo fills, when the cost rule triggers nothing;
(e) no decision is made for a UTC Saturday or Sunday (market closed): a weekend neither floors the limits nor resets
the 3-day count, which counts trading days; the engine trades the floors on those days. Holidays are not skipped;
(f) a decision written before the roll for tomorrow applies from tomorrow's roll; until then today's is kept.

Replay log (each run of scripts/replay_limits.py is a validation, never a tuning step; record date, range and what
it showed):

- **Run 1, 2026-12-05 (research-director; validation, not tuning).** Command, on the brain at deployed main
  4233848a, read only, against a snapshot copied to the brain's /tmp at 15:46 UTC (state record, shadow book, cost
  tables, engine files, models, `bars_15m`, `exit_fills`; core.db by the SQLite backup API; the manifest of the
  1,613 input files hashes to sha256 `7b4a0efe2aeb...`, kept on the brain, never published):
  `scripts/replay_limits.py --account <a> --from 2026-10-19 --to 2026-12-04 --state <snap>/state --models
  <snap>/models --data-root <snap>/data` for icm-demo, vantage-demo and icm-probe (35 risk days each, weekends
  skipped). The ADR names no numeric pass rule for a replay; the reading written before the output was seen:
  P1 two runs byte-identical; P2 every day conforms to the frozen rules (bounds, loosen preconditions, tighten
  triggers, fail-closed, Amendment A1); P3 the replayed limits equal what the nightly job recorded on the days it
  decided. Profit under the limits is not a criterion (none was pre-registered).
  Result: **PASS on P1-P3, but vacuous.** Not a validation of the frozen rules; finding ADR0031-REPLAY stays open
  (re-scoped). The reading scoped P1-P3 to adaptive accounts; none was adaptive on any replayed day after 2026-10-26
  (icm-probe after 2026-10-23), so the run replays the frozen rules counterfactually on all three demo accounts.
  P1-P3 had no power condition: a controller that only returns its floors would also pass on this evidence. P1: identical (the three accounts' outputs are also identical to each
  other, sha256 `c83a8ef2...`). P2: every day daily 2.00%, weekly 5.00%, supervisor 1.50% / 4.00%, minimum-lot off
  (the floors), no reason code, no loosen, no tighten. P3: core.db `adaptive_state` holds the job's last decisions,
  the same floors with the minimum-lot cap off (icm-demo 2026-10-26, icm-probe 2026-10-23); `adaptive_changes` has
  0 rows. `adaptive_state` keeps only each account's last decision, so P3 could be tested on 2 account-days of 105
  (icm-demo 2026-10-26, icm-probe 2026-10-23; vantage-demo none), where the replay agrees.
  Why vacuous: 0 demo and 0 shadow trades in the evidence on every day (no `closed_trades_*.jsonl` record exists in
  the brain's state: the demo accounts trade through exploration arms, recorded in aux.db `exploration_trades`), so
  q = 0 and only the floor path ran; the statistic, Kelly, loosen, loss-streak, drawdown and cost rules were never
  exercised (cost/model None every day). Two findings for the CTO, outside this log's remit: (1) since 2026-10-26
  this controller decides no account's limits: every enabled demo account is `probe_only`, so `adaptive_enabled` is
  false and the engines run `StaticController` at the demo ceilings (daily 5%, weekly 6%, minimum-lot 1%), not this
  ADR's decision; (2) the ATR15 inputs are never computed: the `bars_15m` store has `bid_*`/`ask_*` columns and
  `limits_job._atr15` needs `high`/`low`/`close`, so the ATR is None on every day in the job (its state has
  `vol_high` null) and in the replay alike and, by reading 11, the Amendment A1 exploration budget stays off.
  Conformant as written (fail closed), but caused by a column name, not by missing data. Neither result is a reason
  to change a frozen rule; a validation with power needs evidence the controller is actually fed.

## Context
The owner wants the account limits to be "learnt over time" instead of fixed. Owner-approved DEMO ceilings: account
daily 5%, weekly 10%, `min_lot_risk_cap` 1%; supervisor all-demo ceilings 3.75% / 7.5% (CFO). Floors are today's
defaults (account 2% / 5%, supervisor 1.5% / 4%, minimum-lot exception off). Live and tiny-live ceilings are the
defaults: on a live account the limits may only tighten.

A controller that sets risk limits from its own results can talk itself into risk. The rules below were therefore
pre-registered (frozen) before any replay was run. A replay validates them; it never tunes them. A change to any rule
is a new ADR.

## Decision
The frozen rules, verbatim:

- Evidence: only trades AFTER each strategy's freeze/go-live date (never backtest/OOF); retired strategies' trades stay
  in; cut off strictly before the decision day; epoch_ns times; source ids kept.
- Loosening evidence = demo fills ONLY (net R incl. real costs). Shadow (lot-fit) trades may only TIGHTEN (CFO).
- Statistic on DAILY R sums (not per trade): per strategy, d = daily net-R sums, n_days, mean m, sd s; LCB = m −
  t_{0.80, n_days−1}·s/√n_days (single shrinkage; no extra n/(n+100) factor). Combine across strategies by the MINIMUM
  per-strategy LCB among strategies with evidence (conservative).
- Quarter-Kelly in R: f = LCB/(4·E[r²]) per trade (E[r²] from per-trade demo net R); daily risk fraction = f ·
  trades_per_day (measured) · risk_per_trade-equivalent; q = clamp(daily_fraction / 3%, 0, 1). Daily target = 2% +
  q·3% (0.5% steps); weekly = 5% + q·5% (1% steps); supervisor target scales the same between its floor and ceiling.
- Min-lot cap: off unless demo trades n ≥ 60 and LCB of exception trades > 0; then steps 0.6% → 0.8% → 1.0%; forced
  off when 20-day median ATR15 ≥ 1-year p90.
- Loosen only if: demo n ≥ 60 total and ≥ 20 per contributing strategy; target above current by ≥ ½ step on 3
  consecutive risk-days; ≥ 10 new demo trades since the last loosen; ≤ 1 step/day; no loosening within 5 days of any
  tighten.
- Tighten immediately (may skip steps, may happen intraday; uses demo+shadow at full weight): DD ≥ 4% from HWM →
  floors; 4 consecutive losses with r ≤ −0.8 → floors today+tomorrow; 20-day measured cost/model > 1.25 → floors,
  1.10–1.25 → one step down; stage SIZE_DOWN/HALTED → floors until cleared.
- Bounds: clamp to [floor, ceiling]; live/tiny-live ceiling = default. Fail closed: missing/corrupt evidence or
  unreadable table → floors + dq_event.
- Loosening applies only at the risk-day roll; intraday only tightening.

### Readings made at implementation (before any replay; each is the conservative side)
1. **Units in the Kelly step.** The LCB is in R per day; `f` is per trade, so the LCB enters `f` as its per-trade
   equivalent, LCB / trades_per_day. Then daily_fraction = f · trades_per_day = LCB / (4·E[r²]), a fraction of equity
   (the "risk_per_trade-equivalent": 1R = f of equity). Read literally (the daily LCB inside a per-trade `f`, then
   times trades per day) the trades would be counted twice and the target overstated by trades_per_day.
2. **A trade's day** is the UTC risk day of its exit (`exit_ns`, epoch ns); the statistic keeps exits strictly before
   00:00 UTC of the decision day. "With evidence" means at least 2 trading days (a standard deviation exists).
3. **Contributing strategy** = any strategy with a demo trade in the evidence. If one has fewer than 20 demo trades or
   fewer than 2 days, no field loosens.
4. **Shadow may only tighten.** The tighten target uses q = min(q_demo, q_demo+shadow); the loosen target uses the
   same minimum, so shadow evidence can hold a loosen back but never cause one. Below the demo minimum (n < 60 or a
   strategy < 20) q_demo is 0: the target is the floors.
5. **The statistic tightens too.** At any evaluation, a field whose quantised-down target level is below its current
   level drops to it at once (may skip steps).
6. **Steps and ladders.** Each field moves on its own ladder: account daily floor→ceiling in 0.5% steps, weekly in 1%
   steps; supervisor daily and weekly in the same number of steps as the account demo ladders (6 and 5) between their
   own floor and ceiling ("scales the same"). The minimum-lot ladder is off → 0.6% → 0.8% → 1.0%, cut at its ceiling.
   A ladder whose ceiling is not above its floor (live) has one rung: the default.
7. **Hysteresis.** A risk-day counts towards the 3 when the continuous target is at least the current value plus half
   a step. The count is per field, of consecutive evaluations at the risk-day roll; it resets when a day falls short,
   after the field loosens (each step needs three fresh days) and on any tighten. "≥ 10 new demo trades since the
   last loosen" and "≤ 1 step/day" are per field. For the minimum-lot field the target is its top rung while its
   conditions hold, and off otherwise.
8. **Cooldown.** Any tighten starts the 5-day block for every field: a field lowered for any reason (statistic,
   ATR, bounds), or a trigger that fires (DD, loss streak, cost, stage, invalid evidence) even with the limits already
   at the floors. A field may loosen again on the 6th risk day after it. The 3-day count keeps running in the block.
9. **Cost.** cost/model above 1.25 → floors at any evaluation; 1.10 to 1.25 inclusive → one step down, applied once
   per risk day (at the roll; the 20-day measure is daily). No measured cost in the window (None) triggers nothing.
10. **Loss streak** = the last 4 exits (demo and shadow, all strategies, by exit time, up to the evaluation time)
    all at r ≤ −0.8: floors for the decision day and the next.
11. **ATR.** A missing 20-day median or 1-year p90 forces the minimum-lot exception off (fail closed).
12. **Fail closed.** Evidence that is missing, does not validate, has a non-finite R, a trade of a strategy without
    a freeze date, a duplicate id, an exit after the evidence's as-of time, or a decision day earlier than the last
    one → floors, reason `evidence_invalid`, and a dq_event. A state row or table that cannot be read, or a change
    that cannot be written → floors and a dq_event.
13. **Bounds can only tighten a stored value.** A stored value is mapped to the highest rung at or below it, so a
    changed ceiling (or a demo account turned live) never raises a limit.

### Amendment A1 (quant review, 2026-10-18, before any replay)
The quant review of 17b0616 changed two rules. Both are frozen like the rest; no replay had been run.

1. **Kelly, per strategy (replaces reading 1 and the pooled E[r²]).** For each strategy s,
   q_s = min(LCB_s / (4·E[r²]_s), N̄_s·LCB_s / (4·E[D_s²])) / 3%. Here D_s are its daily net-R sums, N̄_s its mean
   trades per day and E[r²]_s its own per-trade mean square, never pooled across strategies. Then
   q = min over strategies with evidence, clamped to [0, 1]. The day term binds when losses cluster on the same days.
   Same-day correlated trades then lower q, which the per-trade term alone cannot see.
2. **Minimum-lot cold start: a fixed exploration budget, DEMO only.** The cap is 1.0% (the top rung) for the first 60
   exception trades; the account daily and weekly floors still apply.
   - Every demo exception trade after its strategy's freeze counts toward the 60, including today's.
   - Pre-registered stop: when the running cumulative net R of those trades, in exit order, is at or below −10R
     at any point, the cap is off for good, even if later trades recover. A re-test is a new trial, so a new state
     row. (Trading-safety review of ab060e9: the first version checked only the final total, so the stop depended on
     when an evaluation ran.)
   - Pauses (not a permanent off): the ATR rule (20-day median ATR15 at or above the 1-year p90), SIZE_DOWN/HALTED
     and cost/model above 1.25 pause it while they hold. Drawdown and the loss streak pause it only for their stated
     duration.
   - A paused budget resumes at the next risk-day roll once nothing pauses it, without the 5-day cooldown or the 3-day
     count (intraday only tightens).
   - The 1.10–1.25 cost step does not lower the budget, because its cap is fixed.
   - From n = 60 the LCB rule decides in both directions: off unless demo n ≥ 60 and the exception-trade LCB is above
     0, then up the 0.6 → 0.8 → 1.0 ladder.
   - Live and tiny-live are unaffected (`LimitBounds.build` enables exploration on demo only).
   - The first-day cap is logged in `adaptive_changes` against the floors.

This resolves the deadlock flagged under Consequences: the demo can collect the exception-trade evidence.

### Persistence
core.db migration 4 (additive, after ADR 0032's migration 3): `adaptive_state` (one row per account: values and the
hysteresis counters) and `adaptive_changes` (append-only: account, risk day, field, old, new, reason codes, evidence
ids, epoch_ns). The table names differ from ADR 0032's `limits_state` and `limits_changes`. No JSON state file.

## Consequences
- Limits rise only on demo evidence after a strategy's freeze, slowly (3 days, 10 new trades, one step), and fall at
  once. Live accounts never rise above the defaults.
- Flagged in the first version: the minimum-lot floor is "off", so the £1,000 demo would stop taking minimum-lot
  trades and never collect the evidence that unlocks the cap (a deadlock). Resolved by Amendment A1's exploration
  budget, which risks at most about 10R of exception trades before it stops for good.
- The supervisor fields are computed with the same q as the account; a fleet with any live account uses default
  supervisor ceilings.
- Any change to a frozen rule, a ceiling or a floor is an owner decision and a new ADR.

## Status change 2026-12-05 (CTO): proposed -> accepted, with one recorded gap

Verified against main 1c9bab4e (deployed on every host). Implemented as written:
- The frozen statistic and Amendment A1: daily-sum LCB at t_{0.80} and the minimum across strategies
  (`goldbot/risk/adaptive.py:78,356-385`), per-strategy quarter-Kelly (`:387-423`), the demo minimum of 60
  (`:82`), the 4% drawdown floor (`:87`), the supervisor ladders (`:94`), the minimum-lot exploration budget of 60
  trades and its permanent -10R stop (`:97-98,320`); state and change records `AdaptiveState` / `AdaptiveChange`
  (`:308-345`).
- Persistence: core.db `adaptive_state` and `adaptive_changes` (`goldbot/db/migrations.py:1293-1317`).
- Lane B wiring: the nightly `limits_job` (`goldbot/ops/limits_job.py`, scheduled 23:05 UTC in
  `config/settings.yaml:227`, registered `goldbot/ops/jobs.py:2085-2087,2580`); the engine reads it through
  `AdaptiveLimitsController` (`goldbot/engine/limits_apply.py:194`) selected in
  `goldbot/ops/services/engine.py:1086-1098` when `risk.adaptive_limits` is on (`config/settings.yaml:114`: on).
- Replay tool: `scripts/replay_limits.py` / `goldbot/ops/limits_replay.py`, cost rule included (BACKLOG 255).

Gap (not accepted as done): the "Replay log" above still reads that no replay was run. The rules are frozen and were
meant to be validated by a replay before they decide limits; the controller decided demo limits from lane B until 2026-10-26 (icm-probe
until 2026-10-23) without that validation; since then every enabled demo account is probe_only and runs
StaticController at the demo ceilings. Recorded as finding `ADR0031-REPLAY` in `config/findings.yaml` (owner research-director,
due 2026-12-19; closes when the replay log above records a dated run with its range and result). Scope note: on an ADR
0097 `demo_unlimited` account (icm-probe) the caps this controller sets are lifted by ADR 0097, not by this ADR. Live
and tiny-live never rise above the defaults (`LimitBounds`, ADR 0032 `clamp`). No open HIGH/CRITICAL finding against
this ADR.

## Volatility input removed 2026-12-25 (implementer; CTO ruling 2026-12-21 section 3, option b)

`limits_job` and `limits_replay` compute no ATR15 any more (`atr15_stats` and `atr15_daily_stats` are deleted; finding
ATR15-STORE-COLUMNS). The read was None on each night the job decided for an account (a column name, Run 1 above).
Since 2026-10-26 it has decided for no account, and the store's bars now end on 2026-12-01, too old to be read.
No frozen rule changes: `step` keeps its ATR rules and gets None, "unknown". Against each reading:

| ATR15 | Minimum-lot cap | Daily cap (ADR 0039) | `vol_high` / `k_vol` |
| --- | --- | --- | --- |
| Unknown (each night the job decided, and always after this change) | off (reading 11) | no volatility step | None / 1 |
| Known, below its 1-year p90 | may be on (Amendment A1) | no volatility step | False / 1 |
| Known, at or above its 1-year p90 | off | one step down, no loosening while it holds | True / 0.5 |

Alone, that would be looser than a known ATR15 at its 1-year high: the daily step and the 0.5 factor could not fire while
good fills raise the limits. So without an input `decide_account` holds every limit at its floor (problem
`no_volatility_input`, a dq_event every night; trading-safety 2026-12-25). It keeps the evidence and lowers the ceilings
to the floors (`LimitBounds.held_at_floor`): dropping the evidence would size a losing strategy that has no earlier cut
at the base risk, not at the 0.25% its own fills give. A strategy cut earlier can return to the base, never above it.
No account cap is looser than the same account had before, and a strategy never exceeds base (one cut earlier can recover sooner, with no fixed bound: a synthetic run on 2026-12-26 reached base weeks sooner) with its unknown ATR15. One gap is left against a known ATR15 at its
1-year high: `k_vol` stays 1, so a trade is sized at up to the base risk instead of half of it. No account is affected
while the ADR is parked: every enabled demo account is `probe_only` and runs `StaticController`.

**Condition to un-park, added to the ones in the status line:** before any account has `probe_only: false` with
`risk.adaptive_limits` on, the job needs a volatility input again, on that account's own broker feed (mid of bid/ask,
one definition with ADR 0039 and ADR 0047's `k_vol`: 20-day median of the daily median ATR15 against its 1-year p90),
reviewed by trading-safety and quant. The input must carry its date, source and coverage (at least 358 days of history,
at most 9 days old), checked in code (finding
ADAPTIVE-WITHOUT-VOL-REFUSED). Health check `limits_coverage` WARNs, and the owner is told, if an account turns adaptive without it.

## Cost input removed 2026-12-26 (data-engineer; quant ruling 2026-12-18 A, finding DUKASCOPY-S3-SOURCE)

`limits_job` gives the cost ratio no bars any more, so it reads no market bar at all. The model side of
`cost_ratio_20d` is the spread of the labels' own Dukascopy 15m bars, and those end 2026-12-01 with no free source to
continue them. The broker's bars are no substitute: ruling B3 forbids mixing the two feeds in one cost comparison, and
the definition of the ratio is pre-registered (`goldbot/ops/cost_ratio.py`).

Correction 2026-12-26 (quant ruling, `docs/research/ruling-2026-12-26-dukascopy-bars-back.md`): "end 2026-12-01", here and above,
was out of date. The free feed has served again since 2026-12-19. The decision stands: a weekly pull that can fail
(12-09, 12-12) must not drive a nightly limit. Un-parking may use the bars again.

No frozen rule changes: `step` keeps the cost rule and gets None, "unknown" (reading 9: it triggers nothing), as on any
night since the bars were more than 9 days old. The cost rule only tightens, so losing it alone would be looser than a
measured ratio above 1.10. `decide_account` therefore holds every limit at its floor without the bars (problem
`no_cost_input`), by the same `LimitBounds.held_at_floor` as `no_volatility_input` and on its own: a volatility input
does not lift it. The evidence is kept, so a losing strategy is still cut. The gap that section names is the same here: a
strategy cut earlier can return to the base, never above it, when a measured ratio above 1.10 would have kept it down.
No account is affected while the ADR is parked.

**Condition to un-park, added:** a cost input. Either the label bars reach the window again, or quant signs a new
definition on the broker's feed (conditions B1-B9 of the ruling). `limits_coverage` WARNs until both inputs are there.

## Absent closed trades 2026-12-31 (finding CLOSED-TRADES-ABSENT)

Run 1 above was fed no demo trades and nothing said so. `decide_account` now asks `goldbot/ops/closed_evidence.py`
whether closed trades are missing. An account that never closed a trade, by an aux.db that can say so, is decided as
before. Every limit is held at its floor (`held_at_floor`), with one dq_event `closed_trades_absent` per decision, when:

- the record holds nothing but the exploration or probe ledger shows closes;
- the broker ledger saw a position closed that no record holds, whatever else the record has;
- the record holds fewer trades up to a broker-ledger report than that report counted (new closes never make up for it);
- aux.db is absent, has no ledger tables or cannot be read, so nothing can be told.

The trades still in the record stay demo fills: they cut a strategy and latch the A1 stop as ever. `LimitBounds.no_rise`
then refuses every step up of a strategy's risk and starts its 3 qualifying days again. Reading (b) changes in one
point: a record with unreadable lines is held the same way (its event is still `adaptive_limits_evidence_missing`), so a
torn line no longer switches off the cut of a losing strategy. No frozen rule changes.

A replay's state snapshot must include aux.db. Without it, or with any of the gaps above, the replay names the problem
on every day and holds the floors: such a run validates nothing.
