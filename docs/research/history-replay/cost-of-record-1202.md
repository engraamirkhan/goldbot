# Cost of record, 2026-12-02 rebuild

Quant ruled GO-with-changes (F1-F5) on the first build of `cor-2026-12-02.1`. That build was unmerged and unpinned,
so it was rebuilt under the same version name with the changes applied. The window is
**2026-11-08T22:00 .. 2026-11-27T22:00 UTC**: opportunity days Mon 11-09 .. Fri 11-27, **15 session days** (F3). The
fills come from the two ICM demo accounts and the Vantage demo account. In practice:
- ICM has no fills on 11-23.
- Vantage has fills only on 11-10 .. 11-20 (9 days); it placed none after 11-20.

The new table is `config/cost_of_record_cor-2026-12-02.1.yaml`. These are unchanged:
- `cor-2026-10-31.2` (`config/cost_of_record.yaml`);
- `cor-2026-11-15.5` (`config/cost_of_record_v3.yaml`);
- `arm_costs.yaml`.

**F8: no existing pre-registration is re-pinned.** A re-screen under a new version is a new registry trial and is
counted in K. It never amends a trial already run.

Build:
- Run on the brain as the service user under `ProtectSystem=strict`, with `aux.db` opened `mode=ro`.
- The branch's builder was sent over stdin with its sha256 checked; output went to stdout. Nothing was written
  under `config/` on the brain or copied to it.
- The final code reproduces the committed table byte for byte.
- The window is November 2026, outside the holdout.

## What changed in the builder (quant F1, F2, F4, F5)

- **F1: a stop is charged once.**
  - An exit at the initial stop is charged as overshoot. Its exit leg used to be charged again through exit slippage.
  - `read_frames(stop_legs=False)` drops those legs. In this window that is 459 legs, all instruments (`source`).
  - Moved-stop exits keep their legs.
  - `stop_legs=True` is the default. It keeps the old definition, so a like-for-like read against `cor-2026-10-31.2`
    (the cost refresh check) is unchanged.
  - The builder passes `stop_legs=False` explicitly.
- **F4: a non-positive spread is quarantined, not priced as free.**
  - This covers an entry with `spread_usd <= 0` and a probe whose exit ask <= exit bid.
  - 11 were quarantined in this window. Vantage EURAUD's lone zero-spread fill was one of them, so that cell is gone.
- **F2: sparse cells cannot be priced.**
  - A cell is `sparse` when it has fewer than 30 fills or fewer than 5 opportunity days.
  - `ArmCosts.charged_round_trip_usd` and `screen_charges` raise for a trade in a sparse session: "cell <broker>/<session>
    is sparse on <version>: unpriceable, exclude the session".
  - The outside-session label "" charges the dearest non-sparse session.
  - Older tables load with `sparse: false`.
- **F5: `build_table(cluster="day")`** resamples whole opportunity days. It is a sensitivity, not the charge.

## Gold: before and after (USD per oz per 0.01 lot)

A pin is charged max(0.23 frozen floor, round-trip CI90 upper bound) per session.

| broker / session | before `cor-2026-10-31.2`: n, charge | after: n fills (minutes) | round trip | CI90 | **charge** | day-clustered upper bound (sensitivity, not the charge) |
|---|---|---|---|---|---|---|
| ICM asia | 309, 0.272 | 185 (143) | 0.199 | [0.166, 0.365] | **0.365** | 0.421 |
| ICM london | 376, 0.230 | 244 (193) | 0.181 | [0.162, 0.294] | **0.294** | 0.231 |
| ICM newyork | 593, 0.230 | 230 (187) | 0.166 | [0.161, 0.266] | **0.266** | 0.256 |
| ICM all | 1278, 0.230 | 659 (523) | 0.166 | [0.164, 0.233] | **0.233** | 0.235 |
| Vantage asia | 81, 0.230 | **9**, sparse | 1.081 | [0.271, 2.164] | **unpriceable** | 1.898 |
| Vantage london | 44, 0.450 | 49 (44) | 0.159 | [0.158, 0.265] | **0.265** | 0.305 |
| Vantage newyork | 69, 0.378 | 73 (68) | 0.162 | [0.157, 0.265] | **0.265** | 0.265 |
| Vantage all | 194, 0.275 | 131 (121) | 0.347 | [0.159, 0.694] | **0.694** | 0.585 |

