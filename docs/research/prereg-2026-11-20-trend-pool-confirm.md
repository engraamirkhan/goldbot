# Pre-registration 2026-11-20: TPC-1, pooled sprint-200 trend family vs drift control on TEST-OLD (power-gated)

Research director, 2026-11-20. Committed before any TEST-OLD (2006-09) trade of this pool is simulated or read.
Family `trend-pool:2026-11`, unit TPC-1. K +1 only if the read runs (section 4); a power refusal is K +0 (ADR 0085).

## 1. Claim
The equal-weighted family of the 11 sprint-200 trend rules (`scripts/mlprob/mlnet_pool.py` RULES, code unchanged,
`mlnet_engine.py` fill engine) earns net >= +0.05 R a trade and beats its drift-matched control (same side, stop,
target, trail, hold; same UTC time of day on a random trading day within +/-20, `_drift`) on data never read for it.

## 2. Clean window (checked before writing this card)
- 2018-01..2025-09 is SPENT for this pool: MLNET built `pool_confirm` (n 8,723) and reported its net (2026-11-02).
- 2010-17 is the selection window (rules picked on explore gross t >= 2).
- TEST-OLD: the brain registry (6,972 rows) holds no S200-TREND / MLNET / H-94 TEST-OLD read; H-94 and MLNET never
  reached it; H-95 exits read 2006-09 on 52 demo-arm entry sets (exit uplift only, not these rules).
  `discovery.test_old_spent` covers only `autodisc:G2` and does not apply.
- EVAL-2 quant ruling 2026-11-09 (`testold_dq_after_refill_1109`): intraday cells (<= 4h) use **2008-01..2009-12
  only**; 2006-07 fail the 4h sqrt-time ATR check (0.78) after the refill. All 11 rules are 15m-4h, so the clean
  window is **2008-09** (expected n about 2,200).

## 3. Pass rule (all, cost of record = `cor-2026-10-31.2` in bps at $4,000, plus $0.70 stop overshoot)
1. equal-weighted (1/11 per rule) net >= +0.05 R a trade;
2. day-clustered 95% CI of (1) > 0;
3. both calendar years and >= 3 of 4 half-years net > 0 (the 4-year leg reduced to the 2 clean years);
4. equal-weighted excess over the drift control > 0 with day-clustered one-sided p <= 0.05.
Realised cost (record round trip / 2.81, finance N10) is reported, not decided on.

## 4. Power gate (runs first, on already-read explore rows only)
Run the read only if P(pass legs 1-2) >= 0.80 at the explore effect. Else NOT RUN, K +0, window stays clean.

## 5. Result 2026-11-20: NOT RUN (power gate failed), K +0, TEST-OLD 2008-09 stays clean
Explore rows (`pool_explore.parquet`, n 8,785, 2,077 days): equal-weighted net +0.139 R (bps), day-clustered SE 0.028.
Scaled to 2008-09 (n about 2,200): SE 0.057, so leg 2 needs a point estimate >= 0.111 R. Power at the explore effect
(+0.086 to +0.139 R, selection-inflated): 0.33-0.68; at +0.05 R: 0.14. 80% power needs about 7,500 clean trades
(about 7 years); 2006-07 are excluded by the DQ ruling. Disclosure: the power figures were computed on explore rows
before the card was committed; no TEST-OLD row was simulated.

Already-seen corroboration (MLNET confirm rows, 2018-25.09, n 8,723, no new window read): equal-weighted gross
+0.040 R, drift-control gross +0.046 R, net +0.003 R (record bps), -0.023 R with $0.70 overshoot, +0.027 R at realised
cost; **excess over drift -0.005 R (SE 0.031)**; years + 5 of 8. The 2010-17 gross was timing plus long drift; out
of sample it is drift only. EVAL-2 L3 requires 2018-25 corroboration as an AND, so no 2008-09 outcome could promote
this pool. Line closed; not re-run, widened or re-cut.
