# Train/serve feature parity after the RC1/RC2 deploy: RC3 root cause (2026-12-08)

Owner: data-engineer. Findings: ENG-FEATURE-PARITY (high, due 2026-12-14) and PARITY-RC3-QUARANTINE (due 2026-12-11).
Follows docs/data/feature-parity-2026-12-07.md and ADR 0120. RC1 (scorer tail) and RC2 (snapshot read rule,
`engine_read-1`) were deployed to the brain on 2026-12-08 at 15:30 UTC.

## Verdict

- **After the deploy, one cause is left: RC3, on icm only.** Measured read-only on the brain, on every candidate
  scored from 2026-12-08 15:31 to 21:55 UTC: 65 score rows, 50 candidates, 13 served models. The snapshot was built
  in memory with the deployed rule. The nightly snapshot of these candidates is not written until tonight's 23:10 UTC
  job.

  | served model | inputs match (deployed rule) | with the RC3 fix: inputs | with the RC3 fix: all columns |
  |---|---|---|---|
  | sr-v2-icm-20261204T2100-RBR15 | 0 / 9 | 9 / 9 | 9 / 9 |
  | sr-v2-icm-20261204T2100-Z3D | 0 / 6 | 6 / 6 | 6 / 6 |
  | sr-v4-v0-icm-RBR15 | 0 / 9 | 9 / 9 | 9 / 9 |
  | sr-v4-v0-icm-S1A | 0 / 1 | 1 / 1 | 1 / 1 |
  | sr-v4-v0-icm-S1B | 0 / 1 | 1 / 1 | 1 / 1 |
  | sr-v4-v0-icm-Z2P | 0 / 3 | 3 / 3 | 3 / 3 |
  | sr-v4-v0-icm-Z3D | 0 / 6 | 6 / 6 | 6 / 6 |
  | sr-v4-v0-icm-Z9D | 0 / 6 | 6 / 6 | 6 / 6 |
  | sr-v4-v0-vantage-RBR15 | 10 / 10 | 10 / 10 | 10 / 10 |
  | sr-v4-v0-vantage-S1A | 1 / 1 | 1 / 1 | 1 / 1 |
  | sr-v4-v0-vantage-S1B | 1 / 1 | 1 / 1 | 1 / 1 |
  | sr-v4-v0-vantage-Z3D | 6 / 6 | 6 / 6 | 6 / 6 |
  | sr-v4-v0-vantage-Z9D | 6 / 6 | 6 / 6 | 6 / 6 |
  | **total** | **29 / 65 (44.6 %)** | **65 / 65 (100 %)** | **65 / 65 (100 %)** |

  The other 6 served models (sr-v2-icm-20261120T2100-RBR15; icm and vantage Z10D and Z5P; vantage Z2P) scored
  nothing after the deploy.
- **The health row's 0.0 % is mostly history.** `parity:*` joins 7 days of scores to nightly snapshots. Before
  tonight's job, every joined row predates the deploy (the newest snapshot is for a 2026-12-07 20:00 UTC decision).
  The worst columns it names come from RC1 and RC2 rows: `atr_ratio_14_100`, `em_yz_*_cost`, `tick_count_z_48`,
  `spread_atr`, `dist_ema50_atr`, `dist_vwap48_atr` and `sess_low_dist_atr`. None of them differs on any
  post-deploy candidate, for any account, on any column.
- **No leak was found or introduced.** Every join stays `asof_join` on `available_utc`. The fix lets the snapshot read
  one more stored version: a correction, from its own write time. It never reads a version before its write time,
  and it never back-fills a quarantined minute from another feed.

## Per column

### d1_slope_ema20 (every icm model; every other icm d1_* column on all-column parity)

