# sr-v4 training report (history OOF 2014-17)

Descriptive record of the sr-v4 v0 fits, as required by the pre-registration (`docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md` rev 6, §5; ADR 0114). **This report is never a selector.** The verdicts are the pre-registered §5 classes computed by `goldbot/research/sr_v4.py`; nothing here ranks, tunes or chooses an arm. Confirm (2018-25) and the holdout were not read. On demo the only evidence is forward (§7).

## Provenance

| Item | Value |
|---|---|
| rows_sha256 | `f025cff176c5193d1443bf33c2b90aee3a8058d491843845ae97ae824f1cf5c5` |
| live_costs_sha256 | `b6087300d4c314cf173e47a3ed32a4398fc62af0b57ae81784999f883f4e180a` |
| parity_sha256 | `fe983a31d750cf42101b002c5f7291138915c70035f05fa3040a1fc18d1d5d39` |
| s_ref_sha256 | `7a27e4d9482f8ea009cb15fc4c9accea2e601e2e1a9772bde7a942de63c1871b` |
| rows_feature_version | `f-2c6ea5635b` |
| cost_model | `hr-r2-vm-v2:5af2bca957e2` |
| built_utc | `2026-11-30 06:52:06.421184+00:00` |
| K | 8 rows booked before any fit (trials 3463-3470, family `sr-v4`) |
| Fit wall time | ~95 min, one core |

## Verdicts

No arm is SCREEN-POSITIVE, so no arm enters confirm (§7, R7). No arm is HARMFUL, so all 8 are served in Phase A shadow (learning class, no edge claim). The base (take-all) mean net is negative on every arm; the filters mostly avoid cost on a losing base rather than show skill.

| Arm | tf | Trial | Verdict | OOF n | days | kept | kept days | keep share | base net R | base gross R | kept net R | S | S lo95 | S at 2x cost | Δ | Δ ub95 | Δ live | Δ live ub95 | live cost R | live keep share |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Z2P | 1m | 3463 | ABSTAIN | 10,407 | 792 | 33 | 31 | 0.003 | -0.128 | +0.023 | — | +0.000 | +0.000 | +0.000 | +0.128 | +0.143 | +0.137 | +0.152 | 0.160 | 0.002 |
| Z9D | 5m | 3464 | ABSTAIN | 5,822 | 791 | 44 | 42 | 0.008 | -0.084 | +0.017 | — | +0.000 | +0.000 | +0.000 | +0.081 | +0.105 | +0.087 | +0.111 | 0.107 | 0.006 |
| Z10D | 5m | 3465 | ABSTAIN | 5,687 | 792 | 0 | 0 | 0.000 | -0.126 | -0.026 | — | +0.000 | +0.000 | +0.000 | +0.126 | +0.149 | +0.132 | +0.156 | 0.107 | 0.000 |
| Z5P | 5m | 3466 | ABSTAIN | 5,412 | 792 | 8 | 7 | 0.001 | -0.081 | +0.020 | — | +0.000 | +0.000 | +0.000 | +0.081 | +0.107 | +0.084 | +0.111 | 0.104 | 0.001 |
| Z3D | 5m | 3467 | NULL | 3,900 | 703 | 717 | 447 | 0.184 | -0.073 | +0.028 | -0.022 | -0.004 | -0.017 | -0.022 | +0.069 | +0.093 | +0.076 | +0.102 | 0.107 | 0.163 |
| S1B | 5m | 3468 | NULL | 3,425 | 789 | 214 | 166 | 0.062 | -0.100 | +0.005 | -0.053 | -0.003 | -0.010 | -0.008 | +0.097 | +0.125 | +0.114 | +0.142 | 0.119 | 0.012 |
| S1A | 5m | 3469 | NULL | 3,296 | 787 | 963 | 513 | 0.292 | -0.088 | +0.017 | -0.063 | -0.018 | -0.041 | -0.044 | +0.070 | +0.105 | +0.090 | +0.127 | 0.120 | 0.155 |
| RBR15 | 15m | 3470 | ABSTAIN | 19,814 | 789 | 2 | 2 | 0.000 | -0.235 | -0.069 | — | +0.000 | +0.000 | +0.000 | +0.235 | +0.253 | +0.243 | +0.261 | 0.174 | 0.000 |

