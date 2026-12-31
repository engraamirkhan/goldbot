# Rule-compliance cost, December 2026: orders sent without evidence

Finance-auditor, 2026-12-24. Demo accounts only. Closes the booking owed under finding EVIDENCE-AT-LOAD
(`config/findings.yaml`). Amounts are kept in the private books, not in this repo.

**Four arms sent 203 demo orders that the evidence rule did not allow. Together they lost money after costs. The cost is
booked and the accounts tie out to the broker ledger with no difference.** Six more arms sent orders in the same way and
are not in this booking (see "Still open").

**Correction 2026-12-30** (`docs/research/ruling-2026-12-30-breach-scope.md`, checked by the evaluator the same day): none
of the ten cohort arms breached the rule. ADR 0095 implied an exception for them. The four arms below move from
compliance cost to ordinary demo result by 2027-01-15 (finding BREACH-BOOKING-RECLASSIFY). No account total changes. The
text below stands as written on 2026-12-24, with dated corrections.

**Corrected 2026-12-31: the move is done. All 203 trades are now booked as ordinary demo result (learning cohort), and the
rule-compliance cost of these arms is nil.** Reason: the ruling above found that they were allowed. Only the class
changed: the trades, their results, both account totals and the tie-out are the same as before. The 203 were counted
again from the source records on 2026-12-31, arm by arm, and match the table below. The result is still a loss after costs.

## What was breached

*Corrected 2026-12-31: nothing was breached. The table lists allowed orders; its figures stand.*

EVIDENCE-ONLY-ORDERS: no broker fill from any arm without a history or confirm pass, nor from any random control. In
force from 2026-11-24.

| Arm | Account | Closed trades | First order (UTC) | Last order (UTC) | Net result |
|---|---|---:|---|---|---|
| S1B | icm-probe | 54 | 2026-11-24 11:00 | 2026-12-14 15:55 | loss |
| S1B | vantage-demo | 10 | 2026-12-02 11:25 | 2026-12-08 13:20 | loss |
| Z10D | icm-probe | 52 | 2026-11-24 10:30 | 2026-12-14 10:20 | small loss |
| Z1P | icm-probe | 54 | 2026-11-24 13:01 | 2026-12-14 20:01 | gain |
| Z5P | icm-probe | 33 | 2026-11-24 14:40 | 2026-12-14 08:10 | gain |

Every order was the minimum lot, and every position is closed. The gains are not evidence of an edge: the samples are
small, and neither arm beat its random twin in the rulings of 2026-12-14.

## How it is booked

*Corrected 2026-12-31: every line, loss or gain, is ordinary demo result. The first point below no longer applies. The other
two stand, with "the breach" read as "these trades".*

- The losing lines are booked as a rule-compliance cost. The gains are shown beside them and do not reduce the cost,
  because those orders were not allowed either.
- Results are net of commission and swap (no swap was charged). Spread and slippage are inside the fill prices.
- Hosting and agent costs are not allocated to the breach.

## Tie-out

For both accounts, the recorded net result of every trade by every arm equals the balance change in the nightly broker
ledger: no difference in any of 27 nightly windows per account, up to 2026-12-20. That covers 580 positions on icm-probe
and 40 on vantage-demo.

Limits of the tie-out:

- The broker totals carry no arm name, so the split between arms rests on the system's own order records.
- Two Z1P trades timed out on send and have no recorded fill price. They are in the account tie-out, but their result
  cannot be recomputed from prices.
- The nightly ledger job does not compare exploration trades with the broker one by one; it checks them only through
  the balance.
- The broker terminals are no longer running, so the tie-out uses the ledger stored each night, not a new statement.

## Root cause

1. **Two rules disagreed.** ADR 0095 put ten retired arms back on the broker as a demo learning cohort on 2026-11-24,
   the day the evidence rule took effect. It names the change that stopped them, but neither amends the evidence rule
   nor exempts the cohort from it. *Corrected 2026-12-30: the exemption was implied by ADR 0095, never recorded in the
   rule's row.*
2. **The rule was reported, not enforced.** Its check (`arms_not_trading`) reads a list of arms kept by hand, after the
   fact. These arms were not on the list, so nothing failed for about three weeks.

## Control now in place

- All four arms are `replay_only` on every account: Z5P and Z10D from the 2026-12-14 10:52 UTC deploy, S1B and Z1P from
  the 21:12 UTC deploy. None has sent an order since.
- The evidence check runs when the engine loads its arms (PR 641, deployed 2026-12-15). An arm that could send without a
  recorded pass has its entries refused, and the refusal is journalled. Exits keep running.
- Three box-learn arms are exempt, on icm-probe only (`docs/research/ruling-2026-12-16-bxl-evidence.md`).
- No arm can be added while the engine runs: the hot-load is removed (HOTLOAD-LEARNING-EVIDENCE).

## Still open

| Finding | Severity | Owner |
|---|---|---|
| Six more cohort arms (S1A, Z2P, Z3D, Z9D, F1A, RBR15) made 401 closed trades in the same period with no evidence reference on their rows. The finding does not name them, so they are not booked. They need a ruling: breach, or allowed under ADR 0095. *Closed 2026-12-30: allowed, nothing to book* | high | program-director, research-director |
| The nightly ledger job should compare exploration trades with the broker position by position | medium | program-director |

Source: the brain's `exploration_trades` and `ledger_reports` tables, read-only, 2026-12-24.
