# Bleeding-arms ruling 2026-12-08: CI addendum (quant condition 1-C)

Report-only. No new trial, K +0, no config change. It attaches the CI script, seed and cluster key behind the CIs
quoted in the research-director's ruling of 2026-12-08 (PERF-BLEEDING-ARMS; handoff
`docs/handoff.d/2026-12-08-bleeding-arms-1208.md`), and re-reads each call at 95 %.

## Method of record
- **Script:** `scripts/research/arm_day_cluster_ci.py` (commit 7ff8422f, sha256 `eced5356...d54ce8`), test
  `tests/research/test_arm_day_cluster_ci.py`.
- **Input:** a read-only export of `learning_ledger.read_learning_closes(include_excluded=True)` from the brain's
  state, taken 2026-12-08 21:43 UTC (sha256 `9f78312f...dde8161`; kept off the repo). Columns: account, arm, opened and
  exit time, GBP net P&L, R, voided, censored.
- **Window:** fills opened in [2026-11-24 13:31, 2026-12-08 13:31) UTC and closed by 13:31, the ruling's read time.
  516 fills, 0 voided, 0 without R, 0 censored, all GBP. Book total -84.15 GBP, the same as the ruling.
- **Statistic:** mean net R = sum R / n (trade-weighted). Net GBP = the sum of the window's net P&L.
- **Cluster key:** `utc_date`, the UTC calendar date of `opened_utc`. Each draw resamples whole days with
  replacement, as many days as the arm has. Percentile intervals.
- **Seed and draws:** `numpy.random.default_rng(20261209)` for each (account, arm), R first and then net; B = 10,000.

**The ruling's own CIs are now pinned.** They came from an ad-hoc script with the same statistic and cluster key:
seed 7, B = 4,000 and one generator shared across the groups in sorted order. Run on this export, that procedure
gives every CI90 in the ruling's table exactly, to the two decimals printed. Re-running the committed script with
`--seed 7 --draws 4000` moves no bound by more than 0.02 R.

**Sensitivity.** With `--cluster-key ny17_session_day` (the repo's session day, which rolls at 17:00 New York), only
icm-probe RBR15 changes: 7 days become 6, and its R CI95 becomes -0.31..+0.73. No call changes.

## Table (seed 20261209, B 10,000, cluster utc_date)

| account | arm | status | n trades | n days | net GBP | net GBP CI95 | mean R | R CI90 | R CI95 |
|---|---|---|---|---|---|---|---|---|---|
| icm-probe | S1A | stopped 12-08 | 31 | 10 | -35.67 | -80.79..+2.79 | -0.359 | -0.617..-0.103 | -0.669..-0.054 |
| icm-probe | Z2P | stopped 12-08 | 62 | 9 | -27.10 | -47.03..-7.01 | -0.189 | -0.304..-0.076 | -0.333..-0.050 |
| icm-probe | Z3D | stopped 12-08 | 176 | 9 | -39.70 | -105.23..+17.95 | -0.065 | -0.169..+0.014 | -0.195..+0.029 |
| icm-probe | F1A | stopped 12-08 | 3 | 3 | -18.39 | -19.08..-18.00 | -1.056 | -1.115..-0.997 | -1.165..-0.987 |
| icm-probe | S1B | keeper | 33 | 10 | -6.09 | -40.34..+30.96 | -0.071 | -0.320..+0.170 | -0.366..+0.219 |
| icm-probe | Z10D | keeper | 34 | 8 | +2.98 | -17.79..+23.41 | +0.026 | -0.146..+0.165 | -0.187..+0.189 |
| icm-probe | Z1P | keeper | 34 | 8 | +16.41 | -9.08..+44.88 | +0.209 | -0.064..+0.503 | -0.116..+0.562 |
| icm-probe | Z5P | keeper | 22 | 8 | +20.39 | -20.21..+65.65 | +0.269 | -0.185..+0.728 | -0.258..+0.806 |
| icm-probe | Z9D | keeper | 30 | 8 | +33.19 | -10.16..+82.45 | +0.321 | -0.044..+0.753 | -0.097..+0.856 |
| icm-probe | GD1P | keeper (GD-1 prereg) | 10 | 10 | -5.15 | -187.74..+200.61 | -0.013 | -0.435..+0.436 | -0.498..+0.529 |
| icm-demo | GD1D | keeper (GD-1 prereg) | 10 | 10 | -6.39 | -190.86..+199.58 | -0.016 | -0.441..+0.436 | -0.505..+0.528 |
| icm-probe | RBR15 | stopped 12-07 (#617) | 33 | 7 | +14.02 | -31.46..+62.46 | -0.158 | -0.362..+0.948 | -0.384..+1.229 |
| vantage-demo | RBR15 | cohort ended 12-06 | 23 | 4 | -12.58 | -19.43..-6.45 | -0.341 | -0.562..-0.195 | -0.568..-0.174 |
| vantage-demo | S1A | cohort ended 12-06 | 5 | 2 | -13.59 | -19.62..-7.56 | -0.963 | -0.965..-0.957 | -0.965..-0.957 |
| vantage-demo | S1B | cohort ended 12-06 | 10 | 4 | -6.48 | -16.57..+2.64 | -0.217 | -0.508..+0.046 | -0.518..+0.083 |

Every n trades equals n R, because no row in the window is voided or lacks an R. The net GBP CI is wide for the GD-1
arms because each trades once a day and its day P&L runs from -38 to +66 GBP.

## Does the ruling survive?
- **S1A: holds.** The R CI95 (-0.67..-0.05) lies wholly below 0, and the mean is under the -0.25 R floor on n 31.
  The GBP CI95 reaches just above 0 (+2.79).
- **Z2P: holds, and more strongly.** Both the R CI95 (-0.33..-0.05) and the GBP CI95 (-47..-7) lie wholly below 0.
- **Z3D: holds on its stated basis only.** The quant addendum puts that basis as the GBP loss under ADR 0106
  (survival first): -39.70 GBP, the largest of any arm. Its own CI95 spans 0 in R (-0.20..+0.03) and in GBP. The
  stop is therefore a survival call. It is not a statistical finding of negative edge, and the CI must not be cited
  as one.
- **F1A: holds on its stated basis only.** That basis is own r2 -0.65 R on 52 candidates, which this addendum does
  not re-derive. The fills CI is degenerate: 3 fills on 3 days, all full stops. Read it as n/a, as the ruling did.
- **Keepers: none has a CI95 upper bound below 0**, in R or in GBP. The closest is S1B, with an R upper bound of
  +0.22. No keeper meets S1B's coded kill rule (a mean below -0.25 R on n >= 30, or a CI90 wholly below 0).
- **Not keepers, for the record.** vantage-demo RBR15 (R CI95 upper -0.17) and vantage-demo S1A (upper -0.96,
  degenerate at n 5) lie wholly below 0. Both stopped when the vantage cohort ended on 12-06.