- **Cause: RC3.** On the icm broker's legacy live key, `minute_versions` drops all 561 minutes of the 2026-10-25
  22:02 to 10-26 07:22 UTC span by timestamp. Those minutes are in `bars_quarantine`: 501 mislabelled originals
  (`tz_mislabel_athens_vs_ny7_2026_10_26`) and 561 corrections that were first written with a backdated
  `visible_at` (`corrected_row_backdated_visible_at`). An honest re-stamped correction of each minute is still in
  `bars_1m_live`, with `visible_at = available_utc = 2026-10-26 15:07:59.45 UTC`. The engine reads that copy at
  warm start. The snapshot dropped it, so the snapshot's 90,000-minute window started 561 minutes earlier than the
  engine's.
- **Why only the d1 columns, and why about 1e-3.** 90,000 minutes is about 62 feature days. A d1 EMA or ATR built on
  62 bars still carries part of its seed: about 0.2 % for EMA20 and about 8 % for EMA50. So any shift of the window
  start moves the d1 columns. h4 and faster columns are converged and do not move. Observed: served 0.114420 against
  snapshot 0.114524 (9e-4 relative). Among the models' inputs, `d1_slope_ema20` is the only d1 column, which is why
  it is the only input that differs. d1_slope_ema20 needs 92 daily bars by registry.COLUMN_LOOKBACKS (ADR 0104 §4);
  the engine holds ~62, so the column is window-dependent on every path (engine, snapshot, history replay). Tracked as
  D1-CONTEXT-SEED.
- **Ruled out, with evidence.**
  - *A daily-bar boundary, a different resample, or server_tz NY+7 against the UTC day.* The d1 bar is the COMEX
    feature day (`resample_bars` 1d: 13:30 America/New_York, which is 18:30 UTC in winter). Its timezone is explicit
    and the boundary moves with DST. The engine and the snapshot use the same code. Both sides jump at the same
    decision: 12-07 between 18:20 and 18:45 UTC (-0.0525 to 0.1145) and 12-08 at 19:40 (0.1144 to 0.2346).
  - *An unfinished day.* Only closed d1 bars are merged: `visible_at <= decision`. The small drift within a day
    (d1_atr14 moved from 94.33 to 94.05 over six hours on 12-07) is the window start sliding, on both sides.
  - *A different as-of rule.* With the quarantine ignored, all 23 icm-probe vectors match the snapshot on every
    column (0 of 23 differ, against 23 of 23 with the quarantine applied). Vantage, which has no quarantined minute
    in its window, matches 21 of 21 either way.
- **Fix (this branch, data layer only).** `account_bars.minute_versions(..., quarantine="version")` is used by the
  snapshot (`feature_snapshots.snapshot_pending`). New `account_bars.quarantined_versions` gives each quarantined
  minute its quarantined versions, keyed by `(visible_at, available_utc)` and by the feed they came from
  (`from_table`).
  - At a quarantined minute, a feed keeps its own versions that no quarantine row names, and only if every
    quarantine row of that minute came from this same feed. The honest correction is therefore read from its write
    time, as the engine holds it.
  - A quarantine row with no `from_table`, or a minute quarantined from two feeds, keeps the whole minute out (as
    before).
  - Another feed's copy of a quarantined minute is still never read. This keeps the quant's 2026-10-27 rule: the
    terminal M1 replays the spike.
  - A quarantined version still in its table after a crash in the middle of `move_rows` is still dropped: it has
    the same stamps as its quarantine copy.
  - The default (`"minute"`) is unchanged for every other caller: the arm read (`arm_integrity`), the snapshot audit,
    the sr-v4 harm scorer and `account_bars_1m` labels.
  - `READ_RULE` becomes `engine_read-2`.
  - Review conditions applied (quant C1, code review LOW): at a quarantined minute only a version in the correction
    form (available_utc stamped, visible_at >= available_utc) is read, so an unstamped or live-built unnamed version
    never is. The live table's two keys are two feeds: a quarantine row on the legacy key (source icm) never releases
    a copy on the account's own key (source icm-probe) that no quarantine row judged. Tests
    `test_an_unstamped_or_live_built_version_of_a_quarantined_minute_is_read_by_no_snapshot` and
    `test_a_quarantine_on_the_legacy_live_key_never_releases_an_own_key_copy_no_quarantine_row_judged`.
