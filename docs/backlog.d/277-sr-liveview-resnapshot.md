---
number: 277
rank: 100
title: Live-feed-only re-snapshot of pre-2026-11-15 self-retrain candidates (pre-registered audit)
stage: 'Data (self-retrain admission)'
size: M
status: 'proposed: owner data-engineer + quant-reviewer; card 2026-12-02, audit 2026-12-03'
---
- **277. Live-feed-only re-snapshot of pre-2026-11-15 self-retrain candidates (pre-registered audit).** Value: most of the self-retrain's r2 labels were decided before `NOMINAL_FROM`: about 7,900 of 9,870 at the 11-27 cutoff (census `scripts/research/self_retrain_coverage.py`). They are inadmissible because their nominal snapshots read broker-M1 back-fills written after the decision. The audit of 2026-11-25 failed: S upper bound 21 % for icm and 64 % for vantage, and vantage's R upper bound was 4.6 % (ADR 0112). A snapshot rebuilt only from the live feed (rank 0, what the engine itself wrote) is the engine's own information set. It is a different estimand, not a looser threshold.

  **Acceptance (quant C4 on #533):**
  - **(a) R and S together.** R' = the share of rank-0 minutes in the audit window that were written more than `LIVE_WRITE_GRACE` after their close; Wilson 95 % upper bound <= 0.5 % per broker. S' = the share of sampled snapshots whose live-only view differs materially (0.05 sd rule, or NaN in one view only) from the PIT view; Wilson 95 % upper bound <= 5 % per broker. A broker passes only when both hold. Fewer than 2,000 minutes or 30 snapshots reads insufficient, which is a fail.
  - **(b) Admission is per candidate.** Every minute in the candidate's ENGINE_MINUTES window is rank 0. No rank-0 gap-fill or catch-up burst falls inside that window; a burst is an engine-restart log entry, or more than N minutes written in one batch, with N fixed in the card. The audit sample is stratified so it includes the stamped days that contain an engine restart.
  - **(c) A new pre-registration**, committed before any number is read. It states the estimand: the live-only view is the engine's information set, not a looser threshold. It sets a new frozen seed, uses a sample disjoint from the 2026-11-25 sample (stamped days 2026-11-14..2026-11-27 not used then), reads no label or outcome (0 K), and names a new spec version (sr-v3.1).
  - **Code.** `feature_snapshots` gains a `view = live_only` snapshot kind. It is append-only, carries its own feature_version, and never overwrites the nominal row. A broker that passes enters `nominal_early_brokers` of sr-v3.1 only, and the funnel's `pre_nominal_from` for that broker falls by the admitted count.
  - **Tests.** A back-filled minute written after the decision is never read by the live-only snapshot. A catch-up burst inside the window excludes the candidate.
