---
number: 292
rank: 110
title: exploration_obs logs box height and the broker stops level per candidate (before the first OPE statistic)
stage: 'rl-v1 (data) · migration'
size: S
status: proposed
---
- **292. exploration_obs logs box height and the broker stops level per candidate (before the first OPE statistic).** Value: rl-v1 erratum E6 masks the three geometry refusals (degenerate_box, stop_below_min, target_below_min). Where the candidate row cannot show the cause (the box height and the broker's stops level are not logged), `rl_reward.mask_of` decides on the block reason alone and flags `geometry_unlogged`. Such a mask is not verifiable from the row, so an off-policy statistic built on it rests on an unchecked action-space restriction. The quant condition on #588 made the share visible (per (account, arm), WARN above 5 % in `rl_targets` and health `rl_chain`). This item removes the cause. Acceptance: an additive exploration_obs migration (old releases still open aux.db) adds the candidate's box height and the broker stops level (points, as read at decision) on every new candidate; `geometry_mask` decides degenerate_box and stop_below_min from those columns when present, so `geometry_unlogged` only remains on rows written before the migration; a test shows a stops-level refusal decided from the row. It must land before the first OPE statistic (rl-v1 card section 6), but it does not block Phase B serving.
