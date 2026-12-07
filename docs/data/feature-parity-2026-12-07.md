# Train/serve feature parity: root cause (2026-12-07)

Owner: data-engineer. Trigger: G7 red-team 2026-12-07, CTO finding F7 and research-director finding 2.
In the last 7 days, 0 of 374 candidates had an engine-scored vector equal to the nightly snapshot of the same candidate.

## Verdict

- **No leak.** The nightly snapshot is point-in-time correct. Rebuilding it from the store reproduced all 20 sampled
  snapshots exactly (0 of 240 columns differ). Each one read no minute later than its decision:
  `available_utc_max` equals the decision bar close on all 20. The minute versions it read were the engine's live
  minutes, written 1-9 s after their close. The broker-M1 copies were not used, because they were written at 23:20
  that day, after the decision. The OOS figures since 11-15 are not inflated by snapshot look-ahead. They were
  measured on vectors the served model never sees, which is a separate problem (see Impact).
- **The skew has three causes.** The first two are proven by exact reconstruction: the engine vector was rebuilt
  from the store with the engine's own read rule and matched with 0 columns differing.
- **The CTO hypothesis (memory since the last restart) is not the cause.** Every start warm-loads the store's
  90,000 minutes (`engine/history.py warm_start`), so a restart does not shorten the window.

| # | Cause | Wrong side | Affects | Fixed here |
|---|---|---|---|---|
| RC1 | A 1m/5m arm decides on `bars_1m` plus the minutes not yet built from its ticks and fetched broker bars (`exploration._minutes`). The shadow scorer was given `eng.bars_1m` alone, so the vector usually lacked the decision bar's last minute. | engine (scorer) | 1m/5m candidates. Short-horizon inputs (`ret_1`, `ret_4`, `tick_count_z_48`, `bb_z_20`, session distances) differ. This is the "40-55 % differ materially" finding. | yes: `shadow_scoring.note_minutes` / `with_tail` |
| RC2 | The snapshot preferred the broker-M1 reconcile feed (`bars_1m_broker`) over the release minutes before the account's live cut-over. It also used that feed where the live feed has no minute, for example vantage's DST-gap hour, which the engine's bar table closes. The engine never holds those minutes. The snapshot also cut the legacy live key at the first locked boot; the engine reads that key with no bound. | snapshot | Every candidate: h1/h4/d1 context columns (`d1_slope_ema20` on 374 of 374). On vantage it also hits the decision frame (about 110 columns). | yes: `feature_snapshots.engine_read` |
| RC3 | A quarantined minute is dropped from every feed by timestamp (`account_bars.minute_versions`). That includes the honest corrected copy. The 2026-10-25 22:02 to 10-26 07:22 UTC span on the icm broker key (561 minutes, `tz_mislabel_athens_vs_ny7_2026_10_26`) is held by the engine and dropped by the snapshot. | snapshot (fail-safe direction) | icm accounts' context columns only (about 30 columns at about 1e-4 relative), until the span leaves the 90,000-minute window around 2026-01-26. | no: follow-up (below) |

## Evidence

- **Join and column counts.** The join is `exploration_model_scores` to `exploration_feature_snapshots`
  (status ok) to `exploration_feature_vectors`, 2026-11-30 to 12-07. It returned 447 primary score rows; 374 have
  both vectors stored and 0 have equal shas. Of the 240 columns, 207 differ at least once. 32 columns differ on all
  374 rows, all of them `h1_`, `h4_` or `d1_`.
- **Reconstructions on the brain.** Read-only, run as the goldbot user against the store and aux.db (`mode=ro`).
  Columns differing from the stored engine vector:

  | candidate | nightly rule | engine rule (release before cut-over, own + legacy live, tail 90,000) | engine rule, last minute dropped |
  |---|---|---|---|
  | icm-probe RBR15 15m 12-03 05:00 | 32 | **0** | 105 |
  | vantage-demo RBR15 15m 12-04 11:30 | 118 | **0** | 91 |
  | icm-probe Z3D 5m 12-04 14:35 | 127 | 95 | **0** |
  | vantage-demo Z3D 5m 12-02 13:35 | 166 | 116 | **1** |

