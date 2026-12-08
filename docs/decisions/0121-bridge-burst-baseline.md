# 0121: Bridge host burst baseline: vantage back to 1/8, probe stays 1/2

Status: accepted (cto, with the sre's measurements, 2026-12-08). Closes `P9-BASELINE-RECORD`.

## Context
On 2026-11-14 the burst baseline of the vantage-demo and icm-probe bridge hosts (E5.Flex, 1 OCPU = 2 vCPU, 2 GB) was
raised from BASELINE_1_8 to BASELINE_1_2 (+£6.56 a month each, +£13.12 together; cfo hosting books 2026-12-05 s.4).
No decision was recorded. The boot times fit the change (the probe host booted 2026-11-14 08:37 UTC, the vantage host
17:51 UTC) and it fell inside the CPU-steal outage of 2026-11-12..14 (35-58 % steal on the MT5 boxes, RUNBOOK
"CPU steal"), the same day icm-demo moved to its 1/2 host (BACKLOG 257). The inferred reason is that outage; it is
inferred, not recorded.

The cfo's option A2 (`docs/finance/hosting-books-2026-10-11.md` s.5) puts both back to 1/8 if the CTO and SRE confirm
1/8 carries them. The rule they must meet is the RUNBOOK bridge budget (CPU PSI `some` avg300 under 20 %, steal under
20 %; the order-lane host rule in docs/deploy/bridge-v7-rollout.md).

Steal measured at 1/2 does not predict steal at 1/8. What predicts it is the guest's demand against the baseline: a
1/8 host is guaranteed 12.5 % of its OCPU, and anything above that is opportunistic burst, which is exactly what the
hypervisor withdrew on 2026-11-12..14.

Measurements (read-only, sysstat history on each host plus live reads 2026-12-08 21:43 UTC; `%` is of the whole
OCPU, both vCPUs):

| Host (account, books) | Since boot 2026-11-14 (/proc/stat): busy / steal | Hourly busy, 2026-12-07 and 12-08 (sar -u) | Highest 10-min sample | Steal, hourly | PSI cpu some avg300 now |
|---|---|---|---|---|---|
| probe (icm-probe, 14 + gold) | 8.7 % / 2.4 % | 7.9-17.4 %, day means 11.0 / 12.0 %; 10 of 46 hours above 12.5 % | 25.7 % | 1.8-2.9 % (max 3.8) | 3.3 % |
| vantage (vantage-demo, gold) | 6.6 % / 2.0 % | 3.9-8.5 %, day means 6.5 / 6.6 % | 9.5 % | 1.4-2.2 % (max 2.7) | 0.9 % |

Earlier evidence at 1/8: vantage ran at 1/8 from 2026-10-26 to 11-14 with PSI 5 % on 8 books (RUNBOOK 2026-11-02) and
1-2 % steal (bridge-v7 record). The live reads were taken off-session and during an MT5 deploy (bridges restarted
2-3 minutes earlier); the sar history is the deciding data.

## Decision
- **vantage host: back to BASELINE_1_8.** Its busiest hour uses 68 % of the 1/8 guarantee (8.5 of 12.5 %) and its
  busiest 10 minutes 76 %; it needs no burst to stay inside the budget. Done at the PAYG move (P9-PROMO-GRACE), on a
  weekend with the market closed, never tonight and never while the account is on trial or promotion (no bill to
  save; a shape change restarts a live MT5 bridge). It is a bridge restart, so the deploy rules apply: RUNBOOK 0.3e
  rollback ready, rule-4 trading check within 10 minutes of the market opening, deploy note.
- **probe host: stays at BASELINE_1_2, recorded here as the reason.** Its mean demand already sits at the 1/8 line
  (11-12 % a day) and 10 of 46 hours exceed it. At 1/8 every one of those hours depends on burst the hypervisor can
  withdraw, which is the 2026-11-12..14 failure mode (steal 35-58 %, engine passes in tens of seconds, RUNBOOK
  "Bridge contention"). +£6.56 a month buys the margin.
- **icm-demo host: stays at BASELINE_1_2** (unchanged from A2).
- Run rate after the PAYG move: £11.08 + £11.08 + £4.52 = **£26.68 a month** (A2 £20.12, A £33.23). This is a
  technical ruling inside the cfo's recommendation; the paid-plan upgrade itself stays the owner's decision.

## Consequences
- **Check after the vantage change (sre):** within the first market session, `vmstat 5 12` steal under 20 %, PSI
  `some` avg300 under 20 %, `bridge_compat:vantage-demo` with no "terminal contended" WARN, and the first sar day with
  no hour above 10 % busy. Fail on any: back to BASELINE_1_2 on the next closed-market window, noted on issue #34.
- **Reverses this decision:** the probe host's hourly busy staying under 9.4 % (75 % of the 1/8 guarantee) for
  5 trading days, for example after a book-list cut (then the probe goes to 1/8 too, saving £6.56 a month); the vantage
  book list growing past gold (re-measure before the move); or a steal episode over 20 % on a 1/8 host.
- Any book-list change on either account re-runs this measurement (RUNBOOK MT5 box step 6) before it lands.
