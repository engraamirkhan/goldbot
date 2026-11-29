---
number: 279
rank: 100
title: Sufficiency contract covers the self-retrain live-label and history-replay cells
stage: 'Data (sufficiency contract)'
size: S
status: 'proposed: owner data-engineer; 2026-12-03'
---
- **279. Sufficiency contract covers the self-retrain live-label and history-replay cells.** Value: `config/data/sufficiency.yaml` and `research/data_sufficiency.py` certify only the sr-v3 history units (gold, fx10, metals, index). The two model cells that train every week have no row, so health cannot say SHORT for them: the self-retrain per-arm filter on live r2 labels, and the multi-timeframe history replay (15m/1h/2h/4h/1d/1w). Acceptance: a `units.gold_live` entry per pre-named arm (learn = admitted strategy rows from the last run's detail `counts`; requirement 430 n_eff x inputs) and a `units.gold_history_replay` entry per timeframe (Stage-0 counts from item 278). Every SHORT cell names its gap, its plan (items 277 and 278) and a date. docs/data/sufficiency.md is re-rendered. A test shows a cell with no count reads NOT STARTED, never SUFFICIENT.
