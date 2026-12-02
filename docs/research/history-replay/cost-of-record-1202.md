# Cost of record, 2026-12-02 rebuild

Quant ruling of 2026-12-02: two new versions over the same window, **2026-11-09T22:00 .. 2026-11-27T22:00 UTC**
(opportunity days 11-10 .. 11-27, 14 session days). The fills come from the two ICM demo accounts and the Vantage demo
account. Both tables are new files. `cor-2026-10-31.2` (`config/cost_of_record.yaml`), `cor-2026-11-15.5`
(`config/cost_of_record_v3.yaml`) and `arm_costs.yaml` are unchanged, and nothing is re-pinned.

| version | basis | file | status |
|---|---|---|---|
| `cor-2026-12-02.1` | v1: spread + floored slippage + commission, bootstrap clustered by minute | `config/cost_of_record_cor-2026-12-02.1.yaml` | built, committed |
| `cor-2026-11-15.6` | v3: fill-to-research-bar | none | **not built**: no Dukascopy 1m bars after 2026-11-06 21:56 UTC (below) |

Build: on the brain at main `7c696799`, as the service user under `ProtectSystem=strict`. `aux.db` was opened
`mode=ro`, the output went to stdout, and nothing was written under `config/`. The window is November 2026, so it is
outside the holdout.

## `cor-2026-12-02.1`: before and after (gold, USD per oz per 0.01 lot)

A pin is charged max(0.23 frozen floor, round-trip CI90 upper bound) per session (`ArmCosts.charged_round_trip_usd`).
v3 uses the same rule: the charge is the upper bound.

| broker | session | before `cor-2026-10-31.2`: n, charge | after: n fills (minutes) | round trip | CI90 | **charge** | change |
|---|---|---|---|---|---|---|---|
| ICM | asia | 309, 0.272 | 154 (119) | 0.261 | [0.200, 0.336] | **0.336** | +0.064 |
| ICM | london | 376, 0.230 (CI hi 0.191) | 208 (163) | 0.277 | [0.226, 0.419] | **0.419** | +0.189 |
| ICM | newyork | 593, 0.230 (CI hi 0.194) | 183 (146) | 0.225 | [0.167, 0.360] | **0.360** | +0.130 |
| ICM | all | 1278, 0.230 (CI hi 0.188) | 545 (428) | 0.255 | [0.198, 0.328] | **0.328** | +0.098 |
| Vantage | asia | 81, 0.230 (CI hi 0.202) | **9 (9)** | 0.771 | [0.246, 1.488] | **1.488** | +1.258 |
| Vantage | london | 44, 0.450 | 49 (44) | 0.159 | [0.158, 0.243] | **0.243** | -0.207 |
| Vantage | newyork | 69, 0.378 | 73 (68) | 0.162 | [0.157, 0.220] | **0.230** (floor) | -0.148 |
| Vantage | all | 194, 0.275 | 131 (121) | 0.220 | [0.159, 0.342] | **0.342** | +0.067 |

Reading:
- **ICM got dearer in every session**, by $0.06-0.19/oz at the charge. Spread (0.087) and commission (0.079) are
  unchanged. The rise is slippage, which turned adverse. Pooled exit slippage moved from -0.015 to +0.068, CI90
  [0.020, 0.108], over 366 exit legs. Pooled entry slippage moved from -0.013 to +0.021. The interval is also wider
  because there are fewer fills: 545 in three weeks, against 1,278 in one week in October.
- **Vantage asia is not a measurement.** 9 fills, CI90 [0.25, 1.49]. The v1 basis has no sparse rule (v3 has one), so
  a pin charges the full $1.49. Quant should rule whether a Vantage-asia screen may use this version.
- Vantage london and newyork came down to the floor region from the thin October cells. Their stops are still not
  trusted (`overshoot_trusted` as in the table).

## Non-gold cells (charge = round-trip CI90 upper bound, in the instrument's own price units)

Every non-gold cell has a positive round trip and a positive upper bound. This is checked by
`tests/test_cost_of_record_1202.py::test_no_non_gold_cell_charges_zero`, and the `_num` fix keeps FX at 4 significant
figures. Every cell is thin (n 1-18), so read these as existence checks, not costs to screen on.

