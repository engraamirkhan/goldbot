# 0125: Focus of record: box-learn-v1, no spend until proven

Status: accepted (owner, 2026-12-15). Recorded by the program director. Amends ADR 0106 (aims, objectives and goals
of record): it keeps 0106's risk goals, promotion rules, benchmarks, sealed holdout, rebuild rule and survival
ordering, and replaces 0106's breadth aims, the model-family portfolio A-G and the multi-horizon trading objective
with the single focused aim below.

## Context
On 2026-12-15 the owner set the focus of the program. His decisions, verbatim:

1. On the OCI upgrade: "without proven strategies for the system to be profitable, i am not adding further costs".
2. "yes lets focus on it, and remove anything else from the system to make it light weight and focused".
3. "it can learn from break and close box strategy together with money flow indicator and as many as required".
4. "the deep learning model should focus on the levels to enter and exit based on indicators".
5. "for multiple time frames" and "on 15 min, 1 hour, 4hour in particular".
6. "and learn which combination of indicators are profitable".
7. "just trade every break and close from level to enter to the next box, and then form sufficient data, learn which
   trades were profitable and why, multiple indicators could be used to test various models, backtested and then run
   live".
8. "you can leave the sl and not set and then learn which sl to use, but you can take almost all trades and close
   this way".
9. "and remove all other stuff, that is not going to be used".
10. "the system will use 0.01 per xauusd trade per account"; then "can be adjustable but later"; then "in fact should
    be adjustable but default should be 0.01 at a given time".
11. Every break traded as soon as possible, to start collecting demo data (relayed by the coordinator, 2026-12-15):
    the demo take-all arms do not wait for the January restart round.

Still standing from earlier directives: "the system should retrain and fine tune weights based on the output"; real
money only through the live unlock and the typed phrase; the RiskGate is the only path to an order; survival first,
then consistency, then return (ADR 0106).

**Where the program stands (2026-12-15).** No strategy is profitable. Demo cumulative net is about -£1,185
(scorecard 2026-12-15, demo accounts only), and 0 of the running arms beat their matched random twin after BH. geo-v1
read ABSTAIN on 12-12 and is closed. rl-v1 closed on 12-05 when its encoder failed the stability gate. 0 self-retrain
models are served. The owner's own method, box break+close + MFI (H-50/R-15), read gross +0.030 R a trade (t 1.61,
not significant at K ≥ 108) and net -0.297 R a trade on 15m: no gross edge is established. Breadth (families A-G,
about 25 instruments, every style, hundreds of arms, autonomous discovery) used thousands of trials and produced no
survivor. The line that is left is the owner's method with learned levels and stops, and the open question is whether
learned entry, stop and exit levels and indicator filters create a gross edge that survives costs.

Inputs: the box-learn-v1 card `docs/research/prereg-2026-12-15-box-learn-v1.md` (H-114, branch research/box-learn-v1,
quant SIGN WITH CHANGES, being revised); the research-director W0 ruling `docs/research/ruling-2026-12-15-focus.md`
(branch research/focus-w0-1215, quant co-signed: retires the 10 running arms K-neutral, closes the sr-v2, sr-v4,
exploration-learner, recalibration-p9 and monthly-walkforward specs); the CTO focus removal plan of 2026-12-15 (waves
W0-W5, base main 3161fd5e).

## Decision

### 1. The aim of record
**Find out, honestly and at no added cost, whether trading every gold box break+close is profitable after realised
costs when its entry, stop and exit levels are learned from point-in-time indicators (MFI and as many others as
required) on 15m, 1h and 4h. If it is, serve it on demo with continuous retraining, and offer it for real money only
after a demo forward pass.** One instrument (XAUUSD), one family (box break+close; timeframe is a variant), one
research line (box-learn-v1). Nothing else is researched, traded, served or kept.