Keep share here is kept/n from the read. On ABSTAIN arms the objective read reports `keep_share` 0 by convention (abstained read); the real share is the one shown.

### SCREEN-POSITIVE legs

| Arm | S ≥ +0.05 | S lo95 > 0 | kept mean > 0 | gross skill ≥ 0 | 2x cost ≥ 0 |
|---|---|---|---|---|---|
| Z2P | no | no | no | yes | yes |
| Z9D | no | no | no | yes | yes |
| Z10D | no | no | no | yes | yes |
| Z5P | no | no | no | yes | yes |
| Z3D | no | no | no | yes | no |
| S1B | no | no | no | yes | no |
| S1A | no | no | no | yes | no |
| RBR15 | no | no | no | yes | yes |

### S split (obj-v1 decomposition)

| Arm | gross skill | realised cost avoidance | cost avoidance | path cost | base |
|---|---|---|---|---|---|
| Z2P | +0.000 | +0.000 | +0.000 | +0.000 | -0.000 |
| Z9D | +0.000 | +0.000 | +0.000 | +0.000 | -0.000 |
| Z10D | +0.000 | +0.000 | +0.000 | +0.000 | -0.000 |
| Z5P | +0.000 | +0.000 | +0.000 | +0.000 | -0.000 |
| Z3D | +0.009 | +0.000 | -0.000 | +0.001 | -0.013 |
| S1B | +0.002 | +0.001 | +0.002 | -0.000 | -0.006 |
| S1A | +0.002 | +0.005 | +0.006 | -0.000 | -0.026 |
| RBR15 | +0.000 | +0.000 | +0.000 | +0.000 | -0.000 |

## Counts, n_eff, inputs and parity

| Arm | rows (tiers) | tier-dropped | trained rows | n_eff v0 | c | inputs (order) | parity removals | parity by broker | night share v0 |
|---|---|---|---|---|---|---|---|---|---|
| Z2P | 27,883 | 11,293 | 16,590 | 3,680 | 7 | side, tsmom_score, dist_vwap48_atr, rv_ratio, er_30, bb_z_20, ret_16 | none | icm True, vantage True | 1.000 |
| Z9D | 14,837 | 5,652 | 9,185 | 3,196 | 6 | side, tsmom_score, dist_vwap48_atr, rv_ratio, er_30, bb_z_20 | none | icm True, vantage True | 1.000 |
| Z10D | 14,578 | 5,852 | 8,726 | 3,223 | 6 | side, tsmom_score, dist_vwap48_atr, rv_ratio, er_30, bb_z_20 | none | icm True, vantage True | 1.000 |
| Z5P | 13,669 | 5,601 | 8,068 | 3,124 | 6 | side, tsmom_score, dist_vwap48_atr, rv_ratio, er_30, bb_z_20 | none | icm True, vantage True | 1.000 |
| Z3D | 13,197 | 6,149 | 7,048 | 2,362 | 5 | side, tsmom_score, dist_vwap48_atr, rv_ratio, er_30 | none | icm True, vantage True | 1.000 |
| S1B | 8,867 | 3,357 | 5,510 | 2,599 | 5 | side, tsmom_score, dist_vwap48_atr, rv_ratio, er_30 | none | icm True, vantage True | 1.000 |
| S1A | 8,535 | 3,236 | 5,299 | 2,559 | 3 | side, tsmom_score, dist_vwap48_atr | none | icm True, vantage True | 1.000 |
| RBR15 | 50,418 | 19,331 | 31,087 | 1,294 | 2 | side, tsmom_score | none | icm True, vantage True | 0.005 |

An intercept-dominated arm is a cost-and-level filter (a + b·z − cost(x) > 0), not a learned edge (§3).

## Leak suite

Any failed leg blocks the arm. All 8 pass. The card's 0.52-AUC planted leak is below the detectable level where marked; exact truncation is then the binding check (§4).

