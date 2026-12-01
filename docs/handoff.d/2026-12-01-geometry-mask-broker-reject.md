- Quant ruling on e20fadcf (rl-v1 card erratum E6) and the trading-safety follow-ups. (1) `degenerate_box`,
  `stop_below_min` and `target_below_min` are rl_reward MASKS, not skips: no reward and no replay target.
  `mask_of` decides from the row (`geometry_mask`: a stop or target distance below the instrument floor; a take there
  is `mask_mismatch`). Where the row cannot show the cause (box height, or a broker stops level above the floor),
  the block reason decides alone, flagged `geometry_unlogged`. (2) A definite broker reject is never a taken
  candidate. `_send` records it `broker_rejected:<retcode>`, taken 0, with its propensity kept. rl_reward classes it
  by an explicit retcode allowlist: 10014-10016 are masks, flagged `mask_mismatch` and alerted by `score` with the
  reject share per (account, arm) (`reject_shares`); 10004/10006/10018/10019/10024/10031 are operational; none is
  `refused`; any other retcode is unclassified, reward NULL. An ambiguous send that the look-up settles as no trade is
  operational `broker_no_fill` (`cost_probe.note_resolution`), and a late adoption restores it. Void rows stay out of
  KR1/KR2, `rl_fills_exist` and the fill-gap selection (`closed = 1`), so rl_gap.py needs no change. The labs
  reports, the growth report and the slippage legs also skip void rows. The one-off repair
  (`scripts/void_rejected_rows_2026_12_01.py`) now prints counts only, also sets the voided rows' candidates to taken
  0 by retcode, and lists the open no-position rows it leaves, by retcode. LOW 1, measured read-only on the brain
  2026-12-01: vantage-demo's XAUUSD+ stops level is 20 points ($0.20). Of 1,516 vantage gold candidates in the last
  30 days, none had a stop or target under $0.20, so 0 that were sent before will now be refused. Decision: keep the
  refusal as built. Non-gold books are judged on their own broker terms. LOW 2 (budgets count void rows) is left as
  is (conservative).
