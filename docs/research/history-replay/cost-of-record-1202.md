# Cost of record, 2026-12-02 rebuild

Quant ruled GO-with-changes on `cor-2026-12-02.1` three times:
1. F1-F5.
2. On re-verification, rulings 1 (missing session cells) and 2 (stale requested quotes).
3. Option (b) for ruling 2: measure quote age against the decision journal's close attempt.

The table was unmerged and unpinned, so it was rebuilt under the same version name each time.

The window is **2026-11-08T22:00 .. 2026-11-27T22:00 UTC**: opportunity days Mon 11-09 .. Fri 11-27, **15 session
days** (F3). The fills come from the two ICM demo accounts and the Vantage demo account. ICM has no fills on 11-23.
Vantage has fills only on 11-10 .. 11-20 (9 days); it placed none after 11-20.

The new table is `config/cost_of_record_cor-2026-12-02.1.yaml`. These are unchanged:
- `cor-2026-10-31.2` (`config/cost_of_record.yaml`);
- `cor-2026-11-15.5` (`config/cost_of_record_v3.yaml`);
- `arm_costs.yaml`.

**F8: no existing pre-registration is re-pinned.** A re-screen under a new version is a new registry trial and is
counted in K. It never amends a trial already run.

Build:
- Run on the brain as the service user under `ProtectSystem=strict`, with `aux.db` opened `mode=ro`.
- The branch's builder was sent over stdin with its sha256 checked. The table went to stdout and the quote-age
  distribution to stderr. Nothing was written under `config/` on the brain or copied to it.
- The committed file is that output.
- The window is November 2026, outside the holdout.

## What changed in the builder

- **F1: a stop is charged once.**
  - An exit at the initial stop is charged as overshoot. Its exit leg used to be charged again through exit slippage.
  - `read_frames(stop_legs=False)` drops those legs: **468 across all instruments** (`source`). About 407 of them are
    gold: ICM 328 and Vantage 79 (diagnostic count). The diagnostic's looser join finds 474, because it does not
    require a fill price on the trade.
  - An earlier version of this note said 459. That was wrong: it came from the ex-Thanksgiving sensitivity build.
  - Moved-stop exits keep their legs.
  - `stop_legs=True` is the default, so a like-for-like read against `cor-2026-10-31.2` (the cost refresh check) is
    unchanged. The builder passes False.
- **F4: a non-positive spread is quarantined, not priced as free.**
  - This covers an entry with `spread_usd <= 0` and a probe whose exit ask <= exit bid.
  - 11 were quarantined. The Vantage EURAUD cell is gone.
- **F2 and ruling 1: unpriceable cells.**
  - A cell is `sparse` when it has fewer than 30 fills or fewer than 5 opportunity days. `ArmCosts` raises for a trade
    in a sparse session: "cell <broker>/<session> is sparse on <version>: unpriceable, exclude the session".
  - A session with no cell raises: "no cell <broker>/<session> on <version>: unpriceable, exclude the session". It
    never falls back to the pooled cell.
  - `all` is read only when it is asked for by name, and is refused if sparse.
  - `screen_charges` prices the round trip and the overshoot only for the session labels it is given. The
    outside-session label "" takes the dearest session cell that exists and is not sparse.
  - Older tables load with `sparse: false`.
  - **Pre-registration rule:**
    - A screen may exclude a session only if its pre-registration says so before the run.
    - The screen reports how many trades it excluded.
    - Dropping trades after a run breaks the pre-registration.
- **F5: `build_table(cluster="day")`** resamples whole opportunity days. It is a reported line, not the charge.
- **Ruling 2, option (b): stale decision quote.**
  - An exit leg's requested price and its `ts_utc` are the engine's held quote and that quote's tick stamp. The close
    attempt that produced the leg is journalled in `decisions` on the wall clock.
  - After the F1 and target filters, each leg is joined to the successful close attempt of its position (or client
    order id) nearest its stamp. quote_age_s = attempt_utc - leg ts_utc.
  - A leg with quote_age_s greater than `risk.stale_tick_seconds` is quarantined, whatever its sign, broker or kind.
    The threshold is read from settings (20 s), not hard-coded.
  - A leg with no attempt row is kept and counted.
  - An age below -2 s is counted as a join or clock error. The build fails if more than 5% of joined legs fall there.
  - The earlier `exit_quote_utc` version of the rule was removed. That stamp is the same tick as the leg's, so its
    age is zero by construction.

## Quote ages and the quarantined set

