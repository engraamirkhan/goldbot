# 0115: Retire the vantage-demo account and host (G5)

Status: accepted (CFO + CTO, 2026-11-30, independently; G5 of the 2026-11-30 red-team)

## Context
`vantage-demo` became the third learning host on 2026-10-26 (PD, owner: "all three accounts learn"). Since
2026-11-04 it has traded 10 instruments that no other account trades, beside its gold (XAUUSD+). The evidence at the
2026-11-30 red-team:
- **No evidence.** In W48 it made 0 strategy rows and 0 fills (325 exploration candidates, 0 taken). Its weekly
  self-retrain never trained on a featured row: on 11-20 `ok` with 0 rows with features (1,145 without a snapshot),
  and on 11-27 an `error` (KeyError 'arm_id', fixed in #564).
- **No route to G3 in time.** At that rate it cannot produce G3 evidence by 2027-01-15. No strategy card names a
  vantage cell or any of its 10 instruments.
- **Harm to icm.** The self-retrain run judged every broker seen in `exploration_obs` in one Holm family. Any broker's
  failed read put the whole run on hold (quant (a)), so vantage's failure on 2026-11-29 held icm's activations.
  Turning the account off does not stop this alone: vantage's rows keep it in `exploration_obs`.
- **Cost.** About £4.52 a month (the OCI VM measured on the bill, not the £3.57 quoted), and engine time on the shared
  brain: 273 pass-budget overruns in 7 days (CTO F1).

## Decision
1. **The account is off.** `config/accounts.yaml` `vantage-demo` `enabled: false`, with a dated comment. No limit,
   arm or budget line changes; its block is kept as written so a reversal is one line.
2. **The weekly retrain reads only live learning brokers** (`goldbot/ops/jobs.py` `self_retrain`). The run list is the
   brokers of the enabled accounts with exploration on. A broker in `exploration_obs` outside that list is retired:
   - never read: not `compute_broker`, not its journal for capped days, so missing or broken vantage data cannot fail
     the run;
   - no `self_retrain_runs` row and no judged pair, so the Holm family is the enabled brokers' only;
   - its active models are demoted with the reason "broker retired: no enabled account" (fail closed: nothing serves
     that no run watches).
   A failed read of an ENABLED broker still holds every broker (quant (a) kept). The spec (sr-v2/sr-v3) is unchanged:
   this is which brokers run, not how a broker is judged.
3. **The host.** The VM is stopped on 2026-12-04 and deleted on 2026-12-18 unless a reversal trigger fires first.
4. **Data is kept.** The vantage store, journal and aux.db rows (exploration, replay, costs, snapshots, models,
   self_retrain_runs) are NEVER deleted on the brain. ADR 0114's L_REF and s_REF already froze their vantage inputs by
   sha.

## Consequences
- **Money.** About £4.52 a month saved from 2026-12-18 (stopped from 12-04: compute stops billing, the boot volume
  bills until deletion).
- **Instruments leave demo.** GBPJPY, EURGBP, EURJPY, AUDJPY, EURAUD, GBPAUD, BTCUSD, XAUJPY, USINDEX and US30 are
  traded on no account. No card needs them. Research on their Dukascopy history is unaffected.
- **Open positions.** A disabled demo account's engine starts only to wind down while a position of its own is open
  (entries refused, exits run: `goldbot/ops/services/engine.py` `disabled_wind_down`) and refuses to start once flat,
  so exits are never cut off. The VM is stopped (12-04) only after that engine reports flat.
- **Code paths.** Deploy, health, tick, cost and the scheduler build from `enabled_accounts()`, so the account drops
  out of them without code. The self-retrain run was the one path that read brokers from the data, not the accounts.
- **ADR 0063.** The `vantage-live-obs` observe lane ends: it ran on the Vantage box, and has no consumer (no
  pre-registration reads its tables). Amendment note added there.
- **Reversal triggers** (any one; then `enabled: true` + restart, VM rebuilt per RUNBOOK if deleted):
  - a strategy card frozen by 2026-12-18 needs a second broker's forward data;
  - the owner asks for a Vantage real-money route;
  - the quant rules that A8 parity without vantage voids sr-v3.
- **Rollback of the code** is a revert; with vantage enabled again, its broker is back in the run list on the next
  Sunday and judged as before.
