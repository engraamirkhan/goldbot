- box-learn-v1 demo take-all engine pieces (R209; prereg-2026-12-15-box-learn-v1.md A4, ADR 0125 round DR), branch
  `focus/dr-box-level-break-1215`, not deployed. New rule `box_level_break` (and its replay-only random-ladder twin
  `box_level_control`, `goldbot/research/arm_rules_box_level.py`): redbox_break's body-close event, armed at the
  broken edge; the engine (`goldbot/engine/level_touch.py`) watches each armed level for `entry_ttl_bars` (4) bars of
  T and queues a market order at the close of the first 1m bar whose ask (long) / bid (short) went one tick through
  it; untouched breaks are recorded `no_retest`, a quote already past the target `target_passed`. Bracket `bxl`:
  disaster stop D_T = 3.0/2.5/2.0 x ATR14 (15m/1h/4h), the next box's edge as a price target, the 96/48/24-bar time
  exit. The arm's per-trade max_loss binds D_T on an unlimited demo too. Per-account `lot` (accounts.yaml, default
  0.01, ADR 0125 4a) is the lot asked for; above the broker's minimum the RiskGate's exploration fence refuses
  (`exploration_not_min_lot`), never resized: sending a fixed lot above the minimum needs the gate change planned for
  W3. Rows BXL15/BXL1H/BXL4H (learning, max_open 2/2/1, max_loss 25/40/65, loss cap 150, since 2026-12-19, until
  2027-02-02) + BXLC* twins on icm-probe only. They load refused until (1) the card merges into docs/research, (2)
  the evaluator books the three learning K rows (k_id in the rows) and (3) EVIDENCE-ONLY-ORDERS is ruled for
  take-all data arms (no history/confirm pass exists; without a ruling the load demotes them). Known gaps: armed
  levels live in memory (a restart drops them, no order, no record); the card's other kill rules (3 disaster
  stops in 5 session days, the fill-minus-replay gap, the twin not recording) are not automated; `Pending` moved to
  `engine/exploration_signal.py` (exploration.py line cap).
