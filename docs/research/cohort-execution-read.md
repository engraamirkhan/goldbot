# The icm-probe cohort's execution-cost read

Basis: `docs/research/note-2026-12-24-g3-cohort-basis.md`. Script: `scripts/research/cohort_execution_read.py` at `63da4515df1ce8b34e5520c9afeac4ef2bb501a5`. Inputs sha256 `f40b3bd90332825a10bc3281cdb0a2d709265f06590f5230099a9df26f52353e` (each file in the JSON). K 0.

Descriptive demo execution cost only. It supports no edge, promotion or real-money claim and cannot move G3. The fills are a selected subset, and arms left the sample at different dates because of their results. r2 is charged partly from the broker's own earlier fills with a floor at zero, so a small gap is partly built in and a gap in the fills' favour is partly expected.

Adverse is positive for costs (USD per oz). The gap is fill R minus r2 R: positive means the fill did better than its replay. A cell needs 30 legs of its own; intervals are descriptive.

Broker stop exits (cost_of_record.py's test): **trusted**, 321 stop exits.

## Cost per fill (USD/oz)

### capped

**Not readable:** no cell has enough fills. This is neither a pass nor a fail, nor evidence of low cost.

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) |
|---|---|---|---|---|---|---|---|---|---|
| asia | market | 1m | 3 | not readable | | | | | |
| asia | market | 5m | 1 | not readable | | | | | |
| london | market | 15m | 3 | not readable | | | | | |
| london | market | 1m | 5 | not readable | | | | | |
| london | market | 5m | 21 | not readable | | | | | |
| newyork | market | 15m | 3 | not readable | | | | | |
| newyork | market | 1m | 3 | not readable | | | | | |
| newyork | market | 5m | 9 | not readable | | | | | |

### unlimited

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) |
|---|---|---|---|---|---|---|---|---|---|
| asia | market | 15m | 9 | not readable | | | | | |
| asia | market | 1m | 30 | 11 | +0.1344 | [-0.1606, +0.4294] | - (0) | +0.1344 (30) | - (0) |
| asia | market | 5m | 17 | not readable | | | | | |
| london | market | 15m | 13 | not readable | | | | | |
| london | market | 1m | 40 | 9 | +0.2563 | [+0.0136, +0.4989] | -0.0468 (2) | +0.2722 (38) | - (0) |
| london | market | 5m | 155 | 13 | +0.1583 | [+0.0640, +0.2527] | +0.4189 (7) | +0.1460 (148) | - (0) |
| newyork | market | 15m | 12 | not readable | | | | | |
| newyork | market | 1m | 38 | 11 | +0.2549 | [+0.0454, +0.4644] | +0.4721 (5) | +0.2219 (33) | - (0) |
| newyork | market | 5m | 198 | 14 | +0.4320 | [+0.1479, +0.7161] | +1.9322 (15) | +0.3090 (183) | - (0) |

## Entry slippage (USD/oz)

### capped

**Not readable:** no cell has enough fills. This is neither a pass nor a fail, nor evidence of low cost.

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) |
|---|---|---|---|---|---|---|---|---|---|
| asia | market | 1m | 3 | not readable | | | | | |
| asia | market | 5m | 1 | not readable | | | | | |
| london | market | 15m | 3 | not readable | | | | | |
| london | market | 1m | 5 | not readable | | | | | |
| london | market | 5m | 21 | not readable | | | | | |
| newyork | market | 15m | 3 | not readable | | | | | |
| newyork | market | 1m | 3 | not readable | | | | | |
| newyork | market | 5m | 9 | not readable | | | | | |

