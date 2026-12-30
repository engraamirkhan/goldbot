# Reading of the icm-probe cohort's execution-cost read, 2026-12-30

Checked by the evaluator on 2026-12-30: PASS. Descriptive demo execution cost only, K 0, under
`note-2026-12-24-g3-cohort-basis.md`. The figures are in `cohort-execution-read.md` and `.json`.

**What it shows.** 564 closed icm-probe fills, 2026-11-24 to 2026-12-14; 17 of 76 cells reach 30 legs, all in the
unlimited epoch.
- Cost per fill (USD/oz, 95 % interval): London 5m 0.16 [0.06, 0.25], New York 5m 0.43 [0.15, 0.72], London 1m 0.26
  [0.01, 0.50], New York 1m 0.25 [0.05, 0.46], Asia 1m 0.13 [-0.16, 0.43]. Asia 1m has exactly 30 fills.
- Entry slippage: all five readable intervals include zero.
- Stop overshoot: London 5m 0.05 [-0.01, 0.11], New York 5m 0.43 [-0.06, 0.93]. Three of the 116 New York stops make up
  61 % of that mean; one, at the 2026-12-09 FOMC release, filled 20.05 USD past its level. The same three are in the
  New York 5m cost.
- Fill minus replay (r2): all five readable intervals include zero, from -0.04 R (New York 5m) to +0.19 R (London 1m).

**What it does not show.** No edge, promotion or real-money claim, and no effect on G3. An interval that includes zero
does not prove zero slippage or replay parity. The fills are a selected subset over 9 to 14 days a cell, and r2 builds in
part of a small gap.

**Not readable (neither good nor bad).** The whole capped epoch; exit slippage everywhere; every 15m cell; Asia 5m; and
stop overshoot outside London 5m and New York 5m.

**Cost of record.** No change. `cor-2026-12-27.1` already covers the send times of 460 of the 560 fills with an entry
price, so this is not independent confirmation. COST-OF-RECORD-STALE and COST-DEFAULT-REPIN keep their own conditions. It
informs the research-director only.

Signed: evaluator, 2026-12-30.
