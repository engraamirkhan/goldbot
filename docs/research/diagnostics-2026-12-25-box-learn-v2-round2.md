# box-learn-v2 round 2: fixed diagnostics on the saved decisions

Status: **signed by the quant-reviewer, 2026-12-25** (reviewed at 012a18a6). 0 K, one run, no change after it.
Written before the script was run.
Known beforehand: round 2's reported statistics, and C1's mean 15m prediction for kept trades (+0.136 ATR), compared with
the reported +0.008.
Authority: ruling 2026-12-24 (b), section 2 (0 K). Script: `scripts/research/box_learn_diagnostics.py`. Run once, output in one fixed
place.

**Cells:** the nine round 2 already scored: LightGBM C0 and C1 on 15m, 1h, 4h, 1d, and the NN C0 on 1h. All are
reported. The seven gate-failed NN cells are refused in code. Nothing here is a verdict or a new score of a policy.

**Rows:** the filled kept trades of `score`, in ATR of T. Item 2 uses every kept decision, an unfilled one counting 0,
because the prediction already includes the chance of no fill. Bounds are the card's cluster bounds, 5 % on each side.
**Guard:** the script first reproduces `filled_kept_n`, `kept_atr`, `cost_r` and `net_usd_per_trade` of the recorded
verdict, and gross minus the cost parts must equal net on every trade. Any mismatch refuses and prints nothing.

**Run log:** the first run (7781648b, 2026-12-25) was refused by the guard "a kept decision has no scored label row" and
displayed and wrote no number. Status counts alone, no outcome, gave the cause: 233 kept decisions over the nine cells
never became a trade (227 NO_BAR, 5 STOP_NOT_BEYOND, 1 NA_STOP). `score` already counts them 0, and the OK rows equal
the verdict's `filled_kept_n` in all nine cells. Repair: these three statuses join NO_RETEST as "unfilled, 0"; any other
status, or a missing row, still refuses.
Repair approved by the quant-reviewer, 2026-12-25, at db0b1278: one rerun.

## The list

1. **Net by cost part:** gross, round trip, stop overshoot, swap, net. *Departure from the ruling's wording:* the labels
   charge spread, slippage and commission as one round-trip rate, so they cannot be separated from data.
2. **Predicted against realised:** mean of each, by decile of the prediction within the cell, and the realised mean of
   the upper half minus the lower half. The halves are split at the median within each fold year, then pooled, because
   each year is a separate fit and the keep share moves between years. The deciles are pooled over years.
3. **Exit reason** (stop, target, time): share and mean net. Also the share of trades held past at least one rollover.
4. **Net by year and by side.**

## How it is read (fixed now)

Only C1/LightGBM, the round 3 base, decides anything. 1d decides nothing.

| Finding on C1/LightGBM | Consequence |
|---|---|
| Upper half minus lower half <= 0 on 15m, 1h **and** 4h | The ranking carries nothing: no round 3 on this model |
| Gross <= 0 on 15m, 1h **and** 4h | No round 3. *Expected not to bind:* the reported kept_r + cost_r is already positive |
| 15m swap < 0.04 ATR a trade, or < 10 % of 15m trades held past a rollover | The "close 15m before the rollover" configuration (C3) is dropped |
| Stop exits < 30 % at 15m | Recorded as weakening the known-cost configuration (C2); not a stop by itself |
| Year or side pattern | Reported. Never a filter or a side rule. No stop rule is set on it: net is already about zero, so dropping the best year would fail almost by construction |

Passing these rules is not evidence of an edge; it only leaves round 3 open to a card. A model with no skill would trigger
the ranking stop only about 1 time in 8, so passing it means little.