Aims of ADR 0106 that stay, read through this focus: 1 (grow capital at the best risk-adjusted rate after all costs),
2 (protect capital first), 4 (any account size without redesign; real money from £20), 5 (adapt and improve without
human intervention: here the retraining loop of section 4), 6 and 7 (its own clean point-in-time gold dataset; train
only on what was knowable). Aim 3 (four horizons from one platform) is replaced by the one family on 15m, 1h and 4h.
2h, 1d and 1w are read as variants of the same pooled model where the card allows, and 5m only if the card's Stage 0
cost bar admits it.

### 2. What it replaces (superseded in part)
- **ADR 0106:** aim 3; model families A-G as a portfolio (B order book, D RL, E LLM features and G ensemble are not
  pursued; A appears only as the levels NN, C only as its LightGBM control, F only where it already feeds the
  RiskGate); the objectives "collect order book, news and fundamentals", "keep delisted assets, adjust for splits",
  "test LLM components after their cutoff" and "one strategy module per horizon, capital by live performance and
  correlation"; decision 7's monthly walk-forward schedule (replaced by the card's weekly refit and nightly
  fine-tune, which is more frequent); and all sizing by equity or R: the objective "size positions as a percentage of
  equity, scaled by volatility" and the use of decision 2's "risk per trade ≤ 1 % of equity" as a sizing input
  (replaced by the lot setting of section 4a). That 1 % stays in force as the per-trade cap, now a refusal (section
  4a), with 0106's daily loss limit, drawdown halt and order-size cap.
- **Sizing by equity, R, Kelly or a model** in **ADR 0004** (timeframes opened by balance through risk-based sizing),
  **ADR 0031** (adaptive risk per trade), **ADR 0039** (dynamic per-strategy risk), **ADR 0042** (live at 0.5 %
  sizing) and **ADR 0098** (fractional-Kelly sizing): replaced by the lot setting of section 4a. Their loss limits
  and refusals stand.
- **ADR 0029** (continuous research loop across all styles), **ADR 0058** (autonomous strategy discovery),
  **ADR 0087** (machine-registered demo arms), **ADR 0090** (discovery nightly on the brain): one research line only.
- **ADR 0074** (multi-instrument engine symbol books): gold only.
- **ADR 0059** (TradingView author ideas): no consumer.
- **ADR 0095** (demo learning cohort) and **ADR 0049** (200-per-account exploration volume budget): the only demo
  arms are box-learn-v1's.
- **ADR 0111** (fitted self-retrain filters gate demo entries): sr-v2 is closed; box-learn-v1's own gate replaces it.
- **ADR 0116** (keep vantage-demo as the third learning account): no paid host is kept or replaced for learning
  volume (section 6).

Each of these carries a "Superseded in part by ADR 0125" line. Their money rails, safety rules and records stand.

### 3. Removal is a commitment
**Everything that box-learn-v1 and the money rails do not use is deleted:** code, tests, config, services, timers,
scheduler jobs, dashboard pages, docs and data feeds. The end state is "removed"; git history is the archive. "Kept
but off" is not an end state. It is allowed only between waves, never after W5.

Kept (used): the RiskGate, supervisor, engines and MT5 bridges, approvals and Telegram, the dashboard pages the
owner needs (entry status, health, positions, approvals, progress, the box-learn reports), news and the calendar
(they feed the RiskGate shock and tier-1 blackout), costs of record and the broker ledger, reconciliation, backups and
restore drills, deploys, governance (findings register, daily and monthly review, scorecards), bars and the
point-in-time store, and whatever the box-learn-v1 card names (features up to the 40 cap, the box and MFI replica,
labels, history replay, the learning contract, leak and discipline tests). Until the card freezes its feature list,
the feature store and feature code stay.

Waves (CTO plan). Each wave is one PR with green CI and a per-account rule-4 check, and each wave deletes its own
docs together with its code:

