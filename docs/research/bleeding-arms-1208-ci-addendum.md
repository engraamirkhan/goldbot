# Bleeding-arms ruling 2026-12-08: CI addendum (quant condition 1-C)

Report-only. No new trial, K +0 (a re-read of a status decision; no configuration screened), no config change. It
attaches the CI script, seed and cluster key behind the CIs quoted in the research-director's ruling of 2026-12-08
(PERF-BLEEDING-ARMS; handoff `docs/handoff.d/2026-12-08-bleeding-arms-1208.md`), and adds a supplementary 95 % read. The rules of record stay as written before the run: the -0.25 R floor on n >= 30 and an own day CI90 wholly below 0. The 95 % read cannot change a call in either direction.

## Method of record
- **Script:** `scripts/research/arm_day_cluster_ci.py` (commit 30b549ba, sha256 `61617cd3...8543339a`), test
  `tests/research/test_arm_day_cluster_ci.py`.
- **Input:** a read-only export of `learning_ledger.read_learning_closes(include_excluded=True)` from the brain's
  state, taken 2026-12-08 22:34 UTC (sha256 `4e62c4df...2467ebc`; kept off the repo). Columns used: account, arm,
  opened and exit time, GBP P&L, R, voided, censored, net. An earlier export at 21:43 UTC, which had no `net`
  column, gave the same 516 rows and the same figures.
- **Window:** fills opened in [2026-11-24 13:31, 2026-12-08 13:31) UTC and closed by 13:31, the ruling's read time.
  516 fills, 0 voided, 0 without R, 0 censored, all GBP. Book total -84.15 GBP, the same as the ruling.
- **Statistic:** mean R = sum R / n (trade-weighted), on the ledger's `pnl` (net of the costs the broker reported; rows with commission and swap both recorded: 516 of 516).
- **Net GBP:** the sum of the window's `pnl`, voided rows included. Censored rows leave R by default
  (`--keep-censored` keeps them in, as the 12-08 read did). There were none in this window.
- **Cluster key:** `utc_date`, the UTC calendar date of `opened_utc`. Each draw resamples whole days with
  replacement, as many days as the arm has. Percentile intervals.
- **Seed and draws:** `numpy.random.default_rng(20261209)` for each (account, arm), R first and then net; B = 10,000.
- **CR1-t:** a cluster-robust t interval of mean R with days as clusters and k - 1 df (`r_t90_*`, `r_t95_*`).
  `few_days` marks arms with k < 10.
