# Hosting books, October and November 2026 (Oracle Cloud), booked from the cost report

Owner: `cfo`. Written 2026-12-05 for finding `P9-HOSTING-BOOKS` (audit 2026-11-20 summary 10, finance N4 / P9).
Not a tax document; the CFO is not a tax adviser.

## Verdict first

| | Result |
|---|---|
| Booked | **Yes.** October and November hosting are booked per resource from Oracle's Usage API cost report (read-only, pulled 2026-12-05) |
| Cash paid to Oracle | **£0.00.** The invoice list (OSP Gateway, read-only) returns **no invoices**. The account was never upgraded: plan `FREE_TIER`, upgrade state `PROMO`, no payment option on file |
| Settled | **Partly.** £5.31 (Oct £0.83, Nov 1-15 £4.48) was rated and drawn from the sign-up promotion credit; £0 cash matches £0 invoiced. The credit draw-down statement is console-only, so it has not been seen. Usage after the promotion expired (about 2026-11-15) is **unrated**: £17.76 notional for 15-30 Nov, nobody has billed it, nothing to settle against yet |
| **Bad news (operational, urgent)** | The promotion expired about **2026-11-15**. Oracle allows a **30-day grace period** for paid resources, then reclaims them if the account has not been upgraded. **All three MT5 bridge hosts are paid E5.Flex VMs** (icm-demo, icm-probe, vantage-demo). If nothing is done they will be reclaimed **about 2026-12-15**, and demo trading stops on every account. Upgrading is a paid-plan change: **OWNER-ONLY** (recommendation in s.5) |
| Run rate now | **£33.23 a month** notional (3 boxes at BASELINE_1_2, £11.08 each), against £3.57 a month the owner approved for the first paid box on 2026-10-26 |

## 1. Sources

| Source | What it gave | Date |
|---|---|---|
| OCI Usage API `request-summarized-usages`, `queryType COST` and `USAGE`, MONTHLY and DAILY, grouped by SKU and resource, 2026-10-01 to 2026-12-05, region uk-london-1 (the only subscribed region) | Rated GBP per resource per day; quantities per day, rated or not | pulled 2026-12-05 |
| OCI Compute / Block Volume list (root compartment; there are no sub-compartments) | Display name, shape, OCPU, memory, burst baseline, created date, boot volume size | 2026-12-05 |
| OCI OSP Gateway `invoice list` and `subscription list` | Zero invoices; plan `FREE_TIER`, upgrade state `PROMO`, start 2026-10-16, currency GBP | 2026-12-05 |
| Oracle, "What Happens When the Promotion Expires" (docs.oracle.com/iaas/Content/GSG/Tasks/signingup_topic-What_Happens_When_the_Promotion_Expires.htm) | 30 days from sign-up or credit used up; 30-day grace; paid resources reclaimed after; Always Free kept | read 2026-12-05 |

No OCID, tenancy name, e-mail or IP address is in this file. The raw pulls are kept outside the repo.

Rated unit prices seen in the cost report (GBP, list, no discount): E5 OCPU £0.023961 per OCPU-hour; E5 memory
£0.0015974 per GB-hour; Block Volume storage £0.0203668 per GB-month; Block Volume performance £0.0013578 per
VPU-month. A burstable E5 is billed for its baseline share of the OCPU: 1 OCPU at BASELINE_1_8 is 3 OCPU-hours a day,
at BASELINE_1_2 it is 12. Memory is billed in full (2 GB, 48 GB-hours a day).

## 2. Resources

| Resource | Role | Shape | Created | Billing |
|---|---|---|---|---|
| `goldbot-brain` | brain | A1.Flex 2 OCPU / 12 GB, 50 GB boot | 2026-10-16 | Always Free, £0 in both months (cost report agrees) |
| `goldbot-mt5-vantage` | vantage-demo bridge | E5.Flex 1 OCPU / 2 GB, 50 GB boot | 2026-10-26 | paid; BASELINE_1_8 until 2026-11-14, BASELINE_1_2 since |
| `goldbot-mt5-probe2` | icm-probe bridge | E5.Flex 1 OCPU / 2 GB, 47 GB boot | 2026-11-02 | paid; BASELINE_1_8 until 2026-11-14, BASELINE_1_2 since |
| `goldbot-mt5-icm2` | icm-demo bridge | E5.Flex 1 OCPU / 2 GB, 47 GB boot | 2026-11-14 | paid; BASELINE_1_2 |
| Boot volumes | 194 GB in total today | | | free up to 200 GB; billed in November while the old icm-demo box overlapped (backlog 257) |
| Object Storage, VCN, Telemetry | backups, network, monitoring | | | £0 in both months (cost report) |

