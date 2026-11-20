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
