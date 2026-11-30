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
2. **Learning reads only live learning brokers** (`goldbot/ops/jobs.py` `learning_brokers`, used by the weekly
   `self_retrain` and the nightly `exploration_learn`): the brokers of the enabled accounts with exploration on, minus
   `research.self_retrain.retired_brokers` (settings.yaml: `[vantage]`). A broker in `exploration_obs` outside that list:
   - is never read: not `compute_broker`, not its journal for capped days, not its minutes in the nominal-snapshot
     audit, not the nightly learner, so missing or broken vantage data cannot fail the run;
   - has no `self_retrain_runs` row and no judged pair, so the Holm family is the enabled brokers' only (prereg
     amendment 2026-11-30 in `prereg-2026-11-24-self-retrain.md` section 3, 0 K);
   - has its active models demoted (fail closed: nothing serves that no run watches). Listed in `retired_brokers`:
     reason "broker retired: no enabled account", quiet. NOT listed: reason "broker dropped: not retired by ADR
     (exploration off?)", and the job's health and the `self_retrain` health check WARN (quant C1 on 023727d2); the
     job also WARNs "learning off: no enabled exploring broker" when the list is empty.
   - A failed demotion is logged and reported; it never holds an enabled broker (quant L2).
   **Turning exploration off on every account of a broker demotes its active models;** turning it back on does not
   restore them: they wait for the next weekly gate (two consecutive passes, as for any model).
   A failed read of an ENABLED broker still holds every broker (quant (a) kept). The spec (sr-v2/sr-v3) is unchanged:
   this is which brokers run, not how a broker is judged.
3. **The host, in this order** (trading-safety finding 1), after Fri 2026-12-04 22:00 UTC (weekend cut):
   1. Pre-stop checks on vantage-demo, all of them:
      - its engine is active and wrote its state after the weekend cut;
      - zero positions on the account AT THE BROKER, BTCUSD (24/7) and every instrument magic included;
      - no broker pending orders; no `pending_orders` rows `sending` or `ambiguous`; no `unconfirmed_orders`;
      - its deals reconciled.
   2. A last M1 reconcile and journal pull from the vantage host into the brain store, with a sha256 manifest of the
      vantage store (quant section 4), kept beside the store.
   3. `systemctl disable --now goldbot-engine@vantage-demo` on the brain.
   4. Brain deploy of this change, then the tunnel, then the watchdog config.
   5. VM stop. Deleted 2026-12-18 unless a reversal trigger fires first.
   If the account is NOT flat at step 1 (trading-safety round 2): do NOT merge or deploy this change. Once
   `enabled: false` is deployed, health, positions, the dashboard and Telegram status stop covering the account
   (`enabled_accounts()`), so a wind-down would run unmonitored. Instead keep vantage-demo enabled and monitored, keep it trading under its normal caps (never the owner `/halt`: it is global and stops every account's entries, icm included; there is no per-account halt today), and repeat step 1 each cycle until it
   is flat. Only then run steps 2-5. The tunnel and the vantage watchdog entry stay in place until flat.
   **Merge hold.** The routine cycle deploys main, so this PR is merged only inside the window, after step 1 passes
   (never with auto-merge), and step 4 follows at once.
   Prerequisites, owned elsewhere: the sr-v3 card's owner pins A8's Vantage leg to the window of the step-2 manifest,
   written in the sr-v3 card before the D-9 / D-7-X6 reads (this ADR does not edit that card). ADR 0114's frozen
   `L_REF`, `S_REF` and `L_REF_INPUT_SHA` are committed in `goldbot/research/history_rows.py` (checked 2026-11-30), so
   no rebuild needs the vantage host.
4. **Data is kept.** The vantage store, journal and aux.db rows (exploration, replay, costs, snapshots, models,
   self_retrain_runs) are NEVER deleted on the brain.

## Consequences
- **Money.** About £4.52 a month saved from 2026-12-18 (stopped from 12-04: compute stops billing, the boot volume
  bills until deletion).
- **Instruments leave demo.** GBPJPY, EURGBP, EURJPY, AUDJPY, EURAUD, GBPAUD, BTCUSD, XAUJPY, USINDEX and US30 are
  traded on no account. No card needs them. Research on their Dukascopy history is unaffected.
- **Open positions.** A disabled demo account's engine starts only to wind down while a position of its own is open
  (entries refused, exits run: `goldbot/ops/services/engine.py` `disabled_wind_down`) and refuses to start once flat,
  so exits are never cut off. Even so, the change is deployed only once flat (section 3), because a disabled account
  drops out of health and position monitoring. The VM is stopped (12-04) only after the account is flat. Backlog:
  health and `engine_state_files` should keep showing a disabled account whose engine file reports open positions.
- **Code paths.** Deploy, health, tick, cost and the scheduler build from `enabled_accounts()`, so the account drops
  out of them without code. The self-retrain run and the nightly learner were the paths that read brokers from the
  data, not the accounts; both now read `learning_brokers`.
- **ADR 0063.** The `vantage-live-obs` observe lane ends: it ran on the Vantage box, and has no consumer (no
  pre-registration reads its tables). Amendment note added there.
- **Reversal triggers** (any one; then vantage-demo `enabled: true`, `vantage` out of
  `research.self_retrain.retired_brokers`, restart; VM rebuilt per RUNBOOK if deleted):
  - a strategy card frozen by 2026-12-18 needs a second broker's forward data;
  - the owner asks for a Vantage real-money route;
  - the quant rules that A8 parity without vantage voids sr-v3.
- **Rollback of the code** is a revert; with vantage enabled again, its broker is back in the run list on the next
  Sunday and judged as before.