### unlimited

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) |
|---|---|---|---|---|---|---|---|---|---|
| asia | market | 15m | 9 | not readable | | | | | |
| asia | market | 1m | 30 | 11 | -0.0667 | [-0.3360, +0.2026] | - (0) | -0.0667 (30) | - (0) |
| asia | market | 5m | 17 | not readable | | | | | |
| london | market | 15m | 13 | not readable | | | | | |
| london | market | 1m | 40 | 9 | +0.0225 | [-0.2134, +0.2584] | -0.2500 (2) | +0.0368 (38) | - (0) |
| london | market | 5m | 155 | 13 | -0.0440 | [-0.1286, +0.0406] | -0.0329 (7) | -0.0445 (148) | - (0) |
| newyork | market | 15m | 12 | not readable | | | | | |
| newyork | market | 1m | 38 | 11 | -0.0263 | [-0.2571, +0.2045] | +0.2360 (5) | -0.0661 (33) | - (0) |
| newyork | market | 5m | 198 | 14 | +0.0365 | [-0.0273, +0.1003] | +0.0840 (15) | +0.0326 (183) | - (0) |

## Exit slippage (USD/oz)

### capped

**Not readable:** no cell has enough fills. This is neither a pass nor a fail, nor evidence of low cost.

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) |
|---|---|---|---|---|---|---|---|---|---|
| london | exploration_hold | 5m | 2 | not readable | | | | | |
| newyork | exploration_hold | 5m | 2 | not readable | | | | | |

### unlimited

**Not readable:** no cell has enough fills. This is neither a pass nor a fail, nor evidence of low cost.

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) |
|---|---|---|---|---|---|---|---|---|---|
| asia | exploration_hold | 5m | 1 | not readable | | | | | |
| london | exploration_hold | 1m | 4 | not readable | | | | | |
| london | exploration_hold | 5m | 21 | not readable | | | | | |
| london | stop | 5m | 1 | not readable | | | | | |
| newyork | exploration_hold | 5m | 12 | not readable | | | | | |
| newyork | stop | 5m | 3 | not readable | | | | | |

## Stop overshoot (USD/oz)

### capped

**Not readable:** no cell has enough fills. This is neither a pass nor a fail, nor evidence of low cost.

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) |
|---|---|---|---|---|---|---|---|---|---|
| asia | initial_stop | 1m | 1 | not readable | | | | | |
| asia | initial_stop | 5m | 1 | not readable | | | | | |
| london | initial_stop | 15m | 2 | not readable | | | | | |
| london | initial_stop | 1m | 2 | not readable | | | | | |
| london | initial_stop | 5m | 9 | not readable | | | | | |
| newyork | initial_stop | 15m | 2 | not readable | | | | | |
| newyork | initial_stop | 1m | 1 | not readable | | | | | |
| newyork | initial_stop | 5m | 5 | not readable | | | | | |

### unlimited

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) |
|---|---|---|---|---|---|---|---|---|---|
| asia | initial_stop | 15m | 5 | not readable | | | | | |
| asia | initial_stop | 1m | 18 | not readable | | | | | |
| asia | initial_stop | 5m | 8 | not readable | | | | | |
| london | initial_stop | 15m | 12 | not readable | | | | | |
| london | initial_stop | 1m | 18 | not readable | | | | | |
| london | initial_stop | 5m | 84 | 13 | +0.0512 | [-0.0069, +0.1093] | -0.1500 (1) | +0.0537 (83) | - (0) |
| newyork | initial_stop | 15m | 5 | not readable | | | | | |
| newyork | initial_stop | 1m | 26 | not readable | | | | | |
| newyork | initial_stop | 5m | 116 | 12 | +0.4342 | [-0.0605, +0.9288] | +2.1058 (13) | +0.2232 (103) | - (0) |

## Fill minus replay (R)

### capped

**Not readable:** no cell has enough fills. This is neither a pass nor a fail, nor evidence of low cost.

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) | r1 mean (n) | r1 95 % | label cost missing |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| asia | market | 1m | 3 | not readable | | | | | | | | |
| asia | market | 5m | 1 | not readable | | | | | | | | |
| london | market | 15m | 3 | not readable | | | | | | | | |
| london | market | 1m | 5 | not readable | | | | | | | | |
| london | market | 5m | 21 | not readable | | | | | | | | |
| newyork | market | 15m | 3 | not readable | | | | | | | | |
| newyork | market | 1m | 3 | not readable | | | | | | | | |
| newyork | market | 5m | 9 | not readable | | | | | | | | |