`source` reads: stale decision quote quarantined (6); legs without a decision row kept (23); negative quote age (0).
Of 159 legs joined to a close attempt, the sanity gate finds **0 below -2 s**.

Quote age of the legs kept:

| broker | joined legs kept | p50 | p95 | max |
|---|---|---|---|---|
| ICM | 121 | 1.15 s | 4.80 s | 10.42 s |
| Vantage | 32 | 0.87 s | 3.87 s | 6.66 s |

The quarantined legs, by count and date: **6 Vantage gold time exits in the asia session**.
- 3 on the night of 11-12/13.
- 3 on the night of 11-16/17.

None are ICM legs and none are non-gold. These are exactly diagnosis legs 3-8 below, with quote ages of 63.7, 50.8,
6.5, 3.0, 89.6 and 9.5 minutes. That matches trading-safety's per-leg list. Legs 1, 2 and 9 (about 1 s) are kept.

**Mechanism: the QuoteFeed backlog defect, fixed in aa9a046f and deployed 2026-11-19.**
- `QuoteFeed.refresh` took `since` from the oldest latest tick of every book on the account.
- A book closed over the daily break (an index, 21:59-01:00 UTC) held it back. After the reopen, the bridge served
  gold's oldest ticks.
- The engine then priced and stamped exits on a gold quote up to about 1.5 h old.
- The fix bounds `since` and replaces a backlog batch with the terminal's newest quote.
- These six legs measure the price move across that backlog. They are not an execution cost.

## Gold: before and after (USD per oz per 0.01 lot)

A pin is charged max(0.23 frozen floor, round-trip CI90 upper bound) per session.

| broker / session | before `cor-2026-10-31.2`: n, charge | after: n fills (minutes) | round trip | CI90 | **charge** | day-clustered upper bound (reported line) |
|---|---|---|---|---|---|---|
| ICM asia | 309, 0.272 | 185 (143) | 0.199 | [0.166, 0.365] | **0.365** | 0.421 |
| ICM london | 376, 0.230 | 244 (193) | 0.181 | [0.162, 0.294] | **0.294** | 0.231 |
| ICM newyork | 593, 0.230 | 230 (187) | 0.166 | [0.161, 0.266] | **0.266** | 0.256 |
| ICM all | 1278, 0.230 | 659 (523) | 0.166 | [0.164, 0.233] | **0.233** | 0.235 |
| Vantage asia | 81, 0.230 | **9**, sparse | 0.306 | [0.176, 0.541] | **unpriceable** | 0.495 |
| Vantage london | 44, 0.450 | 49 (44) | 0.159 | [0.158, 0.259] | **0.259** | 0.303 |
| Vantage newyork | 69, 0.378 | 73 (68) | 0.162 | [0.157, 0.269] | **0.269** | 0.258 |
| Vantage all | 194, 0.275 | 131 (121) | 0.161 | [0.158, 0.229] | **0.230** (floor; measured 0.229) | 0.250 |

**The stale-quote rule, cell by cell** (previous build: F1-F5 and ruling 1; this build adds option (b)):

| cell | exit legs before / after | exit slip before / after | round trip before / after | charge before / after |
|---|---|---|---|---|
| ICM asia | 29 / 29 | +0.031 / +0.031 | 0.199 / 0.199 | 0.365 / 0.365 |
| ICM london | 44 / 44 | -0.010 / -0.010 | 0.181 / 0.181 | 0.294 / 0.294 |
| ICM newyork | 39 / 39 | -0.170 / -0.170 | 0.166 / 0.166 | 0.266 / 0.266 |
| ICM all | 112 / 112 | -0.055 / -0.055 | 0.166 / 0.166 | 0.233 / 0.233 |
| Vantage asia | 9 / 3 | +0.774 / -0.117 | 1.081 / 0.306 | unpriceable / unpriceable (CI90 upper 2.164 -> 0.541) |
| Vantage london | 8 / 8 | -0.008 / -0.008 | 0.159 / 0.159 | 0.265 / 0.259 |
| Vantage newyork | 18 / 18 | -0.023 / -0.023 | 0.162 / 0.162 | 0.265 / 0.269 |
| Vantage all | 35 / 29 | +0.186 / -0.028 | 0.347 / 0.161 | 0.694 / **0.230** (measured upper bound 0.229) |

- ICM is identical: no ICM leg is older than 10.4 s.
- Vantage all falls from 0.694 to its measured 0.229, so the 0.23 floor binds.
- The small moves in Vantage london and newyork (±0.006) and in the non-gold cells are bootstrap draws. Every cell
  shares one RNG stream in table order, and Vantage asia and all now resample fewer legs.