| Wave | Content | Deploy |
|---|---|---|
| W0 | This ADR; the research-director ruling (10 arms retired K-neutral, five specs closed) | none (docs) |
| W1 | Turn off: 14 scheduler jobs, the TradingView ideas service, four dead health checks; arms marked retired; an `entry_status` state "no armed strategy (focus 12-15)" so silence is not a page | brain only, no MT5 restart |
| W2 | Delete research-only code with its tests and docs: sprint3000, catalogue, eval2, position research, autodisc, discovery, generator, director, population, weekly review and inbox, twin report, model zoo, TradingView (ideas, author scores, webhook unless the card uses it), sr-v3, the RL and dp/seq1 research parts, kog_weekly, the in-app LLM staff agents, and any other module with no consumer outside the engine and the bridge set | brain only |
| W3 | Engine: HAR refusal and its jobs, sr-v4 inputs, weekend lane, exploration pyramid, red-box week, arm-registry hot-load, non-box arm rules and non-box specialists, the allocator; retired rows load with no rule (exits stay) | brain only, trading-safety review and PRC |
| DR | December restart round, for data: register the box-learn-v1 take-all arms in `config/accounts.yaml` (15m, 1h, 4h on each demo account), ship the new `box_level_break` rule (wide disaster stop, time exit) and the per-account lot setting (section 4a). Nothing else rides it | once the rule passes trading-safety review: after 21:00 UTC on a weekday or Sat 2026-12-19 / Sun 12-20; one MT5 box at a time, icm-probe first |
| W4 | Bridge set (second MT5 restart round): settings research and TradingView blocks, unused config fields, non-gold instruments and arm lists, RL/DP serving, unused run.py commands, multi-instrument dashboard pages, swap reconcile; the box-learn-v1 serve wiring ships here | one MT5 box at a time, outside market hours |
| W5 | Docs and register: RUNBOOK and guides cut to what exists, register and backlog rows closed by a reviewed edit of their check (never deleted), merged worktrees pruned | none |

A subsystem the CTO plan does not name goes to the earliest wave whose file boundary allows it (W2 for brain-only
code, W3 for engine code, W4 for the bridge set). Retired arm rows, K rows, registry rows, labels and audit tables are
records, not code: they are kept.

**Trade-off recorded (owner direction 2026-12-15).** Two MT5 restart rounds instead of one: the December round DR
registers the take-all arms and the `box_level_break` rule, and W4 in January does the remaining bridge-set removals.
The cost is a second bridge restart on every box (ADR 0094 risk: a bridge that does not come back within 60 s). DR
limits that cost by carrying nothing but the arms, the rule and the lot setting, running outside market hours, one
box at a time, icm-probe first, with rollback timed. The gain is demo fills from about 2026-12-21 instead of
2027-01-04, about two weeks sooner, on the same rule the history labels use, so the fill-vs-label gap is measured
before any model serves. The replay label used for the daily fill-minus-replay gap applies the demo order's disaster
stop, time exit and lot; the no-stop learning label is a separate column and is never differenced with fills. Stage A on history and Stage B do not wait for either round.