| cell | n (pooled) | charge (all) | note |
|---|---|---|---|
| ICM AUDUSD | 4 | 0.0001222 | |
| ICM DE40 | 2 | 0.5 | commission 0 (index CFD, spread-only) |
| ICM EURUSD | 5 | 0.0001178 | |
| ICM GBPUSD | 2 | 0.00008984 | |
| ICM NZDUSD | 7 | 0.0001261 | |
| ICM UK100 | 3 | 1.1 | commission 0 |
| ICM US500 | 6 | 1.197 | commission 0 |
| ICM USDCAD | 6 | 0.0001436 | |
| ICM USDCHF | 2 | 0.00008628 | |
| ICM USDJPY | 3 | 0.02206 | |
| ICM USTEC | 6 | 2.291 | commission 0 |
| ICM XAGUSD | 4 | 0.02696 | |
| ICM XTIUSD | 1 | 0.022 | commission 0 |
| Vantage AUDJPY | 13 | 0.01664 | |
| Vantage BTCUSD | 18 | 17.89 | commission 0 |
| Vantage EURAUD | 1 | 0.0001277 (london 0.00005) | **spread recorded as 0**, see below |
| Vantage GBPAUD | 11 | 0.0001818 | |
| Vantage GBPJPY | 2 | 0.0255 | |
| Vantage USINDEX | 2 | 0.035 | commission 0 |

**Data-quality finding: Vantage EURAUD.** Its only fill has `spread_usd = 0` in the ledger. The engine stores
`round(ask - bid, 6)`, so this is a quote with bid = ask at send, not a rounding artefact. The cell's charge (0.00005
in london) is about a third of a real EURAUD spread, so it **understates the cost**. The builder takes a recorded 0 as
a free spread. The fix is proposed, not made here, because it changes the definition: a non-positive spread at send
becomes a quality error (quarantined and counted), and a cell with no measured spread is not published. Until quant
rules, no screen should price Vantage EURAUD on this version.

## Thanksgiving caveat

Thursday 11-26 (US holiday, early CME close) and Friday 11-27 (shortened session) are in the window. They have thin
liquidity, and their fills are not typical of a normal session. A sensitivity build with the window ending 11-25 22:00
(the same builder, not committed) gives:

| broker | session | n (with / without 11-26..27) | charge with | charge without |
|---|---|---|---|---|
| ICM | asia | 154 / 150 | 0.336 | 0.325 |
| ICM | london | 208 / 202 | 0.419 | 0.424 |
| ICM | newyork | 183 / 176 | 0.360 | 0.364 |
| ICM | all | 545 / 528 | 0.328 | 0.330 |
| Vantage | all sessions | unchanged (no fills on 11-26..27) | | |

The two holiday days add 17 ICM fills and move no charge by more than $0.011/oz, so the headline does not depend on
them. They stay in, because the ruling's window includes them.

## `cor-2026-11-15.6` (v3) and `refresh_due`: blocked on research bars

The v3 basis replays each fill on **Dukascopy 1m mid bars**. Both the brain's store
(`bars_1m/source=dukascopy`, rewritten weekly) and the raw 2026 file end at **2026-11-06 21:56 UTC**. That is also why
`.5`'s window ends at 21:57. With no bars in the window, the builder replays nothing and writes a table with no cells,
so no `.6` was written. `cost_of_record.refresh_due` over the trailing 10 session days (11-16 .. 11-27) needs the same
bars and could not be computed either. **There is no refresh_due output yet.**

Likely cause, from what was observed: the Dukascopy 1m feed reached the brain through the Mac pull and the brain
inbox. The inbox was last written on 2026-11-14 (with data to 11-06), and the Mac jobs were retired on 2026-11-23
with no replacement pull on an always-on host. The brain's weekly load runs, but it has nothing new to load.

To unblock: backfill XAUUSD 1m Dukascopy from 2026-11-06 to date into the store, through the quality checks and
quarantine, on an always-on host. Then rebuild `.6` and refresh_due with the same command (`fill-to-bar`, same window
and accounts). The v3 build is deterministic, so it reproduces exactly.