No `goldbot-ops` VM exists in this tenancy (instance list, 2026-12-05). If it runs, it runs somewhere else and is not
in these books.

## 3. The book, per month and resource (GBP)

"Rated" = Oracle priced it (drawn from the promotion credit). "Unrated" = usage metered after the promotion expired,
priced here by the CFO at the rated unit prices above (notional; Oracle has not billed it).

| Month | Resource | Rated | Unrated (notional) | Total notional | Cash paid | Days / basis |
|---|---|---:|---:|---:|---:|---|
| 2026-10 | `goldbot-mt5-vantage` compute (OCPU 0.40, memory 0.43) | 0.83 | 0.00 | **0.83** | 0.00 | 26 Oct 09:14 to 31 Oct, BASELINE_1_8 |
| 2026-10 | everything else | 0.00 | 0.00 | 0.00 | 0.00 | Always Free |
| **2026-10** | **total** | **0.83** | **0.00** | **0.83** | **0.00** | |
| 2026-11 | `goldbot-mt5-vantage` compute | 2.17 | 5.78 | **7.95** | 0.00 | full month |
| 2026-11 | `goldbot-mt5-probe2` compute | 1.97 | 5.78 | **7.75** | 0.00 | from 2 Nov 21:34 |
| 2026-11 | `goldbot-mt5-probe2` boot volume | 0.04 | 0.00 | **0.04** | 0.00 | above the free 200 GB, 2-3 Nov |
| 2026-11 | `goldbot-mt5-icm2` compute | 0.26 | 5.78 | **6.04** | 0.00 | from 14 Nov 08:45 |
| 2026-11 | `goldbot-mt5-icm2` boot volume | 0.04 | 0.42 | **0.46** | 0.00 | above the free 200 GB during the old-box overlap |
| 2026-11 | everything else | 0.00 | 0.00 | 0.00 | 0.00 | Always Free |
| **2026-11** | **total** | **4.48** | **17.76** | **22.24** | **0.00** | |
| 2026-12 (1-4) | three E5 boxes | 0.00 | 4.37 | 4.37 | 0.00 | for the run rate only |

Sample and uncertainty: daily rows, 41 days of usage; the rated figures are Oracle's to the penny. The unrated figures
are exact quantities times last-rated prices; they become a bill only if the account is upgraded and Oracle back-rates
the grace period, which its page does not say it does. Corrections to earlier books: the October ledger's estimate of
"about £0.89" for vantage (L-3) is **£0.83 rated, £0 cash**; its "E5 bills £4.52 against £3.57 approved" is right at
BASELINE_1_8 (£0.1486 a day), but each box has billed £11.08 a month at BASELINE_1_2 since 2026-11-14.

## 4. Approvals against the run rate

| Box | Monthly £ now | Approval on record | Gap |
|---|---:|---|---|
| vantage-demo | 11.08 | owner 2026-10-26: about £3.57 (E4, 1/8) | +£7.51; the 1/8 to 1/2 change on 2026-11-14 has no recorded decision in the repo |
| icm-probe | 11.08 | owner 2026-11-02: E4.Flex upgrade, £3.57 to £4.52 (October ledger) | +£6.56; same 2026-11-14 change, not recorded |
| icm-demo | 11.08 | CTO + CFO 2026-11-14 under the owner's delegation, +£11.08 (backlog 257) | none |
| **Total** | **33.23** | £3.57 + £4.52 + £11.08 = £19.17 | **+£14.06 a month unrecorded** |

All of this has cost £0 cash so far because the promotion credit and then the grace period carried it.

## 5. Owner-only recommendation: keep the bridges (upgrade to Pay As You Go) before the grace period ends

