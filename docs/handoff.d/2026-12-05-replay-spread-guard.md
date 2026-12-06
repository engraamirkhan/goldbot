- History replay applies the ADR 0075 spread-plus-commission over stop guard (finding ADR0075-REPLAY-GUARD):
  `goldbot/research/history_replay.py` `spread_over_stop_refused` puts each replayed entry through the RiskGate's own
  `spread_over_stop`, with the limits built by `RiskLimits.from_settings` (threshold `risk.max_spread_stop_frac`) and
  the replay's W2 round trip (RT_BP of the entry) as the cost. Refused entries are not labelled; `label_with_refusals`
  returns them (REFUSAL_COLS, reason `spread_over_stop`), and `scripts/research/model_zoo_history.py` writes them to a
  `.refused.parquet` sidecar next to each label cache file. Cache keys change with the code hash, so labels are rebuilt.
  Red-box arms (min stop $1) see no refusals at any gold price in the window. The replay charges the constant RT_BP
  where live sees the real spread (wider at rollover and news), so it refuses fewer entries than live there and a
  history read stays slightly optimistic, mostly for 1m/5m arms; every Stage L / C / T summary reports `refusals`
  (n_labelled, n_refused, refused_share per arm x year, `refusal_table`). Tests: tests/research/test_history_replay.py
  (live parity grid), tests/research/test_model_zoo.py (sidecar, refusal table).
