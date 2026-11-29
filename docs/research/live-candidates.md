# Live candidates (ranked)

Updated 2026-11-29 by the research director (re-checked: still empty; nearest is GD-1, below). A candidate needs L3 CONFIRMED, L4 ON TRACK and its holdout route
(ADR 0076); going live and sizing are the owner's decisions.

**The list is empty** (re-checked 2026-11-15, `why-strategies-fail-2026-11-15.md`: no arm beats its matched control; the owner's own manual record, kept local, shows no gross edge after costs and is not used as a benchmark). No strategy has beaten its matched control net of costs out of sample. Nothing here is ready
for real money, and nothing is expected to be soon: at batch 1's explore edges, after decay and confirm power, the
honest range is about £1-3/day on a £10k demo (`eval2-method-2026-11-09.md` section (c)).

| Rank | Candidate | Net demo £ (n) | Matched excess vs 20 twins | Cost / trade | Confirm-window result | Blocks |
|---|---|---|---|---|---|---|
| — | none | — | — | — | — | — |

## Nearest (2026-11-29)

| Family | Net demo £ (n) | Excess vs twin | Cost / trade | Confirm-window result | Blocks |
|---|---|---|---|---|---|
| GD-1 A1 gold daily (Asia long) | +£55.74 last week (performance-analyst weekly book) | not above its twin | about 0.55 bp round trip, no swap | A1 PASS on 2003-09 only; 2010-25 net +1.32 bp/day, excess over drift +0.90 bp/day (95 % CI −0.42 to +2.25), not distinguishable; learning class | N2 at 40 fills (about 2026-12-23), N7 at 250 fills (about 2027-05-18) |
| U2 G-cw pooled 15m/30m/1h | none (not fitted) | — | FX: measured at P3 | not read | P1-P4, Stage 0 by 2026-12-30, confirm batch |

## Nearest (EVAL-2 batch 1, history only; not candidates)

| Family | Rung today | What blocks it |
|---|---|---|
| C03-V1 flag | not run (L2 pending) | EVAL-2 build, S0-S6, L2; TEST-OLD 2008-09 power about 36 % full / 11 % half, likely INSUFFICIENT -> forward holdout about 12 months |
| C02-V0 double (>= 1h) | not run | as C03; 15m cell CONFIRM-SEEN (reported only) |
| S21-V0 stretch OCO | CONFIRM-SEEN, HOLDOUT-SEEN | TEST-OLD plus forward holdout; S0 first |
| S20-V0 NR7 OCO | CONFIRM-SEEN, HOLDOUT-SEEN | TEST-OLD plus forward holdout |
| B07-V1 triangle | INSUFFICIENT (power) | not read |

## Removed from the watch list 2026-11-13

Z10D, Z9D and Z5P (the only learning arms ahead of their controls on demo: +£40.0, +£41.5, +£28.1 net to 11-12 per `profitability-2026-11-12.md`; 58, 40, 44 fills to 11-13)
were killed by their pre-registered 2010-17 replay: on 14-15k entries each the excess over the matched random control
is -0.009, -0.006 and +0.004 R, and net R at the ICM cost of record is -0.05..-0.07 R in every session
(`prereg-amendment-2026-11-13-survivor-reads.md` section 8). The demo gain was noise plus drift.

Aggregates only: no fills, market data or account identifiers in this file.
