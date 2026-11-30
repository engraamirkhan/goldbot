- 2026-11-30 sr-v4 prereg rev 6 (0 K text amendment, ADR 0114; clears the evaluator's booking blocker):
  `docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md`. Z1P dropped at 0 K (vol-match rel_diff 0.2575 >
  0.25, `history-replay/volmatch-2026-11-29.json`, quant ruling 1 on #542); **K 8** (Z2P, Z9D, Z10D, Z5P, Z3D, S1B,
  S1A, RBR15), e-BH/Holm family 8; RBR15 rule per quant ruling 2 (k computed, ATR stop not scaled, dollar band edges
  and costs × k, gated at 0.25, passes 0.0535); 4h excluded (90,000-min engine memory < 480-bar tsmom horizon, parity
  0/39); process deviation recorded (rows built before K; no label statistic computed); fit inputs of record: rows
  sha f025cff1..., feature version f-2c6ea5635b, tiers r11-v2.1, the three history-replay records. `--live-costs`
  is built after K is booked. Next: evaluator books K 8, then the fit.