- **What the rule admits beyond the minute rule (quant C2, brain, read-only, full store, as of 2026-12-08 22:53 UTC,
  every configured account, broker feeds, legacy key unbound as the snapshot reads).** Exactly the 561 expected rows,
  and nothing else. All are on the icm broker's legacy live key (rank 0, `legacy`), span 2026-10-25 22:02 to 10-26
  07:22 UTC, with visible_at = available_utc = 2026-10-26 15:07:59.451118 UTC. The four icm accounts that read that
  key (icm-demo, icm-probe, icm-depth, icm-live) each see the same 561 (2,244 account-reads of one set of rows).
  vantage-demo admits 0; the vantage-247, vantage-live-obs and vantage-live keys hold no minutes. The rule removes no
  row the minute rule keeps (0 on every account). No new finding. The release feed (rank 3) was left out of the
  count: the quarantine rows are read for the broker and account sources only, so no rank-3 row can be released.
- **Leak risk: none added.** A correction counts only from `max(visible_at, available_utc)`, which is its write time.
  It is never earlier, so no decision before 2026-10-26 15:07:59 UTC can read it. Snapshots are write-once:
  `engine_read-1` rows keep their values, and a fit can filter on `read_rule`.
- **Tests.** In `tests/test_feature_snapshots_pit.py`:
  - `test_an_honest_correction_of_a_quarantined_minute_is_read_once_written_as_the_engine_holds_it` (with a power
    check against the old rule);
  - `test_a_quarantined_minute_is_never_back_filled_from_another_feed_and_the_arm_read_keeps_the_minute_rule`;
  - `test_a_quarantined_version_still_in_its_table_after_a_crash_is_read_by_no_snapshot`;
  - the existing `test_a_quarantined_minute_is_read_by_no_snapshot` (no `from_table`) still passes.

### atr_ratio_14_100 (vantage), em_yz_*_cost, tick_count_z_48, spread_atr, dist_ema50_atr, dist_vwap48_atr, sess_low_dist_atr

- **Cause: RC1 and RC2, pre-deploy rows only.** After the deploy, 0 of 21 vantage vectors and 0 of 23 icm vectors
  differ on any of these, whether or not the fix is applied. They stay in the 7-day `parity:*` reason until the
  pre-deploy rows leave the window, around 2026-12-15.
- **Fix:** already deployed (#617). Nothing more to do.

## Health row

`parity:<model_version>` now also gives the newest day's own share when the window spans more than one day:
`newest day <date>: a of b (x%)`. The status still follows the 7-day window, so a regression cannot hide behind one
good day. This is the daily figure the ENG-FEATURE-PARITY pass reads
(`tests/test_feature_parity_health.py::test_the_row_reports_the_newest_days_share_*`).

## What remains

1. **Deploy timing decides the first passing day.** Tonight's `nightly_costs` job (23:10 UTC) snapshots the
   2026-12-08 post-deploy candidates with the deployed `engine_read-1` rule. Those icm rows will read 0 % on
   `d1_slope_ema20` and are write-once. The first day that can pass is the first full trading day whose snapshots
   are written after this branch is deployed. A deploy restarts the engines, so that day also includes the restart
   the pass needs.
2. **RC4 and F5 (ADR 0120) stay open.** Neither appeared in the 65 post-deploy rows. The d1 seed sensitivity above
   makes them visible on `d1_*` whenever they happen: one back-filled hole, or a rebased cut-over, inside 62 days
   moves those columns by about 1e-3.
3. **The engine's other face is unchanged (trading-safety).** The engine ignores `bars_quarantine`. If `move_rows`
   crashes between the quarantine copy and the table rewrite, a warm start reads the quarantined version. No
   engine code was changed here.
   Closed 2026-12-31 (ENGINE-QUARANTINE-WARMSTART): the engine's history reads leave out the copies the quarantine names.
4. **`engine_read-1` rows on icm** differ from the engine by about 1e-3 on d1 columns for decisions up to about
   2027-01-26. SNAPSHOT-PRE-RULE-ROWS (12-12) should apply the same 1e-3 admission test to them.