**ICM all before and after F1** (same window and accounts; unchanged by option (b)):

| | n exit legs | exit slip | round trip | CI90 upper (charge) |
|---|---|---|---|---|
| without F1 (main's builder) | 439 | +0.071 | 0.237 | 0.294 |
| with F1 | 112 | -0.055 | 0.166 | **0.233** |

The first build's "ICM got dearer in every session" was the double count. The 332 dropped ICM XAU initial-stop legs
(328 XAUUSD and 4 XAUEUR) average +0.112. That matches the separately charged ICM overshoot: 0.114, CI90
[0.089, 0.142]. ICM stop exits still pay that overshoot on top: max(0.12, 0.142) = 0.142.

**Day-clustered upper bound (reported line).** It is wider than the charge in four of the eight cells: ICM asia,
ICM all, Vantage london and Vantage all. **Recommendation:** the next v1 version should charge max(minute-clustered,
day-clustered) upper bound. This must be decided before that run. On this window that rule would charge:
- ICM: asia 0.421, london 0.294, newyork 0.266, all 0.235;
- Vantage: london 0.303, newyork 0.269, all 0.250.

## Entries during the backlog span (sensitivity only, not a filter)

Entry decision rows carry no quote stamp. `order` rows hold ok, retcode, price, lots and message;
`exploration:executed:auto` rows hold no stamp either. So the age check cannot be applied to entries.

As a sensitivity line:
- Vantage gold entries from the backlog onset to the 11-19 fix, inside this window: **127, mean entry slip +0.0065**.
- The other 4 Vantage gold entries in the window: mean -0.11.
- I took the onset proxy as the account's first non-gold book entry, 2026-11-03. A second book is what lets a closed
  book hold the feed back.
- Nothing is filtered on this. No dq_events row was written (the build is read-only); trading-safety may add one for
  audit, but it is never a `cost_cells` filter.

## Exit slippage by leg kind, October (`.2` window) vs now (gold, after F1)

| broker | leg kind | October: n, mean | now: n, mean | in the cell |
|---|---|---|---|---|
| ICM | market close at hold expiry (`exploration_hold`) | 102, +0.004 | 61, -0.001 | yes |
| ICM | time exit | 2, -0.015 | 39, -0.153 | yes |
| ICM | moved stop (break-even, trailed) | 0 | 10, -0.001 | yes (F1 keeps them) |
| ICM | weekend flat | 0 | 1, +0.010 | yes |
| ICM | initial stop | 0 | 332, +0.112 | **no** (F1: charged as overshoot) |
| ICM | target | 0 | 221, -0.166 | no (limit fill, never offsets) |
| Vantage | market close at hold expiry | 110, -0.020 | 0 | |
| Vantage | time exit | 3, -0.263 | 28, +0.249 (22 after quarantining the 6 stale legs) | yes |
| Vantage | weekend flat | 0 | 4, -0.120 | yes |
| Vantage | initial stop | 0 | 79, 0.000 | **no** |
| Vantage | target | 0 | 26 | no |

**`.2` had no exploration stop legs.** In October, every exit leg was a market close at hold expiry or a time exit,
so F1 changes nothing for `.2`.

## Vantage asia: the 9 market-exit legs

All 9 are time exits. Each had exactly one journalled close attempt, which succeeded first time (retcode 10009). None
went through a `close_retry.market_closed` retry: there was no 10017/10018 refusal. Times are UTC.
- "Late" is the attempt minus the scheduled exit (signal + hold).
- "Quote age" is the attempt minus the leg's quote stamp.

| leg | scheduled exit | close attempt | late | quote age | exit slip | option (b) |
|---|---|---|---|---|---|---|
| 1 | 11-11 00:30 | 01:30 | 60 min | 1 s | -0.26 | kept |
| 2 | 11-12 02:00 | 03:00 | 60 min | 1 s | +0.20 | kept |
| 3 | 11-12 23:00 | 11-13 01:01 | 121 min | 63.7 min | +4.06 | quarantined |
| 4 | 11-12 23:15 | 11-13 01:01 | 106 min | 50.8 min | -1.71 | quarantined |
| 5 | 11-13 00:00 | 01:02 | 62 min | 6.5 min | +4.39 | quarantined |
| 6 | 11-16 22:15 | 23:15 | 60 min | 3.0 min | -0.47 | quarantined |
| 7 | 11-16 22:30 | 11-17 01:00 | 150 min | 89.6 min | +0.07 | quarantined |
| 8 | 11-17 00:00 | 01:01 | 61 min | 9.5 min | +0.98 | quarantined |
| 9 | 11-19 01:00 | 02:00 | 60 min | 1 s | -0.29 | kept |

- Legs 3-8 were priced on the backlog quote (aa9a046f) and are quarantined.
- Legs 1, 2 and 9 had a fresh quote and stay in.
- Their hour of lateness against a simple signal + hold is a separate question; trading-safety is reviewing it. It
  does not change their price, because the quote they closed on was current.
- With those three legs, the cell (n 9) is still sparse and cannot be priced (F2).

**Vantage stops are still untrusted.** The 79 initial-stop legs fill exactly at the stop (slip 0.000), so every
Vantage cell has `overshoot_trusted: false`. The 0.70 stress per stop exit (`OVERSHOOT_STRESS_USD`) applies to every
Vantage pin on this version.

## Non-gold cells: existence check, not priceable through ArmCosts

`ArmCosts` prices the gold broker keys. These `<broker>:<instrument>` cells are in each instrument's own price units,
and every one has n < 30, so all are sparse. They show that the builder measures a positive cost per instrument. They
are not a charge.

- Every non-gold cell has a positive round trip and a positive upper bound
  (`tests/test_cost_of_record_1202.py::test_no_non_gold_cell_charges_zero`).
- Some moved slightly in this build because of RNG draws; no non-gold leg was quarantined.

| cell | n (all) | CI90 upper (all) | note |
|---|---|---|---|
| ICM AUDUSD | 4 | 0.0000998 | |
| ICM DE40 | 2 | 0.5 | commission 0 (spread-only CFD) |
| ICM EURUSD | 4 | 0.000177 | |
| ICM GBPUSD | 2 | 0.0000898 | |
| ICM NZDUSD | 5 | 0.000142 | |
| ICM UK100 | 5 | 1.6 | commission 0 |
| ICM US500 | 8 | 1.017 | commission 0 |
| ICM USDCAD | 7 | 0.000141 | |
| ICM USDCHF | 2 | 0.0000863 | |
| ICM USDJPY | 3 | 0.0227 | |
| ICM USTEC | 14 | 4.643 | commission 0 |
| ICM XAGUSD | 6 | 0.0271 | |
| ICM XAUEUR | 4 | 0.447 | fills on 11-09 |
| ICM XTIUSD | 3 | 0.0283 | commission 0 |
| Vantage AUDJPY | 18 | 0.0159 | |
| Vantage BTCUSD | 18 | 17.88 | commission 0 |
| Vantage GBPAUD | 15 | 0.000175 | |
| Vantage GBPJPY | 3 | 0.0335 | |
| Vantage USINDEX | 2 | 0.035 | commission 0 |

## Thanksgiving caveat

The window includes two thin-liquidity days: Thursday 11-26 (US holiday) and Friday 11-27 (shortened session). A
sensitivity build that ends at 11-25 22:00 (same builder, not committed) gives:

| cell | n with / without 11-26..27 | charge with | charge without |
|---|---|---|---|
| ICM asia | 185 / 181 | 0.365 | 0.293 |
| ICM london | 244 / 238 | 0.294 | 0.305 |
| ICM newyork | 230 / 223 | 0.266 | 0.277 |
| ICM all | 659 / 642 | 0.233 | 0.230 (measured 0.227) |
| Vantage asia (sparse) | 9 / 9 | CI90 upper 0.541 | 0.535 |
| Vantage london | 49 / 49 | 0.259 | 0.259 |
| Vantage newyork | 73 / 73 | 0.269 | 0.268 |
| Vantage all | 131 / 131 | 0.230 (0.229) | 0.231 |

- **Vantage has no fills on 11-26..27, yet its numbers move.** The bootstrap draws every cell from one RNG stream in
  table order, ICM first. Removing ICM fills shifts the draws Vantage gets. That noise moves Vantage cells by up to
  about 0.006 here. With the six stale legs it was about 0.05 in the sparse asia cell.
- ICM asia moves 0.07 for 4 fewer fills. Read the ICM asia charge as sensitive to a handful of fills and to the draw.
- The holiday days stay in, because the ruling's window includes them.

## Not built here

`cor-2026-11-15.6` (v3, fill-to-bar) and its `refresh_due` evidence are still blocked. The brain's Dukascopy 1m
research bars end at 2026-11-06 21:56 UTC. Once the bars are backfilled, they are rebuilt with the same command.
