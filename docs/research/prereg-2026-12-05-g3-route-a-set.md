# G3 route-A arm set, closed 2026-12-06 on counts and design only

Research director, 2026-12-05. This card closes the route-A eligible set of `prereg-2026-11-26-g3-read.md` (G3-A),
which says the set "is closed on 2026-12-06". It adds no route and moves no threshold (G3-D). It only applies the
signed eligibility rule and the signed floors to the arms that record r2 replay labels today.

**The set was chosen on counts and design only.** No outcome of any arm or twin was queried or read for this card:
no `sim_r`, R, GBP, P&L, excess, t-statistic or model score, and no scorecard or report dated after 2026-11-21 beyond
its reliability section. The inputs were the arm specs (`config/exploration_arms.yaml`: `retired_day`, `role`,
`control_mode`, `until`), candidate and day counts per arm (icm, r2 labels, session days 2026-11-21..2026-12-04), the
hour and side match share of each arm and its control, and the session calendar.

## Decision

**Route A closes empty: `arms: []`, `closed_on: 2026-12-06`.** K booked by this card: **0**. The Z cohort's
replay-only recording is **not** extended for route A.

Two separate reasons each keep every arm out. Either one is enough on its own.

### 1. The calendar: no arm carded now can reach 30 forward paired days

- G3-A pass item 1 needs at least 30 paired days and at least 100 arm candidates. `insufficient` is decided from the
  2027-01-10 counts snapshot and is not a pass.
- A card merged on or before 2026-12-06 counts only rows decided from its merge on (`g3_read.route_a_rows`:
  `decision_utc >= merged_utc`). With this card's forward window starting **2026-12-07 00:00 UTC**, no day that has
  already been counted can enter.
- **Re-derived for this card** with `goldbot.research.exploration_data.session_day` over gold trading hours
  (Sun 23:00 to Fri 22:00 UTC), from 2026-12-07 00:00 to the data cutoff 2027-01-08 21:00 UTC: **25 session days at
  most, 23 without 2026-12-25 and 2027-01-01.** That is below the 30-day floor on any arm, at a 100 % daily match
  rate. The last day (01-08) is also partly cut by the full-horizon rule, so the true ceiling is lower.
- The signed card said this on 2026-11-25: "No arm carded after 11-25 can reach 30 paired days." The count above
  confirms it.

### 2. Eligibility: every arm with a usable twin is retired on or before the close

G3-A requires the arm to be not retired. A retired family read raw against a twin is a re-test and is not eligible.
`g3_read.arm_eligibility` returns `not eligible` for any `retired_day` on or before 2026-12-06.

| Arm(s) | Candidate twin (side- and hour-matched replay row) | Counts 11-21..12-04 (icm) | Spec status | Route A |
|---|---|---|---|---|
| RBR15 | RBRC15 (15m, replay_only) | 282 / 289, 9/9 days, 92 % matched | retired 2026-11-24 | not eligible (retired; also calendar) |
| RBR1H | RBRC1H (1h, replay_only) | 67 / 43, 9/8 days, 63 % matched | retired 2026-11-24 | not eligible (retired; also calendar and n) |
| RBR4H | RBRC4H (4h, replay_only) | 11 matched candidates, 6 days | retired 2026-11-24 | not eligible (retired; also calendar and n) |
| F1A | F1C (replay_only) | 34 matched, 9 days | retired 2026-11-13 | not eligible (retired; also calendar and n) |
| S1A, S1B | S0 (1m random bracket, replay_only) | 29-30, 9 days, 0 % unmatched; S0 is 1m, S1* is 5m | retired 2026-11-13 | not eligible (retired; twin not on the same timeframe; calendar; n) |
| Z1P, Z2P, Z3D, Z5P, Z9D, Z10D | LCZ1P .. LCZ10D (cohort controls) | 7 days | retired 2026-11-13; cohort `until` 2026-12-17 | not eligible (retired, ADR 0095 cohort; calendar) |
| GD1D, GD1P | GD1CD, GD1CP | 100 % unmatched (arm decides 00 UTC, controls 07-13 UTC) | active, `until` 2027-01-04 | not eligible (no hour-matched twin, quant 2026-11-27) |
| Vantage Z*, S1* | none | controls not recorded on vantage | as icm | not eligible (no twin) |

No other active arm records r2 replay labels with a named side- and hour-matched replay twin on its own timeframe.

## The Z-cohort extension question

- An extension of the Z cohort's replay-only recording (zero orders) past 2026-12-17 would be allowed by the safety
  rails. It is **not** made for route A, on power and design alone:
  - the cohort arms were retired on 2026-11-13, so a raw read against their twins is a re-test (G3-A, ADR 0095);
  - even recording every session day to the cutoff, the forward window holds 23 paired days at most (above), so the
    arms would read `insufficient` whatever their counts.
- An extension therefore adds no power to route A. Whether route B (sr-v2, whose realistic pairs include Z3D and Z2P)
  needs those rows after 2026-12-17 is a route-B question for the sr-v2 card and its owner, not this card.

## Read rule (as signed, restated, not changed)

For completeness, the rule a non-empty set would have read under, from `prereg-2026-11-26-g3-read.md` G3-A:

- forward window: candidates decided from the card's merge (here 2026-12-07 00:00 UTC) to the data cutoff
  2027-01-08 21:00 UTC, labels resolved and full horizon by then;
- statistic: per session day, arm mean minus twin mean of r2 net R (clipped at +-10 R, kept in); d_t on days where both
  exist; mean(d_t);
- inference: stationary bootstrap of the ordered d_t, mean block 5, B = 10,000, `default_rng(20270115)`, arms in
  arm_id order; one-sided p; **Holm across the set at alpha 0.025**; the arm's own mean net R must be > 0;
- floors: 30 paired days and 100 arm candidates from the 01-10 counts snapshot, else `insufficient` (0 K).

With the set empty, the Holm family has 0 members, the read books **K 0** for route A, and route A cannot give
`CONTINUE-A`. **G3 now rests on route B alone** (an sr-v2 model ACTIVE after the 2027-01-10 run, or sr-v3 if its
three dates are met).

## Integrity

- Pre-registered before any forward row of the window (2026-12-07 on) exists.
- Holdout 2025-10-01..2026-09-30, confirm window and test_old not touched.
- No owner-only decision taken. No account identifier or real-money figure in this card.
- Reviewers: the evaluator checks the set against `g3_read.arm_eligibility`; the quant-reviewer confirms the calendar
  ceiling.
