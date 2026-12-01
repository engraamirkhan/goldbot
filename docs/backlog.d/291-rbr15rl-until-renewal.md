---
number: 291
rank: 109
title: Renew RBR15RL learning.until before 2027-01-15 (research director)
stage: 'Research (rl-v1) · research-director'
size: 'S'
status: proposed
---
- **291. Renew RBR15RL learning.until before 2027-01-15 (research director).** Value: RBR15RL's `learning.until` is 2027-01-15 (45-day cap from `since` 2026-12-01, arms.py `learning_refusal`); past it the learning refresh stops the arm `learning_expired`. Run policy, unhashed, 0 K (quant + research-director, RBR* renewal amendment 2026-12-01). Acceptance: a config change before 2027-01-08 moves `until` (and `since` if needed) within the 45-day rule, with `test_rbr_renewal_changes_only_end_utc`-style pinning that no hashed field changes.
