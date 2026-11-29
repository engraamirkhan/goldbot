---
number: 277
rank: 100
title: Live-feed-only re-snapshot of pre-2026-11-15 self-retrain candidates (pre-registered audit)
stage: 'Data (self-retrain admission)'
size: M
status: 'proposed: owner data-engineer + quant-reviewer; card 2026-12-02, audit 2026-12-03'
---
- **277. Live-feed-only re-snapshot of pre-2026-11-15 self-retrain candidates (pre-registered audit).** Value: most of the self-retrain's r2 labels (about 7,900 of 9,870 at the 11-27 cutoff, census `scripts/research/self_retrain_coverage.py`) were decided before `NOMINAL_FROM`. They are inadmissible because their nominal snapshots read broker-M1 back-fills written after the decision (audit of 2026-11-25 failed: S upper bound 21 % icm, 64 % vantage; ADR 0112). A snapshot rebuilt only from the live feed (rank 0, what the engine itself wrote), with every back-filled minute left out, is a new view and not a looser threshold. The amendment allows this under a new pre-registration. Acceptance: a pre-registration (committed before any number is read) fixes a statistic S' = the share of snapshots on the stamped days 2026-11-14..2026-11-27 whose live-only view differs materially from the PIT view, with the 0.05 sd rule and a Wilson 95 % upper bound <= 5 % per broker. `feature_snapshots` gains a `view = live_only` snapshot kind, append-only and with its own feature_version, never overwriting the nominal row. A broker that passes moves its `nominal_early_brokers` in a new spec version, and the funnel's `pre_nominal_from` for that broker falls by the admitted count. A test seeds a back-filled minute written after the decision and shows the live-only snapshot never reads it.
