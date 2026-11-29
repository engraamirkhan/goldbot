# 0112: Self-retrain label coverage is judged on admissible labels; the point-in-time floor stays

Status: proposed (data-engineer, 2026-11-29; quant-reviewer to sign)

## Context
The run of 2026-11-24 trained on 812 of 9,289 r2 labels (8.7 %); health WARNs below 50 %. The run's funnel put
every label without an admitted snapshot under `no_snapshot`, so it could not tell two different things apart:

- labels decided before the spec's `NOMINAL_FROM` (2026-11-15). Minute write stamps began on 2026-11-13, so no
  snapshot of these decisions can be proven point in time. The pre-registered minute-revision audit of 2026-11-25
  (prereg amendment, section 6) failed for both brokers: 21 % (icm) and 64 % (vantage) of nominal snapshots, upper
  95 % bound, differ materially from what the engine could have read. Admitting them would train on features the
  engine never saw. The amendment forbids re-running the audit with a looser threshold;
- labels whose snapshot is missing (nightly backlog) or failed (`insufficient_bars`, `error`). These are plumbing
  losses that code can fix.

Measured on 2026-11-25 (amendment table), most of the gap is the first kind. With the cutoff of 2026-11-27, about
1,770 of about 9,870 labels are usable, and nearly all of the rest were decided before 2026-11-15. No leak-free change
to admission can bring the raw share to 50 % before the 2026-11-29 run.

## Decision
1. The funnel (`self_retrain.load_rows`, every run's detail and per-timeframe cells) splits the labels with no
   admitted snapshot into `pre_nominal_from`, `no_snapshot` and `snapshot_failed`. It also records `admissible` =
   labels - capped_day - open_horizon - pre_nominal_from. Each label sits in exactly one bucket.
2. Health's label-use WARN (MIN_LABEL_USE 50 %) is judged per broker (one broker never masks another), on that
   broker's admissible labels whenever its run recorded them. A broker with labels but 0 admissible WARNs
   ("0 admissible labels of N"). Every reason, OK or WARN, prints each broker's raw share, its `pre_nominal_from`
   count and its strategy-row use apart from control rows (`strategy_admissible`, `strategy_with_features`), so the
   excluded stock is never hidden. A run recorded before this change is judged on all its labels, as before.
3. The floor itself does not change. Admission is not loosened.
4. `scripts/research/self_retrain_coverage.py` gives the per-label census (account, role, timeframe, week, strategy
   arm). It reads a copy of aux.db taken through the backup API from a read-only connection. It reads counts only,
   never a label value.

## Consequences
- The WARN now fires only for a loss that can be fixed (backlog, failed snapshots, audit exclusions), so it no
  longer stays on for months at about 18 %.
- The binding limit on the per-arm filter is not label coverage. Per-arm strategy rows are 274 in total on
  2026-11-27 (RB15 146). The sufficiency contract asks for 430 n_eff per input, which is 17,200 for 40 inputs.
  Even with full coverage, sr-v2 stays far below that. The free routes are tracked as backlog items, each with an
  owner and a date:
  - item 277: a separately pre-registered live-feed-only re-snapshot of the pre-floor decisions. It is the engine's
    information set, a new estimand, not a looser threshold. It needs both R' (Wilson 95 % upper bound <= 0.5 %)
    and S' (<= 5 %) per broker. Admission is per candidate: every minute in the window is rank 0, with no catch-up
    burst. The sample includes engine-restart days. The pre-registration has a new seed, a sample disjoint from
    11-25 and 0 K, under spec sr-v3.1;
  - item 278: history-replay training rows for the pre-named arms (Dukascopy, already built in
    `research/history_replay.py`). Conditions:
    - the learn window 2010-17 only, asserted on the decision and the horizon end; confirm, test_old and the
      holdout stay sealed;
    - an r2 relabel with full costs, tagged by `cost_model_version`;
    - Dukascopy-vs-broker feature parity, with a failing column dropped or refused through `serve_ready`;
    - a truncation test at 15m-1w;
    - cross-fitted calibration, with only live forward rows as evidence;
    - each per-arm fit is a registry trial;
  - the live-label and history-replay cells in `config/data/sufficiency.yaml`.
- What would change this decision: a pre-registered audit that passes for a view of the old decisions. That would
  move `NOMINAL_FROM` earlier for that broker, and the funnel and health would read it with no code change.
