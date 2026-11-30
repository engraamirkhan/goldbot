- **One candidate, one order across sr-v4 base, DP and RL senders** (trading-safety HIGH-1 on #554/#577, signed
  2026-11-30 with follow-ups M2, M3, L1-L4; rl-v1 card section 7; prereg-amendment-2026-12-01-family-one-order.md;
  TRACEABILITY R199). Before this, a DP row was paired only with `<ARM>V4` by id suffix, so on icm-probe (`free`)
  RBR15 and RBR15DP could both send on one candidate, each in its own runaway room. Now:
  - `base_arm` is an explicit ARM-SPEC row field, required on every DP row (refused at load without it, also by
    `ExplorationConfig`), never parsed from the id. At load a DP row is also refused when its base row is not on the
    account, when its rule, timeframe or params differ from the base's, or when a family has two senders of one rank.
    **RBR15DP's row must say `base_arm: RBR15` with RBR15's rule body** before Phase B (2026-12-08); an RL row adds
    its flag and rank 2 later (`exit_policy.SENDERS`).
  - Senders decide base -> DP -> RL; a lower sender waits while its higher sender's signal is queued and is refused
    `candidate_higher_undecided:<arm>` if that decision is missing (a higher sender that sent, a `duplicate`
    included, refuses it `candidate_claimed:<arm>`). The sender's claim (aux.db migration 48 `candidate_claims`,
    append-only) is written before its client id is persisted and sent, by every row naming a base_arm; every later
    sender is refused `candidate_claimed:<arm>` before the RiskGate, and a claim with no order stands after a
    restart. A lower sender, sent or refused, logs mu_own x (1 - the sum of the higher senders' logged propensities).
  - **`candidate_claims` is never pruned**: append-only (UPDATE/DELETE refused by trigger), about one row per family
    send, so it grows with DP/RL trading only (a few hundred rows a month at Phase B volumes).
  - The family (base, DP, RL) shares ONE ARM_RUNAWAY_FRAC room (`family_runaway`) on every account, `free` included;
    on a netting host another member's position or order refuses a new one (`family_netting_second_order`). The
    `dp_pair` room and `dp_netting_second_order` are gone.
  - Claim table unreadable or unwritable: entries refused `candidate_claim_unreadable`; exits never read it.
  - Health `family_claims` (per account, family and UTC day, 7 days): WARN above 5 % of lower-sender candidates
    refused `candidate_higher_undecided` on a day, FAIL when a day has every one of at least 3 refused that way.
  - Owner words for the new refusals (Telegram labs; entry status, kind wait, ":<arm>" stripped before the lookup);
    entry-status text for the dp-v1 gate reasons `stop_above_cap` and `deep_policy_not_demo` (their coverage test
    failed on #554).
