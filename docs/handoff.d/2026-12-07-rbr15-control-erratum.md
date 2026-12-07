- RBR15 control erratum and losers stopped, 2026-12-07 (docs/research/prereg-amendment-2026-12-07-rbr15-control-erratum.md;
  branch fix/rbr15-control-and-losers-1207; quant, research-director and trading-safety to sign).
  - `jobs.named_controls` now reads a control's `replay:<id>` as well as `learning:<id>`. RBR15 gets RBRC15 as the card
    says. Measured with `g3_read --counts` at the 12-06 cutoff: icm RBR15 n_control 0 -> 165, projected 280 at the 12-13
    run. The other 17 (broker, arm) reads are identical. The map adds RBR15, RBR1H and RBR4H; no existing key changes.
  - vantage-demo's cohort `until` 2027-01-15 -> 2026-12-06. Its senders' own net R is negative (RBR15 r2 -0.73 R,
    fills -0.32 R). Its rl-v1 purpose is closed. The members send nothing there and keep recording replay-only.
  - icm-probe RBR15 and Z3D keep sending. RBR15 is under the research director's waiver (read 12-08) and the sr-v4
    Phase B gate. Z3D's realised fills are not clearly negative.
  - RBR15RL retired in the spec (rl-v1 closed by dependency); hash and registrations unchanged.