| Arm | truncation 2014-17 | canary recovered / expected | shuffle AUC (min detectable) | planted (sized) caught | planted 0.52 caught / detectable | +1 bar ΔAUC | −1 bar ok | pass |
|---|---|---|---|---|---|---|---|---|
| Z2P | all | 0.0393 / 0.0352 | 0.503 (0.023) | True | False / False | -0.024 | True | True |
| Z9D | all | 0.0383 / 0.0341 | 0.514 (0.031) | True | False / False | -0.066 | True | True |
| Z10D | all | 0.0383 / 0.0338 | 0.504 (0.031) | True | False / False | -0.081 | True | True |
| Z5P | all | 0.0376 / 0.0331 | 0.489 (0.032) | True | False / False | +0.026 | True | True |
| Z3D | all | 0.0361 / 0.0321 | 0.501 (0.037) | True | False / False | +0.043 | True | True |
| S1B | all | 0.0365 / 0.0320 | 0.499 (0.039) | True | False / False | -0.133 | True | True |
| S1A | all | 0.0364 / 0.0318 | 0.491 (0.042) | True | False / False | -0.092 | True | True |
| RBR15 | all | 0.0286 / 0.0231 | 0.501 (0.016) | True | True / True | -0.034 | True | True |

## Per OOF year

### Z2P (1m)

| Year | n | keep share | S | S native | AUC | IC | cal-in-large | slope | spread paid R |
|---|---|---|---|---|---|---|---|---|---|
| 2014 | 2,298 | 0.000 | +0.000 | +0.000 | +0.522 | +0.028 | +0.007 | 0.94 | 0.493 |
| 2015 | 2,742 | 0.004 | +0.002 | -0.000 | +0.520 | +0.050 | -0.014 | 1.32 | 0.547 |
| 2016 | 2,486 | 0.007 | -0.000 | -0.003 | +0.491 | +0.010 | -0.035 | 0.30 | 0.494 |
| 2017 | 2,881 | 0.002 | +0.000 | -0.001 | +0.527 | +0.039 | -0.042 | 0.99 | 0.482 |

Score decile (low → high) × mean net R: -0.184, -0.136, -0.193, -0.115, -0.102, -0.124, -0.141, -0.111, -0.121, -0.049

Half-split coefficient signs agree: side yes, tsmom_score no, dist_vwap48_atr no, rv_ratio yes, er_30 yes, bb_z_20 yes, ret_16 no

v0 coefficients: intercept +0.032; side -0.022, tsmom_score -0.002, dist_vwap48_atr +0.004, rv_ratio +0.019, er_30 +0.008, bb_z_20 +0.014, ret_16 -0.009

v0 keep share on 2017 (breaker baseline, §6): 0.0010. v0 sha `34dc1f54ff8f`.

### Z9D (5m)

| Year | n | keep share | S | S native | AUC | IC | cal-in-large | slope | spread paid R |
|---|---|---|---|---|---|---|---|---|---|
| 2014 | 1,159 | 0.018 | -0.008 | -0.012 | +0.497 | +0.021 | +0.038 | -0.69 | 0.305 |
| 2015 | 1,396 | 0.016 | -0.008 | -0.011 | +0.490 | -0.017 | +0.012 | -1.08 | 0.367 |
| 2016 | 1,338 | 0.000 | +0.000 | +0.000 | +0.524 | +0.020 | +0.013 | 1.60 | 0.309 |
| 2017 | 1,929 | 0.000 | +0.000 | +0.000 | +0.510 | +0.011 | +0.009 | 0.19 | 0.343 |

Score decile (low → high) × mean net R: -0.072, -0.108, +0.033, -0.094, -0.181, -0.067, -0.107, -0.075, -0.101, -0.072

Half-split coefficient signs agree: side no, tsmom_score no, dist_vwap48_atr yes, rv_ratio yes, er_30 no, bb_z_20 yes

v0 coefficients: intercept +0.012; side -0.009, tsmom_score -0.008, dist_vwap48_atr -0.009, rv_ratio -0.022, er_30 -0.006, bb_z_20 +0.012

v0 keep share on 2017 (breaker baseline, §6): 0.0005. v0 sha `1addab6c8dfd`.

### Z10D (5m)

