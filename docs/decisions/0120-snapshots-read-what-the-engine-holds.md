# 0120: Training snapshots read what the engine holds

Status: proposed (data-engineer, 2026-12-07; quant-reviewer sign-off required)

## Context
The self-retrain models train on the nightly point-in-time snapshots (`research/feature_snapshots.py`) and are served
the engine's decision-time vector (`engine/shadow_scoring.py`). Over 7 days, 0 of 374 joined candidates had equal
vectors (G7 red-team 2026-12-07; docs/data/feature-parity-2026-12-07.md).

The snapshot was point-in-time correct, with no leak. It resolved each minute from the best feed known at the
decision. That includes the broker-M1 reconcile, which the engine never reads: it is used before the live cut-over,
in live holes and in the hour vantage's bar table closes. The snapshot also cut the legacy live key at the first
locked boot, while the engine reads that key with no bound. The model therefore learned one distribution and was
served another.

Options considered:

- **(A)** The engine reads the broker-M1 feed too. That changes the inputs of every live agent and the warm start:
  a trading-safety change, for data that is about 1e-3 relative better.
- **(B)** The snapshot reads only what the engine can hold.
- **(C)** Train on engine-logged vectors ("log and wait"). The engine builds vectors only for arms with a served
  model, so a new arm's first model would have nothing to train on.

## Decision
(B). A snapshot reads:

- the release minutes before the account's first live minute;
- the live minutes, from the own key and the legacy key with no bound, as `engine/history.py` reads them;
- a broker-feed copy only of a minute the live feed holds. This covers a live minute revised after the decision,
  where the version the engine read is gone.

The write-time rule, quarantine and certification are unchanged.

Parity is measured every day per served model: health `parity:<model_version>`, on the model's own inputs, WARN
below 99 % at 1e-6 relative. The rule is reviewed if (C) becomes feasible, meaning engine vectors exist for every
gold candidate.

## Consequences
- **Old rows stay as they were.** Snapshots are write-once and keep the old rule. New rows differ from old ones only
  in the minutes listed above: context columns at about 1e-3 relative, plus vantage's DST-gap hour. A fit spanning
  the change mixes the two, so the quant-reviewer decides whether a refit window starts at the deploy. Each row
  records the rule that built it (`exploration_feature_snapshots.read_rule`, aux migration 54: `engine_read-1` on
  new rows, NULL on rows written before), so a fit filters on that fact (`read_snapshots(read_rule=...)`), not on a
  deploy date.
- **One source of truth, held by a test.** The snapshot read and the engine's warm-start read
  (`engine/history.py` `_store_reader`) are two implementations of one rule.
  `tests/test_feature_snapshots_pit.py::test_the_snapshot_reader_and_the_engines_store_reader_resolve_the_same_minute_versions`
  runs both on one store (release, legacy key overlapping the own key, a live hole, the broker-M1 reconcile) and
  requires the same minutes, version for version. A change to either rule that the other does not follow fails it.
- **The legacy key is read with no bound, for snapshots only.** The arm read's writer proof (ADR 0091 Q4) keeps its
  bound.
- **One known residual (RC3).** Quarantine by timestamp drops an honest corrected copy that the engine holds. It
  affects icm context columns until about 2026-01-26 and is open with the data-engineer.
- **Residual RC4: a live hole back-filled after the decision.** The snapshot is rebuilt nightly from the whole store,
  and `engine_read` lets a broker-feed copy stand in for any minute the live feed holds now. A live minute written
  after the decision (a hole the engine back-filled later) therefore lets the reconcile's copy, written before the
  decision, be read at the decision, where the engine held no minute. It cannot be told apart from the intended case
  (a live minute revised after the decision, whose earlier version is gone) without the overwritten version, so it
  stays: about 1e-3 relative on the context columns, only for decisions next to a back-filled hole.
  `test_snapshot_on_store_truncated_at_decision_equals_full_store` pins it: a snapshot on the store as it stood at
  the decision equals the full-store one, except in this case, where the difference is exactly the hole's minutes.
- **Residual F5: the cut-over comes from the read window.** The snapshot's cut-over is the first live minute in the
  minutes it read (the earliest pending decision less 100 days), not the engine's own: the engine also applies a
  rebased cut-over saved in aux.db (`history_cutover`, only ever moving back) and its window is about 94 calendar
  days. The two agree whenever the account's live minutes start inside both windows. They can differ for an
  account whose cut-over was rebased (vantage-demo), where the snapshot reads the release for a span the engine
  filled from the broker's bars. There is no trivial fix: reading `history_cutover` would make the nightly job
  depend on engine state it does not own today. Parity health (`parity:<model_version>`) shows it if it matters.

## Amendment 2026-12-08: RC3 closed in the snapshot read (`engine_read-2`)
The quarantine is version-precise for the snapshot only (`account_bars.minute_versions(quarantine="version")`). A
quarantined minute loses the stored versions a quarantine row names (minute, `visible_at`, `available_utc`, feed
`from_table`), and nothing else: an honest correction written to the same feed afterwards is read from its write time,
as the engine holds it. Only a version in the correction form (available_utc stamped, visible_at >= available_utc) is read at a quarantined minute. The live table's two keys (own, legacy) are two feeds: a quarantine row on one never releases a copy on the other. Another feed's copy is still never read (no back-fill of a quarantined spike), and a row
without `from_table` still removes the whole minute. Every other caller (arm read, audits, labels) keeps the minute
rule. Brain, 2026-12-08 15:31-21:55 UTC: 65 of 65 post-deploy score rows match on every column under it, against 29
of 65 under `engine_read-1` (all 36 misses icm `d1_slope_ema20`). Evidence: docs/data/feature-parity-rc3.md. Quant
sign-off is still required (the rule is a read rule of training data).
