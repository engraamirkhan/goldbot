# Pinned rows build `rows_native` (sha256 f025cff1…): why RBR15 has 3.7× the #535 counts

Build record for the sr-v4 pinned history rows (`~/tmp/hr-rows-1130/rows_native.parquet`, byte-identical to
`cache_native_1129.parquet`; sha256 `f025cff176c5193d1443bf33c2b90aee3a8058d491843845ae97ae824f1cf5c5`). It was built
2026-11-30 02:59 UTC at git head 5cfc507f (clean) by `scripts/research/history_replay_rows.py native`. This record
sits beside the build's other records in this folder (oracle, parity, volmatch). The local manifest
`rows_native.json` is left untouched because it is provenance-pinned. Written 2026-12-01, label-free: only
candidate ids, decision times, sides, session days and the decision-time stop columns were read; no label column was
loaded.

## The finding

| | #535 counts (2026-11-29, `~/tmp/hr-counts-1129/learn`) | Pinned build (2026-11-30) |
|---|---|---|
| RBR15 15m learn rows (2010-17) | 13,602 | 50,418 (all candidate ids unique) |
| Session days, median rows a day | 1,923, 5 | 2,000, 25 |
| Rows a year | 1,728 / 3,102 / 2,248 / 2,217 / 1,217 / 1,037 / 1,497 / 556 (2010..2017) | 4,936 / 6,668 / 6,407 / 6,291 / 6,691 / 6,456 / 6,551 / 6,418 |
| Hold span (horizon end − decision), median / max | 1,516 / 6,136 min | 1,441 / 1,441 min |

**Cause: a rule-body change in the replay's skip band, not an emission change.** Commit c6c1b682 (2026-11-30T01:57Z,
"RBR15 vol-match gated (k scales its dollar band)", quant ruling 2 on #542, ADR 0114 decision 1 as amended) made
`candidate_rows` run RBR15's rule without its dollar skip band (`min_stop_usd` 1.0, `max_stop_usd` 40.0, a post-screen
on the structural ATR stop) and then apply the band multiplied by k(t) = L_tf(t) / L_REF[15m]. The structural stop
itself is not scaled. In 2010-17, k has median 0.22 (p10 0.16, p90 0.32), so the $1.00 floor became about $0.22. The
#535 counts applied the literal $1.00 floor. Most 2010-17 RBR15 stops were under $1 (median literal stop $0.64), so
the floor removed most of them.

Evidence, reconciled exactly:
- Of the 50,418 pinned rows, **13,107** have a literal stop (`stop_literal_usd`) inside the unscaled $1–$40 band. These
  are exactly the 13,107 pinned decision times that also appear in the #535 rows. The other **37,311** pinned rows all
  have a literal stop below $1.00 (0 above $40): they are the rows the k-scaled floor admits.
- On the overlapping decision times the emission is identical (same 15-minute bar closes, same sides). The rule body
  upstream of the skip band did not change.
- 495 of the 13,602 #535 rows are not in the pinned build:
  - 473 fall before the pinned build's first RBR15 row (2010-04-05 19:45 UTC). That is the build's memory rule: a row
    whose engine memory holds fewer than ENGINE_MINUTES (90,000) minutes is dropped, and no warm-up is read from
    test_old. k also needs VOL_SESSIONS (60) prior sessions.
  - 22 later rows (0.16 %) are not attributed one by one. They sit in the high-volatility spells of Aug 2011 and Apr
    2013 and at some 00:00 UTC session starts. The likely reasons are the k-scaled upper edge ($40·k) or no vol level.
- The flat yearly profile is the signature of a volatility-matched band. The #535 profile tracked the dollar level of
  2010-17 volatility.

A second difference that matters for capacity, though not for the count: the hold span changed from #535's (median
1,516 min, max 6,136) to the engine's span (`sr_v4_live.engine_hold_s`, max_bars + 1 bars; sr-v4 rev 6 "the live rows
use the same span"), 1,441 min for every RBR15 row.

## Capacity (program risk; reported, sr-v4 unchanged)

sr-v4's frozen RBR15 c = 2 (card §3 table, "Rows are #535's native-timeframe learn candidates": 13,602 rows, fold
2010-13 n_eff 969) was computed on the **#535 counts**, not on this pinned build. Recomputed label-free on the pinned
build with the card's own rule: `sr_v4.uniqueness` over [decision, horizon end), `sr_v4.n_eff` at ρ_u,day 0.447 (15m),
smallest fold 2010-13 by `sr_v4.train_mask(2014, embargo 5 d)`, and Riley columns (1 − 430/n)(n + 540)/430:

| Row set (pinned build) | rows | fold 2010-13 rows | fold n_eff | Riley columns (fold) | n_eff 2010-17 | Riley (2010-17) |
|---|---|---|---|---|---|---|
| all RBR15 rows | 50,418 | 24,226 | 1,016 | 2.09 | 2,105 | 4.90 |
| after the r11 C/F/P tier drop (the rows sr-v4 trained on: 31,087, n_eff v0 1,294, both reproduced exactly) | 31,087 | 11,273 | **463** | **0.16** | 1,294 | 2.85 |

- On all pinned rows, c = 2 still holds (2.09).
- On the rows sr-v4 actually trains on (after the tier drop, which the §3 table did not apply), the smallest fold's
  n_eff is 463. The card's rule then allows 0 β columns: an intercept-only cost-and-level filter.
- At the #535 fold n_eff (969), the card's own formula gives 1.95, below the frozen c = 2. S1A (3.84 → c 3) shows the
  table otherwise floors.

These are counts for the quant. c is frozen by the card and is not recomputed here.