### 4. Objectives
**Data (Stage A).**
- Take every box break+close on history on 15m, 1h and 4h (and the card's other variants), 2003-05 and 2006-2025,
  with the holdout 2025-10-01..2026-09-30 refused. History carries **no stop**: each candidate is labelled from its
  1m path to the next box, so the stop is learned, not set.
- Charge realised costs of record by session (the card's cost multipliers), and report cost in R per timeframe,
  label-blind, before any fit (Stage 0).
- On demo, from the December round DR, run take-all arms on 15m, 1h and 4h. Their orders carry only a wide
  disaster stop and a time exit, at the account's lot setting (section 4a). The RiskGate is unchanged in every
  refusal and exits are never gated.
- The data-engineer owns sufficiency: a short pool is a data problem with a route, not a conclusion.

**Learning (Stage B).**
- Learn entry, stop and exit levels from indicators: the levels NN against the LightGBM control and rule lists, as
  the card fixes. Every deep model must beat the LightGBM control or it is not served (0106 decision 3 kept).
- Learn which combinations of indicators pay: at most 40 rules, confirmed once on test_old and once on confirm with
  BH-FDR, labelled "confirmed (confirm-seen)" or "descriptive, not an edge". This read runs whatever the model
  verdict.
- The PASS rule, controls, K (3 registry trials, +42 K_eff) and read-once ledger are the card's; none is changed here.
  The six BXL demo rows (section 7) book six learning-class K rows in addition to the card's 3 registry trials, within
  the quarter's budget.

**Demo (Stage C), only after a learn PASS and both reads.**
- Shadow bootstrap, then champion serving on demo, fail closed, the RiskGate the only path to an order.
- Outcome retraining: nightly head fine-tune and weekly full refit, promoted on the forward read only (the owner's
  "retrain and fine tune weights based on the output").
- A weekly combination table recomputed from demo outcomes.

**Live.**
- Real money needs a new card, BH at real K on live fills, the paper-to-tiny-live gate recorded, and the owner's
  `unlock_live` with the typed phrase. Real-money entries keep the owner's one-click confirmation; exits stay
  automatic. The real-money risk goals of ADR 0106 decision 2 apply unchanged.

### 4a. Sizing: one lot setting per account, default 0.01
- The lot of every XAUUSD trade is **one adjustable per-account setting, default 0.01**. At any given time every trade
  on that account uses that one setting, demo and any later real money alike. There is no sizing by % of equity, by
  R, by volatility, by Kelly or by any model: **models never size trades.**
- The setting can be changed at any time within the RiskGate limits. On demo the team changes it and reports it.
  **Raising it on a real-money account is the owner's decision.**
- The RiskGate stops computing a size and keeps every refusal: the per-trade risk cap, daily loss limit, drawdown
  halt and kill switch, margin floor, order-size cap, spread, blackouts and stale data. A trade the gate would refuse
  at the set lot is refused, never resized down. ADR 0106's daily loss limit and drawdown halt stay as limits.
- **The per-trade cap stays a refusal.** A trade whose loss at the set lot to its stop exceeds the per-trade cap (1 %
  of equity on real money, ADR 0106 decision 2) is refused, never resized. On demo nothing changes (`demo_unlimited`,
  ADR 0097). Changing the real-money cap is the owner's decision; this ADR does not change it.
- R is still the research unit (the card's labels, reads and PASS rule are in own-stop R and ATR). Money reads are
  in £ at the lot actually traded.
- Honest consequence for real money from £20: one 0.01 lot of gold is about 1 oz, so on a small account the cap
  refuses most box trades at the set lot (a $20 stop needs equity of about £1,600 to fit under 1 %). That is the
  intended result, not a fault to work around. The real-money card must state, at the set lot, the stop distances
  it trades, the worst single-trade loss and the account balance at which the cap admits them; residual loss beyond
  the stop (gaps, slippage) is reported, never used to resize.
- The setting ships in round DR (config in the bridge set) with trading-safety review; the code that sizes by risk
  goes in W3 (engine) and W4 (bridge set), with its docs; the per-trade cap check stays, as a refusal.

### 5. Measurable goals with dates
Dates are targets the program director re-plans the day one slips; a verdict date is never moved to wait for a
better number. Each goal has one accountable role.

| # | Goal | Accountable | Date |
|---|---|---|---|
| F1 | W0 merged: this ADR and the ruling on main | program-director | Wed 2026-12-16 |
| F2 | box-learn-v1 card frozen (quant signature on the revision) before any label exists | research-director | Thu 2026-12-17 |
| F3 | W1 deployed; no scheduled job, service or arm outside the kept list; health reads "no armed strategy", not a page | sre | Thu 2026-12-17 |
| F4 | Stage 0 cost table (label-blind) | ml-researcher | Fri 2026-12-18 |
| F5 | **Stage A history labels done**: every candidate on 15m, 1h and 4h labelled from the 1m path, coverage ≥ 0.80, leak suite green | data-engineer | Mon 2026-12-21 |
| F6 | W2 merged (research-only code, tests and docs deleted) | cto | Tue 2026-12-22 |
| F7 | **Stage B verdict** (PASS, NULL, ABSTAIN, HARMFUL or NOT_READY, per the card) and the combination table, written | evaluator | Wed 2026-12-23 |
| F8 | After a learn PASS only: test_old and confirm read once each | evaluator | Tue 2026-12-29 |
| F9 | W3 deployed (engine) | cto (trading-safety-reviewer signs) | Wed 2026-12-30 |
| F10 | **Demo take-all arms live on 15m, 1h and 4h** at the 0.01 default, in the December round DR | sre (trading-safety-reviewer signs the rule first) | **Mon 2026-12-21** (target, conditional on the review; restart after 21:00 UTC on a weekday or Sat 12-19 / Sun 12-20) |
| F10b | W4 deployed: remaining bridge-set removals and the box-learn serve wiring (dark unless F8 passed) | sre | restart Sat 2027-01-02 to Sun 01-03 |
| F11 | **W5 complete**: everything unused is removed; docs, RUNBOOK and register match the code; footprint measured (services, jobs, LOC, RAM) against the CTO plan's targets | cto | **Fri 2027-01-15** |
| F12 | Stage C shadow look passes (≥ 20 session days and ≥ 200 rows, above C_best and C_rand) and the champion serves on demo | research-director | earliest Mon 2027-02-01 |
| F13 | Futility: no champion on demo by this date closes the card | research-director | 2027-03-31 |
| F14 | **Demo forward pass**: the champion meets 0106's goals for at least 60 trading days and 3 calendar months on demo at the account's lot setting and within 0106's daily loss and drawdown limits, above C_best, the random control and buy-and-hold after costs | evaluator | earliest Mon 2027-05-03 |
| F15 | Real-money card offered to the owner (section 4, Live) | program-director | only after F14; no date promised |

**Condition for any spend.** No added spend (hosts, data, paid plans, compute) until a strategy is proven, which here
means F14 has passed. Until then all proof work runs on free resources: the Mac for history work, the Always Free
brain for nightly fine-tunes and serving. A spend proposal after F14 goes through the CFO and CTO and then to the
owner, who decides.

**Condition for real money.** F14 passed, the real-money card passed, the gate recorded, and the owner's unlock with
the typed phrase. Nothing else opens it.

### 6. Hosts and spend now
The owner declined the OCI upgrade. The MT5 VMs that relied on it may be reclaimed by the provider; that is accepted.
A reclaimed box is a health state (`reclaimed`), not an incident: entries on that account halt, exits on the
surviving bridges keep running, broker-side stops on any open position are proven, and the box is rebuilt from
backups only on free capacity. No paid replacement is bought. Existing paid hosts are reviewed by the CFO and CTO at
W4 and released if box-learn-v1 does not need them.

### 7. Take-all data arms and the evidence rule (amendment, 2026-12-15)
The owner's instruction of 2026-12-15 ("just trade every break and close ... form sufficient data, learn which trades
were profitable and why") requires demo arms that trade before any history pass exists. The evidence rule
(EVIDENCE-ONLY-ORDERS, owner 11-22) still applies to every other arm. A Stage A build is descriptive and is never
booked as a pass.

Only the six arms BXL15, BXL1H, BXL4H, BXLC15, BXLC1H and BXLC4H are exempt. They are named in a frozen in-code
list (`EVIDENCE_EXEMPT_DATA_ARMS`). The exemption holds only while a row carries all of: role `learning`, a k_id
booked by the evaluator, a linked replay-only twin, `loss_cap_gbp`, `until`, `max_loss`, and accounts that are demo
and probe_only. A row that is missing any one of these is demoted at load, as before.

The arms are bounded by three rules:
- each trade's broker stop is held to the card's per-trade max_loss;
- an arm is retired automatically at its £150 loss cap, or after 3 disaster-stop exits in 5 session days;
- the evaluator reads the fill-minus-replay gap daily until it is automated (by 2027-01-02).

The exemption never extends to real money.

### 8. Training continues in capped rounds (amendment, 2026-12-24)
**Owner directive, 2026-12-24**, on hearing that Stage B was a one-time read: "no, keep training the models on historical
data until the models are optimized for winning trades"; "for 15 min, 1hr, 4hr and daily"; "use synthetic data to have
enough data for training". Recorded by the program director from the project memory note of that day.

It supersedes, from that date, every clause here and in the box-learn-v1 card that closes the family after one non-PASS.
The conditions are the quant ruling `docs/research/ruling-2026-12-24-box-learn-rounds.md`:
- box-learn-v1 is recorded NOT_READY: its read crashed on a missing library before anything was scored. It is no evidence
  either way, and it is not run a third time.
- Training continues as **box-learn-v2**, a new card and family with its own K: at most 3 rounds of at most 2 new
  configurations, one nomination for the whole line, ending 2027-03-31. The windows not yet read stay sealed for that one
  nominee. Refits of a frozen procedure may continue after the cap; new design rounds then need new data.
- The objective is net profit after costs, with win rate reported beside it. 1d is trained and reported without a verdict.
- The hosts, spend and live rules of this ADR, and the G3 test of 2027-01-15, are unchanged.

## Consequences
- Every card, job, page and report is judged against section 1. A proposal outside it is declined without a review
  round; it can come back only as an amendment to this ADR by the owner.
- ADR 0106's risk goals (decision 2, including the 1 % per-trade cap, kept as a refusal under section 4a; only sizing
  by risk is replaced by the lot setting), benchmarks (4), sealed holdout (5), promotion and real-money rules (6),
  rebuild rule (7, schedule aside) and the survival > consistency > return ordering stand unchanged. No risk limit
  loosens.
- G3 (`docs/research/prereg-2026-11-26-g3-read.md`) is read on 2027-01-15 as signed. Route A closed empty (K 0).
  Route B's 2027-01-03 and 2027-01-10 sr-v2 runs were removed by the 2026-12-15 focus ruling, so by G3-D (missed runs
  give MAINTENANCE, no extension) the verdict is **MAINTENANCE**, posted on #34 that day with this reason. The
  owner's 2026-12-15 focus directive is recorded on #34 as the G3-F override under which box-learn-v1 runs; the
  published verdict stays MAINTENANCE.
- A box-learn-v1 PASS does not by itself end G3 MAINTENANCE: it continues under the recorded owner override, and
  ends maintenance only if the quant-reviewer signs it as a G3-F(3) new-mechanism card before its read.
- The 2027-01-15 check of F5, F7, F10 and F10b (met, or a written reason and a new date) is a program milestone
  review on the day of W5 (F11). It is not G3 and does not change G3's verdict.
- K: the W0 retirements are K-neutral; box-learn-v1 books 3 registry trials and +42 K_eff under its card, plus six
  learning-class K rows for the BXL demo rows (section 7). The Q4
  budget and the retired-family exploration cap apply as the card states; a budget raise stays an owner decision.
- The honest prior is low: the card puts P(learn PASS) at about 8 % and P(PASS through test_old and confirm) at
  about 3 %. An ABSTAIN or NULL is a result: the finding "box breaks do not pay at realised costs on any learned
  level set" is reported to the owner the day it is read, and the R-20 exception closes as the card states.
- Docs: DESIGN, ROADMAP, OWNER_GUIDE, README and TRADER_LIFECYCLE are updated with this ADR. Subsystem docs carry
  "removed in W<n> (focus 2026-12-15)" until their wave deletes them.
