---
number: 308
rank: 120
title: Retired-family guard reads retired_id
stage: research
size: S
status: proposed
---
- **308. Retired-family guard reads retired_id.** Value: `director.retired_quarter_trials` (`goldbot/research/director.py:402`) counts a quarter's retired-family trials by family name only, so a re-test booked under a new family name (box-learn-v1's `box_learn_v1` rows carrying retired_id R-15/R-20) is invisible to the RETIRED_EXPLORATION = 1 cap; today the evaluator books such rows by hand against a pending pre-registration and reports them as over-cap (quant §9 signature, `docs/research/prereg-2026-12-15-box-learn-v1.md`). Acceptance: a failing-first test shows a trial row with family `box_learn_v1` and `retired_id: R-15` counted by `retired_quarter_trials` for its quarter; rows without retired_id are counted as today; `registry.py`'s cap check refuses an over-cap row unless it cites a signed directive exception; quant-reviewer signs.