**Deadline:** decide by **Sat 2026-12-12** (grace period estimated to end about 2026-12-15 early UTC; the exact time is
in Oracle's "promotion expired" e-mail to the owner). The upgrade needs the owner's console login and a card; no agent
can do it and no agent will ask for those details.

| Option | £ a month | £ effect | Downside |
|---|---:|---|---|
| **A. Upgrade to PAYG, keep three boxes at BASELINE_1_2** | **33.23** (about £399 a year) | All three demo accounts keep trading and learning | The largest running cost the project has; 3.3 % of the £1,000 account a month |
| **A2. Upgrade, icm-demo stays 1/2, vantage and probe back to 1/8** (CTO + SRE to confirm CPU steal stays acceptable) | **20.12** | Same accounts; £13.12 a month less than A | 1/8 boxes ran MT5 from 26 Oct to 14 Nov; the reason for 1/2 is not recorded, so a performance risk exists until measured |
| B. Upgrade, drop vantage (one broker) | 22.16 (1/2) or 15.60 (A2 mix) | Keeps both ICM accounts | Loses the second broker's costs and fills that ADR 0116 kept vantage for |
| C. Do nothing | 0.00 | About 2026-12-15 Oracle reclaims all three bridges and their disks | Demo trading and learning stop on all three accounts; rebuild on Always Free micros only (1 GB, measured 39-63 % CPU steal), weeks of lost demo data |

**Recommendation: A2**, conditional on the CTO and SRE confirming within 2 working days that 1/8 carries the vantage
and probe bridges (else A), with an Oracle budget alert at £40 a month set at upgrade. Reason: the demo accounts are
the system's only source of live evidence; £20 a month keeps them, and Always Free resources stay free after the
upgrade. Break-even: the demo book cannot pay for it (demo P&L is not money); once live, £20.12 a month is about
£0.96 a trading day (21 days) that a live strategy must earn net before anything is called profit; under A it is
£1.58. **What would change this:** the 2026-12 audit showing no learning output from vantage or probe (then B or drop
probe), or the CTO finding the bridges need 1/2 (then A).

## 6. What is still missing to settle

| Item | Who | How | Date |
|---|---|---|---|
| Promotion credit draw-down (£5.31 rated) | owner, in the console (Billing, Subscription details) | read the credit used and the expiry time from the console or the "promotion expired" e-mail; report the two figures on #34, no account details | with the upgrade decision, by 2026-12-12 |
| Whether Oracle bills the grace period (£17.76 Nov notional, £4.37 Dec 1-4) | cfo | re-run the cost report after the upgrade; read the first invoice | first invoice after upgrade, expected early 2027-01 |
| Baseline 1/8 to 1/2 change of 2026-11-14 on two boxes | sre, with the CTO | record the decision and reason, or revert under A2 | 2026-12-09 |
| Book Dec 2026 hosting from the invoice | finance-auditor | the December ledger, settled to the first invoice | by 2027-01-06 |

## 7. Addendum 2026-12-07 (cfo): close the booking finding, fallback if the grace period ends

| Item | Ruling |
|---|---|
| `P9-HOSTING-BOOKS`, booking half | **Done 2026-12-05** (commit 7881ff73, s.3): Oct £0.83 and Nov £22.24 notional booked per resource from the cost report, cash £0.00 against an empty invoice list. Close it |
| Settlement half | Carried whole by `P9-HOSTING-SETTLE` (due 2027-01-08): rated £5.31 against the promotion credit, unrated £17.76 Nov + Dec grace usage against the first invoice after any upgrade |
| Settlement without the owner | The credit draw-down settles from the cost report's rated total (£5.31 is by definition what the credit paid) plus the zero invoice list; the console figure is a cross-check, **not** a precondition. No ask goes to the owner for it |
| Not a settlement item, so not in `P9-HOSTING-SETTLE` | The 2026-11-14 baseline change 1/8 to 1/2 on vantage and probe (+£14.06 a month, no recorded decision, s.4). Needs its own register row: owner `sre` with the CTO, record or revert, due 2026-12-09 |

**If the account is not upgraded by about 2026-12-15 (option C happens by default).** The brain (A1, Always Free)
survives; all three E5 bridge hosts and their boot volumes are reclaimed, so icm-demo, icm-probe and vantage-demo stop
trading and stop producing live learning data. Always Free cannot host a compliant replacement: the only x86 Always Free
shape is E2.1.Micro (1 GB, 1/8 OCPU, measured 40-58 % steal), which fails the RUNBOOK order-lane rule (at least 2 GB, steal
under 20 %; docs/deploy/bridge-v7-rollout.md). Team fallback, no owner input: (1) SRE, by 2026-12-13: back up each bridge's
MT5 data folder and bridge state to Object Storage (Always Free), and confirm every open demo position carries a
broker-side stop and target so exits do not depend on a host that may vanish; (2) program-director: set the three accounts
to no new entries from 2026-12-14 12:00 UTC so nothing opens on a box hours from deletion (exits stay automatic, never
gated); (3) SRE: stand up up to two E2.1.Micro boxes as quote/data-only bridges (no order lane) so market data and
features keep flowing to the brain; (4) the order lane stays down until a compliant host exists. Limits, RiskGate and
the daily loss limit are unchanged in every branch. Cost of C: £0 cash; effect: zero demo trades and zero live
learning labels from about 2026-12-15 until hosting is restored, which is why the recommendation stays A2 (£20.12 a month).

## 8. Addendum 2026-12-08 (cto, with the sre): the 2026-11-14 baseline change, recorded

Decision in ADR 0121 (`docs/decisions/0121-bridge-burst-baseline.md`), from sysstat history on both hosts. The vantage
host goes back to BASELINE_1_8 at the Pay As You Go move (weekend, market closed; busiest hour 8.5 % of the OCPU
against the 12.5 % the 1/8 baseline guarantees). The probe host stays at BASELINE_1_2 with the reason now recorded:
its demand averages 11-12 % a day and 10 of 46 measured hours ran above 12.5 %, so at 1/8 it would depend on burst
that the hypervisor withdrew in the 2026-11-12..14 steal outage. Steal today is 1.4-3.8 % on both hosts. Run rate
after the move: **£26.68 a month** (A2 as recommended was £20.12; A £33.23). No shape changes while the account is on
the promotion or grace period. `P9-BASELINE-RECORD` closes on this record.

## 9. Addendum 2026-12-22 (cfo): settled after the reclaim

Read-only provider read 2026-12-22 (Usage API, OSP Gateway, Compute and Block Volume lists; raw pulls kept outside the repo).

| Item | Result |
|---|---|
| Invoices | **0** |
| Plan | `FREE_TIER`, upgrade state `PROMO`, never upgraded, no payment method |
| Rated cost | Oct £0.83 + Nov £4.47 = £5.30, all drawn from the promotion credit (s.1 had £5.31; rounding). **December: £0.00** |
| MT5 boxes | All three E5 instances **TERMINATED** (provider reclaim 2026-12-21, usage ends about 08:48 UTC). Their boot volumes remain (194 GB in total with the brain's, inside the 200 GB Always Free limit, £0) |
| Brain | A1 Always Free, running, £0 |
| Unbilled grace usage | About **£40.0 notional** (15-30 Nov £17.76; 1 Dec-21 Dec about £22.25 at 1/2 baseline, list prices s.1). Not cash, never invoiced; it can only be billed after an upgrade |

**Ruling: `P9-HOSTING-SETTLE` closes 2026-12-22.** Cash £0.00 = invoiced £0.00; nothing remains that can be invoiced
without an upgrade. Hosting run rate is now £0.00 cash and £0.00 notional. The s.6 table is superseded: no console
read, no first invoice, no December invoice booking. The December ledger books hosting at £0.00 cash and about £22.25
notional (grace, unbilled).
**What would reopen it:** any invoice appearing, or any upgrade. Before any paid host is started under the rebuild
condition (cfo ruling 2026-12-21 s.2), re-read the invoice list and the cost report, and add any grace usage the
upgrade bills (at most about £40.0) to that decision's cost. A rebuild reuses one existing box boot volume or deletes
one first; it never adds a volume (194 of 200 GB free block storage in use).