### unlimited

| session | order type | tf | n | days | mean | 95 % | tier-1 in (n) | out (n) | unread (n) | r1 mean (n) | r1 95 % | label cost missing |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| asia | market | 15m | 9 | not readable | | | | | | | | |
| asia | market | 1m | 30 | 11 | +0.0805 | [-0.0276, +0.1886] | - (0) | +0.0805 (30) | - (0) | +0.1412 (30) | [+0.0327, +0.2497] | 0 |
| asia | market | 5m | 17 | not readable | | | | | | | | |
| london | market | 15m | 13 | not readable | | | | | | | | |
| london | market | 1m | 40 | 9 | +0.1907 | [-0.0714, +0.4528] | +1.3470 (2) | +0.1298 (38) | - (0) | +0.2660 (40) | [+0.0069, +0.5250] | 0 |
| london | market | 5m | 155 | 13 | -0.0127 | [-0.0640, +0.0385] | +0.0308 (7) | -0.0148 (148) | - (0) | +0.0315 (155) | [-0.0213, +0.0842] | 0 |
| newyork | market | 15m | 12 | not readable | | | | | | | | |
| newyork | market | 1m | 38 | 11 | +0.0714 | [-0.1268, +0.2695] | +0.4726 (5) | +0.0106 (33) | - (0) | +0.0981 (38) | [-0.0978, +0.2940] | 0 |
| newyork | market | 5m | 198 | 14 | -0.0407 | [-0.1526, +0.0712] | -0.3065 (15) | -0.0190 (183) | - (0) | -0.0157 (198) | [-0.1285, +0.0971] | 0 |

## Counts

### cohort_orders

| what | rows |
|---|---|
| F1A | 3 |
| RBR15 | 39 |
| S1A | 32 |
| S1B | 54 |
| Z10D | 52 |
| Z1P | 54 |
| Z2P | 67 |
| Z3D | 186 |
| Z5P | 33 |
| Z9D | 45 |

### cost_parts_missing

| what | rows |
|---|---|
| unlimited/entry_slippage | 4 |

### excluded_candidates

| what | rows |
|---|---|
| control | 4147 |
| other_account | 1564 |
| other_arm | 891 |
| replay_only/F1A | 96 |
| replay_only/RBR15 | 623 |
| replay_only/S1A | 40 |
| replay_only/S1B | 21 |
| replay_only/Z10D | 72 |
| replay_only/Z1P | 46 |
| replay_only/Z2P | 140 |
| replay_only/Z3D | 398 |
| replay_only/Z5P | 56 |
| replay_only/Z9D | 64 |
| vantage_demo | 3139 |

### excluded_fills

| what | rows |
|---|---|
| order_never_held/RBR15/unlimited | 1 |

### excluded_orders

| what | rows |
|---|---|
| other_account | 16 |
| other_arm | 16 |
| vantage_demo | 41 |

### fills

| what | rows |
|---|---|
| capped/RBR15 | 6 |
| capped/S1A | 2 |
| capped/S1B | 2 |
| capped/Z10D | 4 |
| capped/Z1P | 4 |
| capped/Z2P | 7 |
| capped/Z3D | 18 |
| capped/Z5P | 3 |
| capped/Z9D | 2 |
| unlimited/F1A | 3 |
| unlimited/RBR15 | 32 |
| unlimited/S1A | 30 |
| unlimited/S1B | 52 |
| unlimited/Z10D | 48 |
| unlimited/Z1P | 50 |
| unlimited/Z2P | 60 |
| unlimited/Z3D | 168 |
| unlimited/Z5P | 30 |
| unlimited/Z9D | 43 |

### fills_in_group

| what | rows |
|---|---|
| candidate_not_taken_or_unknown | 1 |
| order_never_held | 1 |

### fills_with_zero_commission

| what | rows |
|---|---|
| capped | 0 |
| unlimited | 0 |

### fills_without_cohort_evidence_class

