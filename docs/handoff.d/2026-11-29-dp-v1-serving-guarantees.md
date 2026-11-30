- 2026-11-29 dp-v1 serving guarantees G1-G8 (prereg-2026-11-29-deep-policy.md section 9a, trading-safety on #541;
  TRACEABILITY R197). Safety plumbing only, OFF: no account sets `deep_policy`, no arm row is a DP arm and no head is
  served (`Exploration.dp_heads` None), so nothing changes in any order today. What a future DP arm passes through:
  - G1 `Intent.size_scale` (never `multiplier`): the RiskGate finite-checks it (non-finite: f = 1, noted), clamps it
    to [0.25, 1] (`sizing.SIZE_SCALE_MIN`, `clamp_size_scale`), applies it after `effective_risk` as
    min(target, target x f) (`sizing.scale_lots`; a no-op at the minimum lot, never a refusal) and ignores it unless
    demo at check time (`RiskGate.demo_at_check`; WARN + `size_scale_note: ignored_not_demo`). Realised f on
    `GateDecision.size_scale` and journalled `exploration_dp_size`. A test proves real-money decisions identical.
  - G2 `RiskGate.max_stop_distance` (min-lot arithmetic without the ADR 0097 free exception, the arm cap, the pilot
    stop); `exit_policy.feasible` filters templates; a `deep_policy` intent is refused `stop_above_cap` on the gate's
    floored stop, and `_place` gets `max_stop`; `exit_policy.recheck` names the template-0 fallback.
  - G3 `dp_pair` room (one arm's ARM_RUNAWAY_FRAC room for DP + V4 on one candidate), `dp_netting_second_order`,
    one stop-mover per ticket (`exit_policy.stop_mover`: the H-80 trail skips DP tickets; DP arms never pyramid).
  - G4 accounts.yaml `deep_policy` refused at load off demo, `engine_deep_policy`, `exit_policy.permitted` at every
    decision, `deep_policy_not_demo` in the gate. G5 the fallback ladder (`fallback_level` dp / s1_fallback / v4_only
    / refuse; explore never while failed closed; `load_heads` fails closed to DP off). G6 through `cost_probe._place`.
    G7 DP rows are `role: learning`, never cohort (load + send). G8 template 0 until `exit_policy.XL_SIGNED_FOR_DP`.
  Left to the serving / xl-v1 lanes: the heads object and artifact format, registering `<ARM>DP` rows, xl-v1's
  template draw (must call `feasible` and `recheck`), flipping XL_SIGNED_FOR_DP after trading-safety re-verifies.
