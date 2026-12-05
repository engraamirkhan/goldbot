# 0075: Spread against the stop and commission in the planned risk

Status: accepted (CTO, 2026-12-05; implemented as written, with the 2026-11-04 amendment, on main 1c9bab4e; the
research-replay follow-up is open, finding ADR0075-REPLAY-GUARD; see "Status change 2026-12-05" at the end).
History: was proposed (implementer, 2026-11-03; for trading-safety and quant review)

## Context
The read-only audit of demo non-gold fills (2026-11-03) found exploration arms taking entries whose stop sat inside the
spread: S0-SUGAR traded a 0.00055 stop with a 0.00055 spread (12/12 stopped, -£57.67); BUND10Y's spread was 0.52 of
its stop (27/32 stopped), UST10Y's 0.89. The only spread rule was the absolute `max_spread_points` cap (per instrument
for a non-gold book), which cannot see a stop that is short relative to the spread; `sizing.stop_distance` floors the
stop to the stops level plus the spread, so a rule stop inside the spread became a stop AT the spread. The units were
right (each book's `spread_points` is in its own registry point). A non-gold book has no cost table yet, so its cost
was the configured 0.10 R whatever the live spread, and the commission was not part of the planned risk: on FX
min-lot scalps £0.06 commission is 25-75% of the £0.08-0.25 planned risk (18/113 stops lost more than 1.2x planned).

## Decision
- RiskGate refuses `spread_over_stop` when the spread (state `spread_points` x the intent's point) exceeds
  `risk.max_spread_stop_frac` (0.3, (0, 1]) of the stop the entry ASKS for (stop_atr x atr_usd), on every purpose
  (signal, learning probe, cost measurement, exploration). The asked stop, not the floored one: the rule's R and
  target are measured on it, and the floored stop is never shorter, so this is the stricter reading. Equal is allowed.
- `Intent.commission_usd_per_oz` (round trip, price units per contract unit, as `swap_usd_per_oz`) is part of one
  lot's risk: sizing, `risk_amount`, `risk_fraction`, the minimum-lot exception, the arm caps, heat and the daily
  projection all count it. 0 (the default) leaves every pinned gold decision byte-identical.
- The engine's `_cost_atr` is never below the live spread plus the round-trip commission; `_commission_usd_per_oz` is
  the cost table's measured figure, else the broker prior `costs.commission_per_lot_side_usd[broker]` for gold, other
  metals and FX (per lot, over the contract; a USD-base pair converted at its price), 0 for index, energy, bond and
  soft CFDs (spread-priced).

## Consequences
- Tightening only: on the pinned decision grid every changed case is an entry now refused `spread_over_stop`
  (tests/test_spread_stop_guard.py); nothing refused before is allowed.
- The daily projection and the pilot's per-trade cap now count the commission twice (in the stop risk and in the
  round-trip cost), as the spread already was: conservative by design. On the live pilot (0.01 lot, ~£0.05) it can
  refuse an entry that sat within pennies of the £3.12 cap.
- Small-stop scalps whose stop is under 3.3 spreads stop trading (gold: a $1 stop needs a spread of $0.30 or less).
- Non-USD metal quotes (XAUEUR, XAUAUD) keep the USD commission figure unconverted (a few percent of a ~1% term).
  A per-symbol measured commission (deal history by symbol) replaces the class prior when a book gets its cost table.

## Reading rule (quant review, 2026-11-03)
- The S0/S0R random controls use a fixed $3 stop, so the guard refuses them at a different rate than ATR- or
  structure-stopped edge arms. Every edge-arm vs control read from this change on compares the control only over the
  entries the edge arm's own stop would admit (spread/stop <= 0.3 at the edge arm's stop), or stratifies by
  spread/stop. Matched learning controls (Z1P/LCZ1P) are unaffected.
- Reads that span the deploy of this ADR are split at its deploy timestamp (the generating filter changed). K is
  unchanged: a filter tightened after the fact is not a new trial.
- Research replays and twins (goldbot/research) do not apply spread_over_stop yet: a history read of an arm is not
  compared with its live read across this change until the arm simulators apply the same predicate (follow-up).

## Amendment 2026-11-04: the commission counts with the spread
- Context: P&L evidence 2026-11-04 (data through 09:19 UTC): after the guard went live, FX random controls kept
  entering with a spread of 0.03-0.12 of the stop but spread + round-trip commission of 0.6-0.83 (commission-dominated
  min-lot FX). Across all accounts, cost (spread + commission) over 0.3 of the £ stop: 108 trades, -£77.64; mean net
  R -0.54 at 0.3-0.5 and -0.73 above 0.5 (spread alone over 0.3: 56 trades).
- Decision: `spread_over_stop` compares the spread PLUS `Intent.commission_usd_per_oz` (round trip, same price units)
  with `risk.max_spread_stop_frac` x the stop asked for. The fraction stays 0.3. One guard on every purpose, rather
  than a second exploration-only rule at 0.5: the evidence bin 0.3-0.5 is as negative, and one predicate keeps the
  reading rule above (and the replay follow-up) a single filter.
- Consequences: tightening only (the commission is >= 0; a non-finite one is refused `invalid:commission_usd_per_oz`).
  Gold is unaffected in practice: the smallest gold arm stop is $3, where a 0.25 spread + 0.07 commission is 0.11.
  The reading rule's "spread/stop <= 0.3" reads "(spread + commission)/stop <= 0.3" for entries from this deploy on;
  reads spanning it are split at its deploy timestamp. K unchanged.

## Status change 2026-12-05 (CTO): proposed -> accepted

Verified against main 1c9bab4e (deployed on every host). Implemented as written, the 2026-11-04 amendment included:
- `spread_over_stop`: (spread x point + round-trip commission) > `max_spread_stop_frac` x the stop asked for
  (stop_atr x atr_usd), equal allowed: `goldbot/risk/gate.py:686-699`; the fraction 0.3 in (0, 1]:
  `goldbot/risk/gate.py:64-66`; applied on every entry purpose with no unlimited-demo exemption:
  `goldbot/risk/gate.py:1278-1279`.
- `Intent.commission_usd_per_oz` (default 0, non-negative, non-finite refused `invalid:commission_usd_per_oz`) in
  sizing, the minimum-lot exception and the risk amounts: `goldbot/risk/gate.py:305-308,618-619,869,1307-1323`.
- `_cost_atr` never below the live spread plus commission: `goldbot/engine/runner.py:2827-2830` via
  `goldbot/engine/cost_record.py` and `goldbot/engine/commission.py:59` (`floor_cost`); the commission source (cost
  table, else the broker prior for metal and FX, else 0): `goldbot/engine/commission.py:14-44`.
- Tests: `tests/test_spread_stop_guard.py`.

Open follow-up (named in the reading rule, not part of the decision): research replays and twins do not apply the
predicate (`goldbot/research/history_replay.py` has no `spread_over_stop`), so history and live reads of an arm are not
comparable across this change. Recorded as finding `ADR0075-REPLAY-GUARD` in `config/findings.yaml` (owner
research-director, due 2026-12-19). No open HIGH/CRITICAL finding against this ADR.
