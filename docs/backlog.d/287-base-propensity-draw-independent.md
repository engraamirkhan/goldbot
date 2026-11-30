---
number: 287
rank: 106
title: Draw-independent logged propensity for a gate-rejected base row
stage: Learning and retraining · BUILD
size: S
status: proposed
---
- **287. Draw-independent logged propensity for a gate-rejected base row.** Value: quant review of the family
  amendment (prereg-amendment-2026-12-01-family-one-order.md, 2026-11-30). A base row the sr-v4 gate rejects logs
  p_send 0.10 (EXPLORE_P) when its explore draw misses, but 0 when the draw hits and a later cap or the RiskGate then
  refuses it. So the logged propensity depends on the draw, and the lower senders' P(no higher sender sent) =
  1 − Σ p_send (goldbot/engine/exit_policy.py `higher_refusal`) inherits that bias. Until this lands, the propensities
  recomputed from the seeded draws (`shadow_scoring.explore_u`, `exit_policy.explore_u`) are binding for every read,
  not the logged ones.
  Acceptance:
  - The logged p_send of a gate-rejected base candidate does not depend on its explore draw: either the downstream
    blocks (caps, rooms, RiskGate pre-checks) are evaluated before the draw, or the draw-independent value is logged.
  - A test with the draw hitting then a cap refusing, and the draw missing, logs the same p_send for the same
    candidate, and the DP row's logged propensity matches the recomputed one in both cases.
  - quant-reviewer signs the logged definition; trading-safety confirms nothing new is sent.
