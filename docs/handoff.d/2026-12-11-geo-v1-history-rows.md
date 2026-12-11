- geo-v1 history rows builder `scripts/research/geo_history_rows.py` (card prereg-2026-12-11-geo-v1.md sections 1, 5).
  It builds the `--rows` parquet that `geo_v1_train.py` books, which was the first missing link of the retraining chain.
  - Candidates and features come from the pinned sr-v4 rows (`rows_native` f025cff1), read through the sr-v4 loader:
    pinned sha, parity mask at both brokers, vol-match acceptance and the r11 tier drop. The parity masks are
    unioned across timeframes (quant R2, card section 1): a column failing at any card tf is NaN on every
    row, which leaves 27 market columns (`bars_since_jump` passes at 1m only and drops out).
  - Labels are `geo_labels.template_labels` G0..G7 with `SimCosts.w2()`. The entry is the mid open of the 1m bar
    holding decision_utc + `arms.send_delay_s`, so always the decision minute (quant ruling R1, card section 1).
    A row whose minute has no bar is dropped, never entered later. The r2 ask/bid fill is not used: it would
    charge the half spread twice (0.14-0.24 R a candidate). Only the per-arm `r2_entry_offset_r` is reported.
  - It refuses the holdout, test_old, confirm and late features, in the dry run as well. `--out` refuses a path
    inside the repo and refuses rows that miss the card's NOT_READY floors. It never computes a Δ.
  - Mac dry run, 2026-12-11: 91,513 candidates after the tier drop (60,471 dropped); OOF events 2014 9,826,
    2015 12,320, 2016 11,974, 2017 15,271; 792 days; coverage 0.9996 on the 27 columns. The
    floors are met. Nothing was labelled or written.
