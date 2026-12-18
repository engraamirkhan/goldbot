# Ruling 2026-12-16: EVIDENCE-ONLY-ORDERS for the box-learn-v1 take-all data arms (BXL15, BXL1H, BXL4H)

Research-director ruling. It applies ADR 0125 section 7 (amendment 2026-12-15). It does not widen that section, and in
one place (the controls) it narrows it. The card is `prereg-2026-12-15-box-learn-v1.md` section A4. Findings register
rows: EVIDENCE-ONLY-ORDERS (critical), EVIDENCE-AT-LOAD, HOTLOAD-LEARNING-EVIDENCE and EVIDENCE-REF-BY-HASH.

## 1. Question

May learning-class take-all data arms send demo orders when their evidence is the frozen card plus a booked learning K
row, even though no history or confirm pass exists? If yes, what must the rows carry so that the load accepts them,
while every other path still refuses?

## 2. Ruling

**Yes, for BXL15, BXL1H and BXL4H only, on icm-probe only. A booked K row is never written as a pass.**

1. **No counterfeit pass.** A learning K row is a numbered registry trial (for example GD1D's K row is trial #3449).
   A string such as `history pass: registry trial #<K row>, ... (docs/research/prereg-2026-12-15-box-learn-v1.md)`
   would therefore get through today's load check (`evidence_reference_refusal` only resolves the trial number). It
   would still be a false record: the K row records that the arm was looked at, not that it passed. The CI check
   (`test_every_evidence_reference_resolves_to_a_pass_in_its_document`) would also fail, because the card holds no
   `Verdict by the rule: ... PASS` line. No such line may be added to the card. The `history|confirm pass:` form stays
   reserved for real passes.
2. **A separate, non-pass evidence form.** BXL rows carry the data-arm string in section 3. It is designed so that
   `EVIDENCE_REF` never matches it, and nothing reads it as qualification, ranking or promotion evidence. Fills carry
   evidence class `learning`, as now.
3. **Exemption in code, not by string alone.** The load accepts a BXL row without a pass only when **every** one of
   the following holds. If any one fails, the row is demoted at load (entries refused, journalled, exits run), as today:
   - the id is in the frozen in-code map `EVIDENCE_EXEMPT_DATA_ARMS` = {BXL15: df05891978ed, BXL1H: 7173f6afb039,
     BXL4H: 24847d07a488}, and the row's `learning.k_id` equals the frozen value. Any change to a param changes the
     arm hash, then the k_id, and so voids the exemption;
   - `role: learning`, no `qualification` block, not retired, and `learning_refusal` returns None. That means the
     k_id resolves to a `learning_class` K row in the registry (fail closed when the registry is unreadable), and the
     date is inside `since`..`until`;
   - the evidence string matches the section 3 pattern, and the k_id inside it equals `learning.k_id`;
   - the row's `learning.control` is configured on the same account with `control_mode: replay_only` and
     `params.control == "learning:<arm id>"`;
   - `learning.loss_cap_gbp` > 0 (150), and the account registration carries `max_loss` (25 / 40 / 65);
   - the account is `mode: demo` and `probe_only`, and the load is not `live_class`;
   - the row is loaded from `config/exploration_arms.yaml`. It never comes in through the arm registry hot-load,
     autodisc registration or the learning cohort (a retired BXL row brought back by a cohort stays demoted).
4. **The controls are not exempt.** ADR 0125 section 7 names six arms. BXLC15, BXLC1H and BXLC4H are replay_only and
   need no exemption. If one were switched to `control_mode: broker`, it would be a random control sending orders,
   which is the exact case EVIDENCE-ONLY-ORDERS forbids. It must therefore demote. The in-code map lists the three arms
   only.
5. **Never real money.** The exemption is checked against the account. On any non-demo or non-probe account the row
   demotes. No real-money path reads `EVIDENCE_EXEMPT_DATA_ARMS`.
6. **Account scope now.** icm-probe only. vantage-demo waits for the CTO's G5-VANTAGE-STOP ruling (due 12-19) and an
   amendment to this ruling. icm-demo never gets these rows (card A4: duplicate fills).
7. **Kill rules bind from the first fill.** These are the £150 loss cap per arm (automated), the per-trade max_loss
   that binds D_T (automated), and the card's 3 disaster-stop exits in 5 session days. Until that last rule is
   automated, the evaluator reads it daily and from the start pairs the fill-minus-replay gap against the BXLC* twin.
   On any day the evaluator does not read, the research director demotes the arms the next morning. If a BXLC* twin
   records no candidate on a day its arm traded, the arm is switched off that day (same reason as the GD-1 control
   finding).
   *Implementation (2026-12-17, before the first order; quant F5, trading-safety M2).* Both rules are automated in
   `goldbot/engine/data_arm_kills.py` as latches recomputed from aux.db, so a restart keeps them: (a) 3 disaster-stop
   exits within 5 session days; (b) twin not recording, read as M breaks or more recorded by the arm over N session
   days, all over, with no row of its BXLC* twin. M / N is 5 / 2 at 15m, 5 / 5 at 1h and 6 / 6 at 4h (quant re-review
   2026-12-17: at 4h a working ladder has no break on 24-27% of days, and 5 / 2 would stop 28% of healthy twins within
   30 sessions, 6 / 6 stops 1.3%). Rule (b) replaces the one-day wording above, which a single quiet day of a random
   ladder would trip. After a restart the twin is judged only once the levels lost with the last process are recorded.
   The loss cap is £150, read once a minute, so about one trade more. The fill-minus-replay gap stays the evaluator's
   daily read.
   *Implementation (2026-12-18, still before the first order; quant re-review O1 and O3).* (c) The fill-minus-replay
   kill is automated beside the other two (`data_arm_kills` FILL_BELOW_REPLAY): per arm and per broker, each closed
   fill's fill R minus the binding net R of its r2 replay (card item 31, `research/box_learn_net.binding_net_r`, the
   one function the read calls too), in exit order, fires at the first n >= 50 whose running mean is below -0.3 R. A
   fill whose P&L is not readable counts at -1 R less its round trip over its stop (card item 23); a censored fill and
   one whose replay never entered are left out and counted; a cost-cell exclusion still counts; each leg is clipped at
   ±10 R (card A2). It is a latch like (a)
   and (b), and with no fill it cannot fire. (d) A runtime stop (the three kills, the twin retired, the loss cap, the
   300 fills, or a retirement by the daily review of either leg) ends ORDERS only: the arm and its twin both keep
   recording replay-only, blocked `replay_only` from the touch, to the row's `end_utc`, and after a restart from the
   first ledger read. The row's expiry, a control that does not match and an invalid block record nothing. The edge
   contrast population (item 29) runs from since to the read cut, which is the 300th admissible fill or end_utc, never
   the time of a kill. Arm rows after `exploration_arm_stopped_replay_only` are a refusal class 'stopped' with its
   share stated per T. A cut-at-stop version is reported as a sensitivity only. Every UTC day with
   `exploration_replay_cap` on the book is void for both legs together. The count of such days is reported per T (card
   item 33). A stopped pair's own rows are exempt from that cap. (e) A retired twin stops its arm's orders.
   **Rollback: retire arm AND twin together** (both rows' `retired_day` and `retired_rule` in one reviewed commit). The
   engine already stops both legs' orders whichever goes first; the rows must say so too. A spec retirement of either
   leg (rollback: retire arm AND twin together) ends both legs' recording and the contrast window at the retirement;
   rows after it do not exist.
8. **What this costs and what it is for.** This is a data purchase, not an edge claim. No gross edge is asserted, so
   the cost-aware card rule (2 × cost) does not apply. The worst case is bounded at £450 of demo money (3 × £150).
   The value is the fill-vs-label gap and the labels for Stage B. The fills are never promotion evidence, never
   ranked, and never cited as a pass.

## 3. The evidence string (exact, one per row)

```
BXL15: data arm: learning K row df05891978ed, no history or confirm pass, never qualification (docs/research/prereg-2026-12-15-box-learn-v1.md#a4; ADR 0125 section 7; docs/research/ruling-2026-12-16-bxl-evidence.md)
BXL1H: data arm: learning K row 7173f6afb039, no history or confirm pass, never qualification (docs/research/prereg-2026-12-15-box-learn-v1.md#a4; ADR 0125 section 7; docs/research/ruling-2026-12-16-bxl-evidence.md)
BXL4H: data arm: learning K row 24847d07a488, no history or confirm pass, never qualification (docs/research/prereg-2026-12-15-box-learn-v1.md#a4; ADR 0125 section 7; docs/research/ruling-2026-12-16-bxl-evidence.md)
```

The pattern the loader holds the string to is:
`^data arm: learning K row ([0-9a-f]{12}), no history or confirm pass, never qualification \((docs/research/prereg-2026-12-15-box-learn-v1\.md)#a4;`

`evidence` is not in `arm_hash`, so adding the string changes neither `config_hash` nor `k_id` (re-derived 2026-12-16
with `arms.arm_hash` and `arms.learning_k_id` on the carrier rows: 71e5311b42f3bb9e -> df05891978ed,
0092989dfb1cbe93 -> 7173f6afb039, 37afda2fc6a61099 -> 24847d07a488, each equal to the row).

## 4. What is still open before the first order (since 2026-12-19)

- The evaluator books all six learning K rows (the three arms and their three controls) in the host registry. Until
  then `learning_refusal` refuses the rows. The budget check must pass; the budget is not raised for them.
- The load exemption code and its tests are merged, with a trading-safety GO and a quant GO.
- HOTLOAD-LEARNING-EVIDENCE stays open, because this ruling does not name the K row as evidence for hot-loaded rows.
  The arm registry must refuse any `EVIDENCE_EXEMPT_DATA_ARMS` id and any learning row with no pass.

## 5. Authority for demo orders

The quant review of 2026-12-16 asked for the owner's own words before any order is sent under this ruling, because the
evidence rule of 2026-11-22 is the owner's ("No broker fill from any arm without a history or confirm pass, nor from any
random control"). His words of 2026-12-15, verbatim, as recorded in the card's header since rev 3 (bfca62f3):

> "just trade every break and close from level to enter to the next box, and then form sufficient data, learn which
> trades were profitable and why, multiple indicators could be used to test various models, backtested and then run live"

> "you can leave the sl and not set and then learn which sl to use, but you can take almost all trades and close this
> way"

Card rev 3 put this into its section A4 as demo take-all arms per timeframe: learning class, minimum lot, a loss cap,
kill rules and a dedicated control.

**How it is read.** This is a rule change by the experts, for demo only, under the owner's delegation of 2026-11-26
("modify the rules based on expert agent advice rather than blocking it or wait for me"). His words of 2026-12-15 are its
reason; they do not name the 2026-11-22 rule. It covers BXL15, BXL1H and BXL4H on icm-probe only, no control and no real
money. It is posted on #34 and he can withdraw it at any time. The rows start replay_only; orders need a later reviewed
change.

**Conditions.** All of them are hard preconditions of the first order:

1. **F1:** a level-touch candidate is replayed from its touch, and a break that never traded is 0 R at no cost
   (`exploration_data.LEVEL_LABEL_RULE`, card erratum 31).
2. **F2:** a zero-height broken box is sent on its touch, not refused `degenerate_box`; `target_below_min` still guards.
3. **F5:** the disaster-stop kill and the twin-not-recording kill are automated.
4. All six learning K rows (three arms, three controls) are booked in the host registry.
5. **The fills stay out of every promotion path, in code.** `tests/test_bxl_never_promotes.py` holds this: a BXL fill
   is never qualification evidence, never moves the nightly shares, never enters a style model's training rows, never
   becomes a promotion in the lifecycle read, and never reaches the closed trades, the agent population or the phase
   gate.
6. O1 to O4 of the quant re-review of 2026-12-17 (findings register row BXL-ORDERS-PRECONDITIONS) are met.

If any condition fails, the rows record or stay refused; they do not send.