| Year | n | keep share | S | S native | AUC | IC | cal-in-large | slope | spread paid R |
|---|---|---|---|---|---|---|---|---|---|
| 2014 | 1,082 | 0.000 | +0.000 | +0.000 | +0.487 | -0.027 | -0.046 | -1.28 | 0.289 |
| 2015 | 1,424 | 0.000 | +0.000 | +0.000 | +0.512 | +0.023 | -0.012 | 0.85 | 0.306 |
| 2016 | 1,378 | 0.000 | +0.000 | +0.000 | +0.520 | +0.052 | +0.052 | 1.20 | 0.344 |
| 2017 | 1,803 | 0.000 | +0.000 | +0.000 | +0.534 | +0.058 | +0.013 | 1.41 | 0.310 |

Score decile (low → high) × mean net R: -0.154, -0.160, -0.091, -0.220, -0.183, -0.109, -0.036, -0.033, -0.161, -0.111

Half-split coefficient signs agree: side no, tsmom_score yes, dist_vwap48_atr yes, rv_ratio no, er_30 yes, bb_z_20 no

v0 coefficients: intercept -0.025; side -0.010, tsmom_score +0.039, dist_vwap48_atr -0.027, rv_ratio -0.006, er_30 -0.013, bb_z_20 +0.004

v0 keep share on 2017 (breaker baseline, §6): 0.0000. v0 sha `96bbb9f4f6d7`.

### Z5P (5m)

| Year | n | keep share | S | S native | AUC | IC | cal-in-large | slope | spread paid R |
|---|---|---|---|---|---|---|---|---|---|
| 2014 | 1,200 | 0.000 | +0.000 | +0.000 | +0.512 | +0.010 | +0.021 | 1.69 | 0.309 |
| 2015 | 1,423 | 0.001 | +0.000 | -0.001 | +0.499 | +0.008 | +0.051 | -0.42 | 0.339 |
| 2016 | 1,233 | 0.000 | +0.000 | +0.000 | +0.550 | +0.087 | +0.025 | 3.37 | 0.345 |
| 2017 | 1,556 | 0.004 | -0.001 | -0.002 | +0.558 | +0.097 | -0.004 | 2.77 | 0.314 |

Score decile (low → high) × mean net R: -0.113, -0.104, -0.094, -0.173, -0.108, -0.154, -0.068, -0.034, +0.015, +0.022

Half-split coefficient signs agree: side yes, tsmom_score yes, dist_vwap48_atr yes, rv_ratio no, er_30 no, bb_z_20 yes

v0 coefficients: intercept +0.008; side +0.004, tsmom_score +0.038, dist_vwap48_atr -0.038, rv_ratio -0.007, er_30 -0.015, bb_z_20 +0.026

v0 keep share on 2017 (breaker baseline, §6): 0.0154. v0 sha `db6db7d4acd9`.

### Z3D (5m)

| Year | n | keep share | S | S native | AUC | IC | cal-in-large | slope | spread paid R |
|---|---|---|---|---|---|---|---|---|---|
| 2014 | 821 | 0.161 | -0.002 | -0.042 | +0.481 | -0.001 | +0.005 | 0.21 | 0.319 |
| 2015 | 1,026 | 0.182 | +0.018 | -0.037 | +0.513 | +0.058 | -0.017 | 1.54 | 0.336 |
| 2016 | 1,134 | 0.223 | -0.021 | -0.077 | +0.478 | -0.022 | -0.028 | -0.59 | 0.337 |
| 2017 | 919 | 0.158 | -0.010 | -0.046 | +0.519 | +0.029 | -0.110 | 1.94 | 0.294 |

Score decile (low → high) × mean net R: -0.119, -0.061, -0.107, -0.082, -0.084, -0.085, -0.003, -0.113, +0.004, -0.076

Half-split coefficient signs agree: side no, tsmom_score yes, dist_vwap48_atr no, rv_ratio yes, er_30 yes

v0 coefficients: intercept +0.056; side +0.000, tsmom_score +0.020, dist_vwap48_atr +0.005, rv_ratio +0.001, er_30 +0.017

v0 keep share on 2017 (breaker baseline, §6): 0.1219. v0 sha `fa407953c192`.

### S1B (5m)

