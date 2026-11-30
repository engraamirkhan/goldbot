---
number: 278
rank: 100
title: Self-retrain per-arm training rows from history replay (pre-named arms, Dukascopy, PIT)
stage: 'Data + research (self-retrain sufficiency)'
size: M
status: 'proposed: owner data-engineer (rows) + research-director (sr-v4 card); rows 2026-12-04, card 2026-12-06'
---
- **278. Self-retrain per-arm training rows from history replay (pre-named arms, Dukascopy, PIT).** Value: the per-arm filter (sr-v2: 40 inputs, MIN_TRAIN 100) had 274 live strategy rows in total at the 11-27 cutoff: RB15 146, RBR15 28, RB1H 20, Z3D 19, and the rest fewer than 20 each; vantage had 0. The sufficiency standard (430 n_eff per input) asks for 17,200 rows for 40 inputs, so better label coverage alone can never make this cell sufficient. `research/history_replay.py` already replays each pre-named arm on Dukascopy 1m with `decision_features`: features joined as-of on `available_utc` (= nominal close, the stored-bar convention).

  **Acceptance (quant C5 on #533; each condition also goes into the sr-v4 card):**
  - **Windows.** Training rows come only from the learn window 2010-01-01..2017-12-31, plus 2003-05 only if the W2 card lists it. Code asserts that both the decision AND the label's horizon end fall before 2018-01-01. Never test_old (2006-02..2009), confirm (2018..2025), the holdout (2025-10..2026-09), or 2025-01..2025-09 (reported only). Test: a history row in 2018 or later, or one whose horizon crosses into 2018, raises.
  - **Label parity.** History rows are relabelled with the r2 definition: the same barriers, R units, spread charged once through bid/ask, slippage, commission, and swap for every rollover held through. Cost priors are dated (no measured costs exist for 2010-17), and each row is tagged with its `cost_model_version`. The W2 bps label is never the target.
  - **Feature parity (Dukascopy vs broker).** A per-feature parity report on the same decision bars from 2026-10-01 onward compares the Dukascopy replay with the broker snapshot over the same ENGINE_MINUTES window. It reads features only, no labels. A column that fails is dropped from sr-v4, or promotion is refused through `serve_ready` (item 274).
  - **Point in time.**
    - The latest-minute test: a history decision whose latest minute is after the decision raises.
    - A truncation test: for random history decisions at 15m, 1h, 4h, 1d and 1w, features computed on bars truncated at the decision equal the features from the full store. A higher-timeframe bar is visible only at its open plus its timeframe.
  - **Evidence and calibration.** History rows are training rows only, tagged `source = history` with their own feature_version. Any calibration or kept-share threshold is cross-fitted: either nested inside history by time folds or fitted on live forward folds, never on the rows it scores and never on confirm. Only live forward out-of-sample rows are evidence.
  - **Trials.** Stage-0 outcome-blind counts per pre-named arm x timeframe are 0 K and are recorded in `config/data/sufficiency.yaml` (item 279). Every sr-v4 per-arm fit is a registry trial counted against `research.trial_budget_quarter`, and the deflated Sharpe uses the real K.
