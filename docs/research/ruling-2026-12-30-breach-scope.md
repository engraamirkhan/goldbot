# Ruling 2026-12-30: did the demo learning cohort breach EVIDENCE-ONLY-ORDERS?

Research-director, 2026-12-30. Closes finding BREACH-SCOPE-RULING. Demo accounts only. K 0. No arm or cap changes.
Checked by the evaluator on 2026-12-30, on texts and order times: PASS WITH CORRECTIONS, all applied here.

**Ruling: no breach. S1A, Z2P, Z3D, Z9D, F1A and RBR15 were allowed, and so were the four arms already booked (S1B, Z1P,
Z5P, Z10D).** ADR 0095 put these ten arms on the broker. It implied an exception to the rule but never stated one, and
nobody wrote it in the rule's row. **That was a control failure:** the hand-kept `arms_not_trading` list left out ten
known senders, so a critical row could pass while its title was untrue.

## The texts, in the order they took effect (UTC)

| Date | Text | What it says |
|---|---|---|
| 11-22 | EVIDENCE-ONLY-ORDERS, `config/findings.yaml` (PR 424) | No broker fill from any arm without a history or confirm pass. Owner of the rule: program-director |
| 11-24 09:36 | ADR 0095 and its card, accepted at the PR 440 merge | Names the PR 424 change, then has ten named retired arms send real demo orders on icm-probe |
| 11-25 12:49 | ADR 0097 and the cohort-unlimited amendment (PR 454, 459) | Lifts the cohort's caps. Arms, minimum lot and end date stand |
| 12-02 07:08 | Vantage cohort amendment (PR 595) | A second cohort on vantage-demo. Only RBR15, S1A and S1B may send |
| 12-07 to 12-14 | Stop rulings: RBR15 (12-07); S1A, Z2P, Z3D, F1A (12-08); Z9D (12-11); Z5P, Z10D, S1B, Z1P (12-14) | Each arm goes replay-only |

The first cohort order was Z3D on 11-24 at 10:25:03, after the PR 440 merge.

## Why they were allowed

ADR 0095 is later than the rule and more specific. The rule's owner (program-director) decided it, with the
research-director and CFO, and trading-safety and quant reviewed it. It cannot be carried out without orders from arms
that have no pass, so it implies the exception.

Two things are not authority. `tests/test_evidence_only_orders.py` called the cohort "one exception" from the same merge,
but a test only shows how the rule was read. And ADR 0095's "unqualified refusal" is a different rule (owner 10-30, ADR 0061).

## Verdict per arm

| Arm | Accounts where it could send | Stopped by the deploy of | Verdict |
|---|---|---|---|
| S1A | icm-probe, vantage-demo | 12-08 15:49:14 (Vantage 15:33:10) | Allowed; Vantage on weaker authority |
| Z2P, Z3D, F1A | icm-probe | 12-08 15:49:14 | Allowed |
| Z9D | icm-probe | 12-11 15:33 | Allowed |
| RBR15 | icm-probe, vantage-demo | 12-08 15:33:10 | Allowed; Vantage on weaker authority |

RBR15's waiver of 12-01 was about losses, not evidence, and changes nothing here. The finding says the six sent until
12-14; they had stopped by 12-11.

**Vantage is weaker.** The research-director, quant and trading-safety signed that amendment, not the program-director, and
its "Amends" list leaves out this rule. ADR 0116 (program-director, 11-30) supports the account learning, not these orders.

## The best case for a breach

- The row says "any arm", and ADR 0095 never says it amends the rule.
- The decision forum for routine matters includes the product-owner, who is not recorded.
- ADR 0125 section 7 shows a proper exemption: it names the rule, the arms and the conditions.

These show a badly made exception, not orders sent against a decision. A reader who rejects an implied exception must call
all ten arms a breach, not only some.

## Orders at the edges (counts and times from the evaluator)

- **13 Vantage orders (RBR15 6, S1B 7) are dated after that cohort's stated end of 12-06.** That end was committed only on
  12-07 at 15:13, after 7 of them. The end in force when those 7 were sent was 2027-01-15.
- **15 orders fell between a stop's commit and its deploy:** RBR15 4, Z2P 2, Z3D 3, Z9D 2, Z5P 1, Z10D 2, Z1P 1.
- I count both groups as allowed until the deploy. That is my judgement. No text says it.
- **0 orders came after each arm's stop deploy,** for all ten arms on both accounts.

## Consequences

- **Books:** nothing is booked for the six. By 2027-01-15 the finance-auditor moves the four booked arms from compliance
  cost to ordinary demo result (BREACH-BOOKING-RECLASSIFY). No account total changes.
- **My rulings of 12-14** called four arms breaches without mentioning ADR 0095. That word was wrong. The stops stand.
- **Cohort read:** none. The signed note of 2026-12-24 keeps these fills either way.

## What stops a repeat

- **The load check, since PR 641 (12-15).** `goldbot/engine/exploration_load.py:70` (`evidence_refusal`) refuses a broker
  row with no recorded pass, and lines 130-135 apply it to cohort arms. It would have refused all ten. Only three
  box-learn arms are exempt, in code (`goldbot/research/arms.py:1080`).
- **The rule's row now says an exception must be written in it,** with arms, accounts, end date and who decided.
- **NOT-TRADING-LIST-DERIVED:** the check takes its arms from the arm config, before any engine starts (due 2027-03-31).

## What I had seen

I helped decide the cohort, so the evaluator's check matters. I ran no profit, cost or slippage query and did not open the
scorecards of 12-10, 12-12 and 12-14. The register did show me an account-level realised cost for icm-probe, a
fill-versus-label gap for Z9D and the direction of several arms' results. None is used here.