| Year | n | keep share | S | S native | AUC | IC | cal-in-large | slope | spread paid R |
|---|---|---|---|---|---|---|---|---|---|
| 2014 | 620 | 0.092 | +0.008 | -0.021 | +0.516 | +0.047 | -0.020 | 0.73 | 0.316 |
| 2015 | 802 | 0.079 | -0.008 | -0.022 | +0.494 | -0.024 | +0.016 | -0.20 | 0.351 |
| 2016 | 846 | 0.051 | -0.001 | -0.016 | +0.531 | +0.001 | -0.038 | 1.41 | 0.339 |
| 2017 | 1,157 | 0.044 | -0.008 | -0.025 | +0.484 | -0.039 | -0.012 | -0.58 | 0.341 |

Score decile (low → high) × mean net R: -0.112, -0.063, -0.109, -0.174, -0.051, -0.143, -0.148, -0.107, -0.055, -0.043

Half-split coefficient signs agree: side yes, tsmom_score no, dist_vwap48_atr yes, rv_ratio yes, er_30 no

v0 coefficients: intercept +0.013; side -0.024, tsmom_score +0.016, dist_vwap48_atr -0.032, rv_ratio +0.012, er_30 -0.011

v0 keep share on 2017 (breaker baseline, §6): 0.0112. v0 sha `e5a22e85ecd6`.

### S1A (5m)

| Year | n | keep share | S | S native | AUC | IC | cal-in-large | slope | spread paid R |
|---|---|---|---|---|---|---|---|---|---|
| 2014 | 595 | 0.395 | -0.003 | -0.104 | +0.480 | -0.021 | -0.069 | 0.38 | 0.277 |
| 2015 | 774 | 0.348 | -0.002 | -0.100 | +0.475 | -0.023 | -0.012 | 0.18 | 0.384 |
| 2016 | 810 | 0.305 | -0.010 | -0.096 | +0.502 | +0.027 | -0.118 | 0.59 | 0.320 |
| 2017 | 1,117 | 0.190 | -0.044 | -0.097 | +0.447 | -0.079 | -0.030 | -1.95 | 0.353 |

Score decile (low → high) × mean net R: +0.057, -0.123, -0.201, -0.171, -0.093, -0.012, -0.064, -0.152, -0.100, -0.025

Half-split coefficient signs agree: side no, tsmom_score no, dist_vwap48_atr yes

v0 coefficients: intercept +0.054; side -0.014, tsmom_score +0.021, dist_vwap48_atr -0.036

v0 keep share on 2017 (breaker baseline, §6): 0.1003. v0 sha `000d2c3200f1`.

### RBR15 (15m)

| Year | n | keep share | S | S native | AUC | IC | cal-in-large | slope | spread paid R |
|---|---|---|---|---|---|---|---|---|---|
| 2014 | 3,744 | 0.000 | +0.000 | +0.000 | +0.500 | +0.005 | -0.001 | 0.58 | 0.492 |
| 2015 | 4,832 | 0.000 | -0.000 | -0.000 | +0.484 | -0.016 | -0.058 | -0.77 | 0.542 |
| 2016 | 4,820 | 0.000 | +0.000 | +0.000 | +0.507 | +0.014 | +0.023 | 1.38 | 0.502 |
| 2017 | 6,418 | 0.000 | +0.000 | +0.000 | +0.484 | -0.019 | -0.011 | -0.22 | 0.569 |

Score decile (low → high) × mean net R: -0.221, -0.244, -0.249, -0.219, -0.241, -0.240, -0.255, -0.229, -0.208, -0.243

Half-split coefficient signs agree: side yes, tsmom_score no

v0 coefficients: intercept -0.050; side -0.016, tsmom_score +0.002

v0 keep share on 2017 (breaker baseline, §6): 0.0000. v0 sha `eb6e6e2ac3cb`.

## What happens next

- Phase A shadow: v0 of all 8 arms scores every candidate of its replay-only row (§6). No demo entry and no money effect; real money is out of scope (§7).
- The 8 trials close as `inconclusive` (§5 verdict, served in shadow, confirm not entered, no edge claim). The forward v0 is the evidence object.
- Phase B (RBR15V4 gate on icm-probe) needs the trading-safety review of the hook; Phase C waits for F3 in Phase A.
