---
number: 284
rank: 103
title: sr-v4 offline scorer for fail-closed candidates (before H-child or any learning version serves)
stage: Learning and retraining · BUILD
size: M
status: done
---
- **284. sr-v4 offline scorer for fail-closed candidates (before H-child or any learning version serves).** Value:
  the card's evidence rule (prereg-2026-11-29-sr-v4 §6 R5 (i)) scores v0 on every forward candidate, including those
  where the live gate failed closed. Today the H-v0 harm watch (goldbot/research/sr_v4_harm.py, `run(offline=...)`)
  has the hook but no scorer. A fail-closed candidate without a recorded ĝ and cost_x in `sr_v4_gate_decisions` is
  counted as no-vector and never imputed, so a high fail-closed share thins the watch and may bias it, because missing
  vectors cluster in fast markets. Health `sr_v4_harm` WARNs above 10 % no-vector over 20 session days.
  Acceptance:
  - An `offline(candidate) -> (keep, recomputed)` callable for `sr_v4_harm.run`. It builds the decision-time vector
    from the nightly feature snapshot (`feature_snapshots.decision_features`, point in time on `available_utc`), then
    computes ĝ with v0's `LogitModel` margin. Parity with the trainer's OOF margin must be ≤ 1e-12 on stored vectors.
  - cost(x) from the recorded cost inputs where they exist: the slip row, DTB3 by `asof_join` on
    `available_utc <= decision`, and v0's night_share from `sr_v4_serving_params`. Otherwise recompute with
    `sr_v4.live_cost_x` and the inputs as of the decision; never a later value, never a default.
  - Every offline row is flagged `recomputed`, and the harm watch reports the count per day.
  - Wired into the daily `sr_v4_harm` job. No vector at all stays counted as no-vector, never imputed.
  - Tests: a fail-closed candidate with a snapshot is scored and flagged; one without a snapshot stays no-vector;
    nothing decided after the snapshot is read (lookahead test); keep at m = 0 refuses and at m = +eps keeps.
  - Required before H-child or any sr-v4 learning version serves (prereg rev 9 item 9). Reviews: quant, code.
  Depends on: sr-v4 Phase B gate (feat/sr-v4-phase-b-gate) and harm watch (feat/sr-v4-harm-watch).
  Done 2026-11-30 on feat/sr-v4-phase-b-gate (code review M2): `sr_v4_harm.OfflineScorer` (KeepOf ->
  (keep, recomputed, missing)), wired in jobs `sr_v4_harm`. The vector is exploration_obs.features when stored, else the
  nightly snapshot with pit 'written' only (the engine does not store live vectors on the candidate row). Cost inputs
  are read through the gate's own readers at the decision; a missing input counts `n_no_cost` (never imputed). Health
  `sr_v4_harm` reports the n_stale / n_recomputed / n_no_cost / n_no_vector shares and WARNs above 10 % unscored.