- **Which interval decides.** A stop or kill read (S1B's kill rule, the RBR15/Z2P rule) uses the percentile day bootstrap CI90 from this script (seed 20261209, B 10,000, utc_date), as the rule was applied on 12-07 and 12-08. A re-enable or promotion read (C3 bar) needs both the percentile and the CR1-t interval to clear 0. The interval that is harder to pass decides any move that adds risk.

**The ruling's own CIs are now pinned.** They came from an ad-hoc script with the same statistic and cluster key:
seed 7, B = 4,000, one generator shared across the groups in sorted order, censored rows kept. The script replays it
with `--emulate-ruling-1208`. On this export the replay gives all 11 CI90s in the ruling's table exactly, to the two
decimals printed.

**Sensitivity.** With `--cluster-key ny17_session_day` (the repo's session day, which rolls at 17:00 New York), only
icm-probe RBR15 changes: 7 days become 6, its R CI95 becomes -0.31..+0.73 and its t95 -0.49..+0.18. No call changes.

## Table (seed 20261209, B 10,000, cluster utc_date)

Rows marked * have fewer than 10 days.

| account | arm | status | n trades | n days | net GBP | net GBP CI95 | mean R | R CI90 | R CI95 | R t90 (CR1) | R t95 (CR1) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| icm-probe | S1A | stopped 12-08 | 31 | 10 | -35.67 | -80.79..+2.79 | -0.359 | -0.617..-0.103 | -0.669..-0.054 | -0.665..-0.053 | -0.737..+0.019 |
| icm-probe | Z2P | stopped 12-08 | 62 | 9* | -27.10 | -47.03..-7.01 | -0.189 | -0.304..-0.076 | -0.333..-0.050 | -0.319..-0.059 | -0.351..-0.028 |
| icm-probe | Z3D | stopped 12-08 | 176 | 9* | -39.70 | -105.23..+17.95 | -0.065 | -0.169..+0.014 | -0.195..+0.029 | -0.171..+0.041 | -0.197..+0.066 |
| icm-probe | F1A | stopped 12-08 | 3 | 3* | -18.39 | -19.08..-18.00 | -1.056 | -1.115..-0.997 | -1.165..-0.987 | -1.217..-0.895 | -1.293..-0.819 |
| icm-probe | S1B | keeper | 33 | 10 | -6.09 | -40.34..+30.96 | -0.071 | -0.320..+0.170 | -0.366..+0.219 | -0.357..+0.214 | -0.424..+0.281 |
| icm-probe | Z10D | keeper | 34 | 8* | +2.98 | -17.79..+23.41 | +0.026 | -0.146..+0.165 | -0.187..+0.189 | -0.154..+0.206 | -0.199..+0.251 |
| icm-probe | Z1P | keeper | 34 | 8* | +16.41 | -9.08..+44.88 | +0.209 | -0.064..+0.503 | -0.116..+0.562 | -0.143..+0.562 | -0.231..+0.649 |
| icm-probe | Z5P | keeper | 22 | 8* | +20.39 | -20.21..+65.65 | +0.269 | -0.185..+0.728 | -0.258..+0.806 | -0.299..+0.837 | -0.441..+0.978 |
| icm-probe | Z9D | keeper | 30 | 8* | +33.19 | -10.16..+82.45 | +0.321 | -0.044..+0.753 | -0.097..+0.856 | -0.158..+0.799 | -0.277..+0.918 |
| icm-probe | GD1P | keeper (GD-1 prereg) | 10 | 10 | -5.15 | -187.74..+200.61 | -0.013 | -0.435..+0.436 | -0.498..+0.529 | -0.533..+0.508 | -0.655..+0.630 |
| icm-demo | GD1D | keeper (GD-1 prereg) | 10 | 10 | -6.39 | -190.86..+199.58 | -0.016 | -0.441..+0.436 | -0.505..+0.528 | -0.540..+0.508 | -0.663..+0.630 |
| icm-probe | RBR15 | stopped 12-07 (#617) | 33 | 7* | +14.02 | -31.46..+62.46 | -0.158 | -0.362..+0.948 | -0.384..+1.229 | -0.614..+0.298 | -0.732..+0.416 |
| vantage-demo | RBR15 | cohort ended 12-06 | 23 | 4* | -12.58 | -19.43..-6.45 | -0.341 | -0.562..-0.195 | -0.568..-0.174 | -0.659..-0.022 | -0.772..+0.090 |
| vantage-demo | S1A | cohort ended 12-06 | 5 | 2* | -13.59 | -19.62..-7.56 | -0.963 | -0.965..-0.957 | -0.965..-0.957 | -0.979..-0.948 | -0.995..-0.932 |
| vantage-demo | S1B | cohort ended 12-06 | 10 | 4* | -6.48 | -16.57..+2.64 | -0.217 | -0.508..+0.046 | -0.518..+0.083 | -0.646..+0.211 | -0.798..+0.363 |

Every n trades equals n R, because no row in the window is voided, censored or lacks an R. The net GBP CI is wide for
the GD-1 arms because each trades once a day and its day P&L runs from -38 to +66 GBP.

## Does the ruling survive?
- **S1A: holds on its coded rule.** The mean, -0.36 R on n 31, is under the -0.25 R floor. The bootstrap R CI95 (-0.67..-0.05) lies below 0, but a cluster-robust t interval on 10 days reaches +0.02, so the 95 % read depends on the method. The GBP CI95 reaches +2.79.
- **Z2P: holds on its rule.** Its own day CI90 lies wholly below 0 under both the bootstrap (-0.30..-0.08) and a cluster-robust t interval (-0.32..-0.06). So does the GBP CI95 (-47..-7).
- **Z3D: holds as a cost-versus-information call.** Its stated purpose, measuring icm slip, is served by the remaining icm-probe senders (153 fills in 14 days). Its mean is -0.065 R with a CI95 upper bound of +0.03 R (bootstrap) or +0.07 R (cluster-robust t), at a cost of -39.70 GBP. It is not a survival call: a 39.70 GBP loss over 14 days on a 10k demo is 0.4 %. It is not a statistical finding of negative edge either, and the CI must not be cited as one.
- **F1A: holds on its stated basis only.** That basis is own r2 -0.65 R on 52 candidates, which this addendum does
  not re-derive. The fills CI is degenerate: 3 fills on 3 days, all full stops. Read it as n/a, as the ruling did.
- **Keepers: none has a CI95 upper bound below 0** in R (bootstrap or CR1-t) or in GBP. The closest is S1B, with an
  R upper bound of +0.22. No keeper meets S1B's coded kill rule (a mean below -0.25 R on n >= 30, or a CI90 wholly
  below 0).
- **Not keepers, for the record.** vantage-demo RBR15 (R CI95 upper -0.17) and vantage-demo S1A (upper -0.96,
  degenerate at n 5) lie below 0 on the bootstrap, but on 4 and 2 days. With so few clusters the interval is not reliable: a cluster-robust t CI95 for vantage RBR15 reaches +0.09. Both stopped when the vantage cohort ended on 12-06.

**Multiplicity.** Twelve arms were read on the window that chose them, with per-arm, unadjusted intervals. Under Holm or BH across the twelve, no arm except the degenerate F1A shows a significant negative mean. The stops are loss-control decisions under per-arm rules. They are reversible, and replay_only keeps recording r2 labels. They are not multiplicity-controlled findings of negative edge.

*Re-derivation note (staff, 2026-12-08).* The sentence above holds on CR1-t p-values: Holm and BH at 0.05,
one-sided or two-sided, leave only F1A. It holds on the bootstrap p-values under two-sided Holm. It does not hold on
the bootstrap p-values under BH, or under one-sided Holm. Here p = (1 + #{draws >= 0}) / (1 + B), on the 12 icm
rows.

| p-values | method | arms passing at 0.05, besides F1A |
|---|---|---|
| bootstrap, two-sided | BH | Z2P (q 0.042) |
| bootstrap, one-sided | BH | Z2P (q 0.021), S1A (q 0.034) |
| bootstrap, one-sided | Holm | Z2P (0.039) |

The conclusion is unchanged. The stops are per-arm loss-control decisions, and the intervals here are not a
multiplicity-controlled finding.