| what | rows |
|---|---|
| unlimited | 7 |

### left_out

| what | rows |
|---|---|
| cost per fill/unlimited/missing_part | 4 |
| entry slippage/unlimited/missing_price | 4 |
| exit slippage/capped/initial_stop | 23 |
| exit slippage/capped/target | 21 |
| exit slippage/unlimited/initial_stop | 293 |
| exit slippage/unlimited/target | 181 |
| fill minus replay/unlimited/missing_fill_label | 4 |
| stop overshoot/unlimited/no_fill_price | 1 |

### moved_stop_exits

| what | rows |
|---|---|
| unlimited | 4 |

### taken_candidates

| what | rows |
|---|---|
| F1A | 3 |
| RBR15 | 38 |
| S1A | 32 |
| S1B | 54 |
| Z10D | 52 |
| Z1P | 54 |
| Z2P | 67 |
| Z3D | 186 |
| Z5P | 33 |
| Z9D | 45 |

## Limits

- Commission: the engine's deal reader (goldbot/execution/deals.py) takes a commission missing on only some of a position's deals as zero, so a stored commission, and with it cost per fill and the fill label, could be understated. Such a fill cannot be told apart in the store; fills whose whole commission is zero are counted.

## Readings the note leaves open

Ruled before any result in `docs/research/addendum-2026-12-30-cohort-read-rulings.md`.

- Window: a fill is in the registered window by its send time (sent_utc in [2026-11-24, 2027-01-15) UTC).
- Capped epoch: the engine writes no tag on a capped fill, so a missing limits_epoch reads as capped.
- Non-positive spread at send: a quote error by cost_of_record.py (quant F4), so the fill is left out of entry slippage and cost per fill and counted. The note does not name it.
- Stale decision quote: the note names stop_legs=False only, so the optional stale-quote rule of cost_of_record.py is not applied. It could touch only exits that are neither initial stops nor targets; its effect is unknown.
- Moved stop: a stop exit more than 0.50 USD better than the initial stop is not overshoot (cost_of_record.py); its leg is exit slippage of kind stop.
- A leg stamped while the market is closed is left out everywhere: a closed-market exit is a missing exit part of cost per fill, and a closed-market entry leaves the fill out of entry slippage, cost per fill and the gap.
- A fill with several exit legs has no single exit slippage: its exit part is missing for cost per fill, and each leg counts on its own in exit slippage.
- Stop exit with no recorded fill price. The one such fill (Z3D, adopted) is left out of overshoot, as in cost_of_record.py. Its exit leg is also left out of exit slippage, because the note bars initial-stop exits there; cost_of_record.py itself would keep that leg. The fill is counted in both places.
- A cohort arm's fill of evidence class explore_sample (a candidate the model gate had rejected, sent as a sample) is in the note's population by its account, arm and taken = 1, so it is kept and counted.
- Interval: the note fixes a day-clustered 95 % interval, not its method. It is cost_of_record.day_clustered_ci: the mean +/- t(G-1) x the wider of the CR1 and CR2 errors over G opportunity days (22:00 UTC). The day is the send day for entry slippage, cost per fill and the gap, and the exit day for exit slippage and overshoot. A one-day cell has none.
- Trusted: cost_of_record.py's test on all gold stop exits of the broker (icm-probe and icm-demo) in the window. It labels overshoot, and the overshoot part of cost per fill, as a demo artefact and removes no figure.
- Tier-1 column: the disclosure lists overshoot, slippage and the gap; the note says each cell, so cost per fill has it too. Its sides have no 30-fill floor and are never quoted as a cell's figure. A fill with no blackout tag is counted as unread.
- r1 is shown on the r2 pairs that also have an r1 label.
- taken = 1 is the candidate row's: a ledger fill without a taken candidate row is excluded and counted.
- An r2 label whose replay never entered is 0 R; fill_replay_pairs keeps such a pair, so it is kept and counted.
- The nightly learner's in-memory held-out rule is not applied; on the counted snapshot it holds out no fill.
