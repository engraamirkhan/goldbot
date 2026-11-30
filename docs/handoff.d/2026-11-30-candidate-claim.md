- **One candidate, one order across sr-v4 base, DP and RL senders** (trading-safety HIGH-1 on #554/#577; rl-v1 card
  section 7; TRACEABILITY R199). Before this, a DP row was paired only with `<ARM>V4` by id suffix, so on icm-probe
  (`free`) RBR15 and RBR15DP could both send on one candidate, each in its own runaway room. Now:
  - `base_arm` is an explicit ARM-SPEC row field, required on every DP row (refused at load without it, also by
    `ExplorationConfig`), never parsed from the id. **RBR15DP's row must say `base_arm: RBR15`** before Phase B
    (2026-12-08); an RL row adds its flag and rank 2 later (`exit_policy.SENDERS`).
  - Senders decide base -> DP -> RL; a lower sender waits while its higher sender's signal is queued and is refused
    `candidate_higher_undecided:<arm>` if that decision is missing. The sender's claim (aux.db migration 47
    `candidate_claims`, append-only) is written before its client id is persisted and sent; every later sender is
    refused `candidate_claimed:<arm>` before the RiskGate, and a claim with no order stands after a restart. A refused
    lower sender logs mu_own x the product of the higher senders' P(no send).
  - The family (base, DP, RL) shares ONE ARM_RUNAWAY_FRAC room (`family_runaway`) on every account, `free` included;
    on a netting host another member's position or order refuses a new one (`family_netting_second_order`). The
    `dp_pair` room and `dp_netting_second_order` are gone.
  - Claim table unreadable: entries refused `candidate_claim_unreadable`; exits never read it.
  - Owner words for the new refusals (Telegram labs); entry-status text for the dp-v1 gate reasons `stop_above_cap`
    and `deep_policy_not_demo` (their coverage test failed on #554).
