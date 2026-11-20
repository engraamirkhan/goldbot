# Card 2026-11-20: MIM-1, market intraday momentum on US500 (research-plan line 5 candidate)

Research director, 2026-11-20. Card only: no US500 intraday bar has been read for this claim; none is on disk
(`raw/daily/bars` holds us500 1d/4h only). Family `mim:2026-11`, unit MIM-1. Replaces no closed line (gold
directional 1m-4h, London, trend-xasset, TPC-1 stay closed).

## Mechanism (why the market pays it)
Dealer gamma hedging and late-informed / rebalancing flow push the S&P in the direction of the day's move into the
close (Gao, Han, Li, Zhou 2018, JFE 129(2), SPY 1993-2013; Baltussen, Da, Lammers, Martens 2021, JFE 142(1), 60+
futures, strongest in equity indices *(sample details unverified)*). Decay risk: Kurth et al. 2026 (short-horizon
trend weaker since about 2009) is the main reason for a modest prior.

## Rule (frozen)
US500 (ICM CFD, NY clock). At 15:30 NY, side = sign(mid return from the prior 16:00 close to 15:30); enter at the next
1m open, exit 15:59 NY. Disaster stop 1.0 x ATR(14, 30m). Skip half-days and FOMC days. One trade a day.

## Cost-aware expected edge (Rule 2)
- Gross: about 2.6 bp a trade (Gao et al. 6.7 %/yr over about 252 trades), i.e. about 1.6 pts at 6,000.
- Cost: ICM round trip about 0.5 pt (0.8 bp) FALLBACK, not measured; the first deliverable is the measured spread
  15:25-16:00 NY from icm-probe ticks. Gross / cost about 3x on the literature figure; Rule 2 bar 2x.
- About 1 trade a day; expected net about 1 pt. At 1 % risk of GBP 1,000 (stop about 30 pts) about GBP 0.3/day; about
  GBP 3/day on the GBP 10k demo. Not the GBP 50/day route; it is the best-evidenced gross edge left.

## Windows, power, pass and kill
- Data: Dukascopy USA500.IDX 1m 2010-2025.09 via `data-dukascopy.yml` (free); holdout sealed.
- Explore 2010-17 (about 1,990 days, last-30-min sd about 25 bp, SE about 0.6 bp): power about 0.99 at 2.6 bp,
  about 0.7 at 1.5 bp. Read once, K +1.
- PASS explore: gross >= 2x measured cost, net > 0 with day t >= 2, >= 5 of 8 years net > 0, beats a matched random
  side control (same entry/exit times). Then confirm 2018-01..2025-09 once (K +1; clean: never read for this family)
  with the same legs; then a 300-fill demo read on icm-probe vs a replay-only random-side control.
- KILL: any explore leg fails, or measured cost > gross / 2, or no explore read by 2026-12-04. Closed means not
  re-run on DE40/US30/other windows or clocks.
- Budget: 1 data pull, 1 runner + self-test (about 1 agent-day), 2 K; no budget slot beyond Q4 headroom (96 left).

## Deviation note (2026-11-20, written and committed BEFORE any US500 1m price was read)
Rule, thresholds, windows and pass/kill legs are unchanged. What changed and how the runner reads the card:
- **Source.** Not Dukascopy USA500.IDX: `raw/us500/us500_1m_histdata_<year>.parquet` (HistData; 2010-2018 are S&P
  *futures* prices, later years with Dukascopy fill; DST-mismatch hours shifted +60 min and flagged; `visible_at` =
  bar time + 1 min). Intraday returns are unaffected; the signal leg (prior 16:00 close to 15:30) crosses one night
  and so carries the futures roll jump on about 4 switch days a year 2010-18. Primary keeps them; a sensitivity drops
  the sessions from the 2nd Thursday before each quarterly 3rd Friday through that Friday. Not a gate.
- **Explore truncated.** Data start 2010-11-15, so explore = 2010-11-15..2017-12-31; 2010 (about 6 weeks) still
  counts as one of the 8 years for the ">= 5 of 8" leg. NY-session density 0.90-1.00: a day missing any required
  bar is dropped, never filled.
- **Cost measured**: 0.40 bp round trip (median, p90 0.41; ~/tmp/plan-1120/mim1-cost.md), 0 commission. Net = gross
  - 0.40 bp (primary). Stress at 0.90 bp (+0.5 bp slippage) reported, not a gate. Kill "cost > gross/2" therefore
  bites below 0.80 bp gross.
- **Power re-run with actual day counts** (XNYS sessions minus early closes minus FOMC-statement days, before data
  gaps; sd of the last-30-min return 25 bp as in the card; leg "net day t >= 2"): explore 1,721 days, SE 0.60 bp:
  power 0.95 at 2.6 bp gross, 0.43 at 1.5 bp, 0.16 at 1.0 bp. Confirm 2018-01..2025-09 1,868 days, SE 0.58 bp: 0.96 /
  0.46 / 0.17. The card's "0.7 at 1.5 bp" was gross-based; on net it is about 0.45. A null explore therefore rules
  out the literature-size edge (>= 2.6 bp) but not a decayed 1-1.5 bp one.
- **Operational reading of the frozen rule** (fixed now, before data): times are bar-open NY local; decision at 15:30
  uses only bars with `visible_at <= 15:30` (last close at or after 15:25), prior close = last close with
  `visible_at <= 16:00` (at or after 15:55) on the prior XNYS session; entry = open of the 15:30 bar (sensitivity:
  15:31 open); exit = open of the 15:59 bar (inside the 15:59:30 fence). Disaster stop = entry -/+ 1.0 x Wilder
  ATR(14) of 30m bars completed by 15:30; checked on 1m high/low of the 15:30..15:58 bars, filled at the stop or the
  gapped open. Skip XNYS early-close days and days with an FOMC statement (calendar-v1 `fomc_statement`, as known
  by 15:30 NY that day). File price used as mid; all rows kept whatever `dq_flag`.
- **Random-side control** = 10,000 draws, each day's side random, same entry/exit/stop path for that side; pass if
  the rule's mean net exceeds the 95th percentile of the draws' mean net. CIs: iid t and a 20-day block bootstrap.
- Confirm (K +1) is read only if every explore leg passes. Holdout >= 2025-10-01 never loaded.

## Result (2026-11-20, explore read once; registry trial 3446, K +1): FAIL, line closed
1,454 days (data gaps dropped 244 more than the calendar count). Gross 1.01 bp/trade (block-bootstrap 95 % CI
-0.04..2.27), net 0.61 bp at 0.40 bp cost (t 1.16, CI -0.49..1.81), 0.11 bp at the 0.90 bp stress. Years net > 0:
3 of 8 (2011, 2013, 2014 positive; 2015-17 negative: decay). Legs: gross >= 2x cost yes, net t >= 2 NO, >= 5/8 years
NO, beats random side yes (p 0.047). Sensitivities (not gates): 15:31 entry net 0.65 bp t 1.26, 4/8 years; ex-roll
net 0.58 bp. Power at the realised n and sd (20.2 bp): 0.99 at the literature 2.6 bp, 0.53 at 1.5 bp, so the
literature-size edge is rejected; a residual about 1 bp gross edge is plausible but cannot clear a 0.4 bp cost with
margin. Confirm 2018-25 not read (stays clean). Per the card: not re-run on DE40/US30/other windows or clocks.
