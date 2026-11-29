---
number: 278
rank: 100
title: Self-retrain per-arm training rows from history replay (pre-named arms, Dukascopy, PIT)
stage: 'Data + research (self-retrain sufficiency)'
size: M
status: 'proposed: owner data-engineer (rows) + research-director (sr-v4 card); rows 2026-12-04, card 2026-12-06'
---
- **278. Self-retrain per-arm training rows from history replay (pre-named arms, Dukascopy, PIT).** Value: the per-arm filter (sr-v2: 40 inputs, MIN_TRAIN 100) had 274 live strategy rows in total at the 11-27 cutoff (RB15 146, RBR15 28, RB1H 20, Z3D 19, the rest fewer than 20; vantage 0). The sufficiency standard (430 n_eff per input) asks 17,200 for 40 inputs, so better label coverage alone can never make the cell sufficient. `research/history_replay.py` already replays each pre-named arm on Dukascopy 1m with `decision_features` (as-of `available_utc` = nominal close, the stored-bar convention) and the W2 bps label. Acceptance: an outcome-blind Stage-0 count per pre-named arm x timeframe for the learn window 2010-2017 (holdout cut and asserted), recorded in `config/data/sufficiency.yaml`. The history rows are training rows only, tagged `source = history` with their own feature_version. The live forward rows stay the only OOS rows. A spec sr-v4 card (quant-signed) states the input count the n_eff carries. A leakage test seeds a history decision whose latest minute is after the decision and shows it raising.