**ICM all before and after F1**, same window and accounts:

| | n exit legs | exit slip | round trip | CI90 upper (charge) |
|---|---|---|---|---|
| without F1 (main's builder) | 439 | +0.071 | 0.237 | 0.294 |
| with F1 (this table) | 112 | -0.055 | 0.166 | **0.233** |

The first build's "ICM got dearer in every session" was the double count. The 332 dropped ICM initial-stop legs average
+0.112. That matches the ICM stop overshoot the table charges separately: 0.114, CI90 [0.089, 0.142]. With the stop
charged once:
- ICM all is back at the floor (0.233).
- London and New York are $0.04-0.06 above it.
- Asia is $0.09 above `.2`.

ICM stop exits still pay the overshoot charge on top: max(0.12, 0.142) = 0.142.

## Exit slippage by leg kind, October (`.2` window) vs now

The diagnostic grouped gold legs by `kind` and the trade's exit. Its counts can differ by a few legs from the cell
counts, because it groups XAU symbols together.

| broker | leg kind | October: n, mean | now: n, mean | in the cell |
|---|---|---|---|---|
| ICM | market close at hold expiry (`exploration_hold`) | 102, +0.004 | 61, -0.001 | yes |
| ICM | time exit | 2, -0.015 | 39, -0.153 | yes |
| ICM | moved stop (break-even, trailed) | 0 | 10, -0.001 | yes (F1 keeps them) |
| ICM | weekend flat | 0 | 1, +0.010 | yes |
| ICM | initial stop | 0 | 332, +0.112 | **no** (F1: charged as overshoot) |
| ICM | target | 0 | 221, -0.166 | no (limit fill, never offsets) |
| Vantage | market close at hold expiry | 110, -0.020 | 0 | |
| Vantage | time exit | 3, -0.263 | 28, +0.249 | yes |
| Vantage | weekend flat | 0 | 4, -0.120 | yes |
| Vantage | initial stop | 0 | 79, 0.000 | **no** |
| Vantage | target | 0 | 26 | no |

**`.2` had no exploration stop legs.** In October, every exit leg was a market close at hold expiry or a time exit. So
F1 changes nothing for `.2`. The double count only appeared once stop legs were being recorded.

## Vantage asia: the 9 market-exit legs

All 9 gold asia legs in the cell are time exits. In each one, the engine journalled exactly one close attempt, and it
succeeded first time (retcode 10009). **None went through a `close_retry.market_closed` retry**: there was no
10017/10018 refusal for these positions. Times are UTC. "Late" is the journalled close attempt minus the scheduled
exit (signal + hold). "Quote age" is the journalled attempt minus the timestamp of the quote recorded on the leg.

| leg | scheduled exit | close attempt | late | quote age | exit slip |
|---|---|---|---|---|---|
| 1 | 11-11 00:30 | 01:30 | 60 min | 1 s | -0.26 |
| 2 | 11-12 02:00 | 03:00 | 60 min | 1 s | +0.20 |
| 3 | 11-12 23:00 | 11-13 01:01 | 121 min | 64 min | **+4.06** |
| 4 | 11-12 23:15 | 11-13 01:01 | 106 min | 51 min | **-1.71** |
| 5 | 11-13 00:00 | 01:02 | 62 min | 7 min | **+4.39** |
| 6 | 11-16 22:15 | 23:15 | 60 min | 3 min | -0.47 |
| 7 | 11-16 22:30 | 11-17 01:00 | 150 min | 90 min | +0.07 |
| 8 | 11-17 00:00 | 01:01 | 61 min | 9 min | +0.98 |
| 9 | 11-19 01:00 | 02:00 | 60 min | 1 s | -0.29 |

Diagnosis:
- **Every one of these exits ran about an hour or more late.** Legs 1, 2 and 9 are exactly 60 minutes late.
- Legs 3-8 were due between 22:15 and 00:00 UTC, around the daily rollover. They were executed between 23:15 and
  01:02 UTC (five of the six at 01:00-01:02) against a quote that was 3-90 minutes old.
- The leg's requested price is the engine's last quote, so their "slippage" measures the price move across the gap
  against a stale quote. It is not execution cost.
- Two legs, +4.06 and +4.39, give the cell its 0.774 mean exit slip.
- This looks like an engine timing defect (time exits delayed by an hour, priced on a stale quote), not a broker
  cost. The cause is not established here; it goes to the trading-safety review.
- The cell is sparse and cannot be priced (F2).
- The same legs make Vantage `all` charge 0.694. A Vantage screen is priced per session (london 0.265, newyork 0.265,
  outside-session 0.265). It reads `all` only for a label the table does not split.

**Vantage stops are still untrusted.** The 79 initial-stop legs fill exactly at the stop (slip 0.000), so every
Vantage cell has `overshoot_trusted: false`. The 0.70 stress per stop exit (`OVERSHOOT_STRESS_USD`) therefore applies
to every Vantage pin on this version.

## Non-gold cells: existence check, not priceable through ArmCosts

`ArmCosts` prices the gold broker keys. These `<broker>:<instrument>` cells are in each instrument's own price units,
and every one has n < 30, so all are sparse. They show that the builder measures a positive cost per instrument. They
are not a charge.

- Every non-gold cell has a positive round trip and a positive upper bound
  (`tests/test_cost_of_record_1202.py::test_no_non_gold_cell_charges_zero`).
- F4 removed Vantage EURAUD's zero-spread fill.

| cell | n (all) | CI90 upper (all) | note |
|---|---|---|---|
| ICM AUDUSD | 4 | 0.0000999 | |
| ICM DE40 | 2 | 0.5 | commission 0 (spread-only CFD) |
| ICM EURUSD | 4 | 0.000177 | |
| ICM GBPUSD | 2 | 0.0000898 | |
| ICM NZDUSD | 5 | 0.000142 | |
| ICM UK100 | 5 | 1.6 | commission 0 |
| ICM US500 | 8 | 1.017 | commission 0 |
| ICM USDCAD | 7 | 0.000141 | |
| ICM USDCHF | 2 | 0.0000863 | |
| ICM USDJPY | 3 | 0.0227 | |
| ICM USTEC | 14 | 4.75 | commission 0 |
| ICM XAGUSD | 6 | 0.0268 | |
| ICM XAUEUR | 4 | 0.447 | new: fills on 11-09 |
| ICM XTIUSD | 3 | 0.0283 | commission 0 |
| Vantage AUDJPY | 18 | 0.0159 | |
| Vantage BTCUSD | 18 | 17.88 | commission 0 |
| Vantage GBPAUD | 15 | 0.000176 | |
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
| ICM all | 659 / 642 | 0.233 | 0.227 |
| Vantage asia (sparse) | 9 / 9 | 2.164 | 2.214 |
| Vantage london | 49 / 49 | 0.265 | 0.260 |
| Vantage newyork | 73 / 73 | 0.265 | 0.267 |
| Vantage all | 131 / 131 | 0.694 | 0.685 |

- **Vantage has no fills on 11-26..27, yet its numbers move.** The bootstrap draws every cell from one RNG stream in
  table order, ICM first. Removing ICM fills shifts the draws Vantage gets. That noise alone moves the sparse cell by
  about 0.04-0.05 and the others by up to 0.01.
- ICM asia moves 0.07 for 4 fewer fills. Read the ICM asia charge as sensitive to a handful of fills and to the draw.
- The pooled ICM charge moves 0.006.
- The holiday days stay in, because the ruling's window includes them.

## Not built here

`cor-2026-11-15.6` (v3, fill-to-bar) and its `refresh_due` evidence are still blocked. The brain's Dukascopy 1m
research bars end at 2026-11-06 21:56 UTC. Once the bars are backfilled, they are rebuilt with the same command.
