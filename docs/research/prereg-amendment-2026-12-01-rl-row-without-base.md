# Amendment (0 K, text only): an `<ARM>RL` row on an account without its base row

Signed: trading-safety-reviewer, 2026-12-01 (ruling on the slice A review; re-verified on 7e211841). Quant countersignature required for evidence de-duplication on the shared `icm` broker key (icm-demo's RBR15RL is a sole sender beside icm-probe's cohort RBR15).

This amends prereg-2026-11-30-rl-v1.md §7 ("One candidate, one order") and trading-safety M3 (signing the claim code,
2026-11-30: "the base row is configured on the account"). The cross-account condition proposed in the slice A
report is rejected.

**M3 amended (trading-safety, 2026-12-01; `<ARM>RL` rows only, never `<ARM>DP`).** An `<ARM>RL` row may be
configured on an account where its `base_arm` is not configured. It is then the only sender of its candidates there.
Load accepts it only if both conditions hold. They are judged from this account's configuration and
`config/exploration_arms.yaml` alone, never from another account's configuration:

1. `base_arm` names a spec row that is not `role: control`, and the RL row's (rule, timeframe, params) equal that
   spec row's byte for byte.
2. No row on the account has `arm_id == base_arm`, and no other row names the same `base_arm`.

The candidate claim stays keyed (account, base_arm, decision close, side). It is written before the client id is
persisted and the order is sent. P(no higher sender sent) is 1. The arm runaway room, the learning loss cap and the
RiskGate bind as they do for any learning arm. If the base row later appears on the account, the family is whole, and
every family rule (precedence, waits, family room, netting) applies from that load. A DP row still needs its base on
the account.

**Code.** `goldbot/engine/exit_policy.py` `check_families(arms, base_specs)` and `_sole_rl_sender`. The spec rows of
the absent bases come from `exploration.config_for` (`ExplorationConfig.base_specs`).

**Tests.** `tests/test_rl_serving_review.py::test_rl_row_without_base_is_sole_sender_and_claims`,
`::test_rl_row_without_base_body_mismatch_refused` and `::test_dp_row_without_base_still_refused`.

**Configuration.** RBR15RL is registered on icm-demo and vantage-demo as RBR15's sole sender there. RBR15 stays
icm-probe's ADR 0095 cohort arm and is not registered elsewhere. `rl_policy` stays null on every account.

Evidence reads, K, the replay labels and the reward are unchanged. The replay still scores every candidate of the
broker, whatever was served.

Countersigned: quant-reviewer, 2026-12-01 (evidence is keyed by broker; a sole RL sender logs p_none = 1).