- **The 20 sampled mismatches.** Samples were drawn with seed 7. On every row: the decision is the bar close;
  the snapshot's `available_utc_max` equals the decision; the score was written 13.7-23.1 s after the decision; the
  nightly rebuild differs from the stored snapshot on 0 columns.

  | account | arm | tf | decisions (UTC) | pit / nominal | engine vs snapshot (columns) |
  |---|---|---|---|---|---|
  | icm-probe | RBR15 | 15m | 12-01 17:00, 12-03 00:00, 12-03 05:00, 12-04 08:45, 12-04 12:30 | nominal / 7 | 32-33 (context only) |
  | icm-probe | Z3D, S1A | 5m | 12-01 11:10, 12-01 13:40, 12-01 15:55, 12-02 13:20, 12-03 14:35, 12-03 19:30, 12-04 14:35 | nominal / 7 | 33-142 |
  | vantage-demo | RBR15 | 15m | 12-04 11:30, 12-04 13:45 | nominal / 107-108 | 118 |
  | vantage-demo | Z3D, S1A | 5m | 12-02 11:25, 12-02 13:35, 12-03 11:45, 12-04 12:50, 12-04 13:50, 12-04 14:35 | nominal / 107-110 | 106-166 |

  The last-minute versions on both sides (icm-probe 12-04 14:34 and vantage 12-02 13:34):
  - The live copy (rank 0) has `visible_at` equal to its close and was written 1.0-9.4 s later.
  - The broker-M1 copy (rank 1) was written at 23:20 the same day, with bit-equal prices.
  - The engine vector lacked this minute on 5m (RC1). The snapshot read the live copy.
- **The new rule, checked on 40 random joined candidates.** The new snapshot rule was run on the brain against the
  stored engine vectors. For 1m/5m candidates the last minute was dropped, because RC1 is not deployed yet.
  - vantage 15m: 5 of 5 exact.
  - vantage 5m: 5 of 8 exact. The other 3 are candidates where the engine did hold the last minute (RC1 is
    intermittent), so dropping it was the wrong emulation for them.
  - icm-probe: 0 of 27 exact. Every remaining difference is RC3's 30-33 context columns.

## Impact

- **Gating.** sr-v2 gates 15m+ arms on demo. Its 40 inputs include 3 daily-context columns, so every gated decision
  read slightly different `d1_*` values. On vantage the decision-frame inputs also differed (RC2). 1m/5m arms are
  never gated (trading-safety F3 of #463), so RC1 affected logged scores only, together with `model_watch`'s forward
  read of those scores.
- **Training.** Training used snapshots that were point-in-time correct but read through a different rule.
  Snapshots are write-once, so the old rows stay as they were. New rows follow the engine rule. Old and new rows
  differ only in context columns (about 1e-3 relative) and, on vantage, in the DST-gap hour.

## What changed

- `goldbot/engine/exploration.py` and `goldbot/engine/shadow_scoring.py`: `_minutes` hands the unbuilt minutes to
  the scorer (`note_minutes`, at most 4 decided minutes are kept). The worker joins them to the pinned frame
  (`with_tail`), never on the tick.
- `goldbot/research/feature_snapshots.py`: the snapshot reads through `engine_read` (cut-over from `live_cutover`)
  and the legacy key with no bound. Certification (`certified_written`) still sees every version, so `pit` and
  `nominal_minutes` work as before.
- `goldbot/ops/checks/feature_parity.py`: a new health row `parity:<model_version>` per served model. It joins
  7 days of scores to snapshots on the model's own inputs at 1e-6 relative tolerance. It WARNs below 99 %, names the
  5 worst columns and the full-vector match count, never FAILs, and reads at most hourly.

## Open: RC3 (owner data-engineer, due 2026-12-11)

`minute_versions` drops every version of a quarantined timestamp. Recommended fix: make the quarantine
version-precise, so that a quarantined row removes only the stored version it names (same `ts_utc`, its
`visible_at`). An honest later copy, written with `visible_at` equal to its write time, then stays readable from
that write time. The rule is shared with the arm read (`arm_integrity`), so it needs quant sign-off.

Without the fix, `parity:` on icm models stays WARN at 1e-6 until about 2026-01-26. The differences are about 1e-4
relative on `d1_*`/`h4_*` and are not material, but the row reports them honestly rather than hiding them behind a
looser tolerance.
