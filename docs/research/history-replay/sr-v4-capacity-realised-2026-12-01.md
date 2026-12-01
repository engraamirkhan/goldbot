# sr-v4 capacity on the realised training design (label-free, 2026-12-01)

This is the record behind sr-v4 Erratum 1 (`docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md`). It
answers one question per arm: how many β columns does the card's §3 rule allow on the rows sr-v4 actually trained on,
and how many were served? No label column was loaded.

**Method.** For each of the 8 `sr_v4.ARMS`, on its native timeframe:
1. Start from the pinned rows build `rows_native` (sha256 `f025cff176c5193d1443bf33c2b90aee3a8058d491843845ae97ae824f1cf5c5`). Read only
   these columns: candidate_id, arm, tf, side, decision_utc, session_day, horizon_end_utc, spread_dec_usd.
2. Apply the r11 C/F/P tier drop (`sr_v4.drop_tiered`, `tiers_dukascopy_r11-v2.1.csv`).
3. Drop rows without a decision quote, as `sr_v4_train.arm_rows` does.
4. Apply the parity removals of `parity-2026-11-29.json`. There are none for any arm; they remove columns, not rows.
5. Compute n_eff with `sr_v4.uniqueness` and `sr_v4.n_eff` at the arm's ρ_u,day (R3: 1m 0.25, 5m 0.25, 15m 0.447),
   on the smallest fold, 2010-13 (`sr_v4.train_mask(rows, 2014, embargo_days[arm])`).
6. Allowed β columns = floor((1 − 430/n)(n + 540)/430), floored at 0.

**Check.** Every arm reproduces the training report's "trained rows" and "n_eff v0" exactly.

| Arm | tf | ρ_u,day | embargo (d) | rows (build) | tier-dropped | trained rows (report) | n_eff v0 (report) | fold 2010-13 rows | fold n_eff | Riley (1 − 430/n)(n + 540)/430 | **allowed (floor)** | **served c** |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Z2P | 1m | 0.25 | 4 | 27,883 | 11,293 | 16,590 (16,590) | 3,680 (3,680) | 6,183 | 1,290.5 | 2.84 | **2** | **7** |
| Z9D | 5m | 0.25 | 3 | 14,837 | 5,652 | 9,185 (9,185) | 3,196 (3,196) | 3,363 | 1,158.1 | 2.48 | **2** | **6** |
| Z10D | 5m | 0.25 | 3 | 14,578 | 5,852 | 8,726 (8,726) | 3,223 (3,223) | 3,039 | 1,128.9 | 2.40 | **2** | **6** |
| Z5P | 5m | 0.25 | 1 | 13,669 | 5,601 | 8,068 (8,068) | 3,124 (3,124) | 2,656 | 1,054.5 | 2.20 | **2** | **6** |
| Z3D | 5m | 0.25 | 3 | 13,197 | 6,149 | 7,048 (7,048) | 2,362 (2,362) | 3,148 | 964.2 | 1.94 | **1** | **5** |
| S1B | 5m | 0.25 | 4 | 8,867 | 3,357 | 5,510 (5,510) | 2,599 (2,599) | 2,085 | 959.9 | 1.93 | **1** | **5** |
| S1A | 5m | 0.25 | 2 | 8,535 | 3,236 | 5,299 (5,299) | 2,559 (2,559) | 2,003 | 945.1 | 1.88 | **1** | **3** |
| RBR15 | 15m | 0.447 | 5 | 50,418 | 19,331 | 31,087 (31,087) | 1,294 (1,294) | 11,273 | 462.6 | 0.16 | **0** | **2** |

**How this differs from the quant's rough estimates.** The quant estimated Z2P 4, Z9D 3, Z10D 3, Z5P 3, Z3D 2, S1B 2,
S1A 3 and RBR15 0. The exact counts are lower for every arm except RBR15:
- Z2P allows 2, not 4. Z9D, Z10D and Z5P allow 2, not 3. Z3D and S1B allow 1, not 2. S1A allows 1, not 3.
- All of them exceed the card's rule: the §3 table froze c on #535's counts, before the tier drop and the build changes.

The served c equals the card's frozen c for every arm (`history_rows.CARD_C`, `parity.served_c`).
