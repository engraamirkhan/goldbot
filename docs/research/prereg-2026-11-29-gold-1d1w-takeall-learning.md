# Pre-registration: G1DTA, the take-all gold 1d+1w T2 demo learning arm, and its control G1DTC

Research director, 2026-11-29. The quant ruled on 2026-11-29 (PR #523 thread): **ALLOWED, as an ADR 0061
`role: learning` arm, with the conditions below**, every one copied into this card. The vehicle is not ADR 0095,
whose cohort admits retired arms only.

**What this is.** A cost and parity probe. It is not an edge test. The idea was chosen after the H-104 §13 learn-OOF
look (1d+1w take-all gross +0.047 R), so it is a human choice after a look: **K +1** under the ADR 0061 amendment of
2026-11-26. Two rows are booked, one for the arm and one for its control.

**Status: BLOCKED. It does not start until all of these clear:**
- **K rows not booked.** The live registry is on the ops VM, and this Mac has no route to it (no ssh host for it). The
  2026-11-24 brain snapshot does not count (quant). Both rows are booked only against the live registry.
- **Code (section 8) does not exist yet:**
  - the rules;
  - the weekend-hold exemption;
  - the cost-premise stop;
  - the per-arm `counts_toward_reads` flag;
  - the parity read.
- **Reviews:** quant (diff check of this card), trading-safety (section 8 items 2 and 6), and code review of each
  section 8 item.

Real money, sizing and live unlock stay owner-only. This arm never trades real money.

## 0. Money first (why it exists, and why it claims nothing)

- Re-derived from the six sr-v3 `oof.parquet` files (H-104 §13): at 1d+1w, take-all gross is +0.047 R per candidate
  against a cost of record of 0.054 R. The net is −0.007 R, n 3,144 (2012-17).
- At GD-1's measured 1.1 bp round trip the net is about +0.018 R. That figure keeps the 2012-17 swap and GD-1's hours.
- At today's swap (about 1 bp a night on longs, about 7 rollovers per 1d hold), and with the spread at the 1d decision
  hour unmeasured, the net is about −0.02 to +0.01 R (quant, CHANGES on #521).
- **Rule 2 fails:** gross/cost is 1.6, below 2. So this card makes no edge claim and has no £/day target. Expected net
  is about £0/day (−£1 to +£1).
- What it buys is two measured facts:
  - what a 1d/1w gold entry costs today at the 1d decision hour (round trip, slippage, swap per night, by side);
  - whether live T2 outcomes match the history labels recomputed on the broker's own bars.

  Both are the inputs a measured cost of record (H-104 route U4) would need before any slow-unit gold card can clear
  rule 2.

## 1. The arm (G1DTA) {#arm}

- **Where:** demo only, on `icm-probe` (demo, `probe_only`, hedging; the bridge refuses any non-hedging account at
  login). At the broker minimum lot (0.01). Never on a non-probe account, never real money.
- **Candidates:** every 1d and 1w T2 candidate of the xt-v1 spec, both sides, with no filter and no score.
  - Decision times are the fs-v1 1d and 1w decision-grid closes (the label grid).
  - Entry is a market order at the first tick after the decision.
  - If both sides fire at one decision, both are sent as two hedged positions. On a netting account the arm is
    refused at load.
- **Bracket (xt-v1, `dense_labels`):**
  - stop = 1 × d0, target = 2 × d0, where d0 is exactly `dense_labels._base_distance` for the tf (ATR14 of the tf's
    bars, then the 1.5 × 1,440-minute true-range floor; h_ref = H);
  - time exit at H: 10 days at 1d, 20 days at 1w, on the decision grid (`GRID_TIME_EXIT_TFS`).
- **Holds cross weekends.** The arm needs the section 8 weekend-hold exemption. Without it every 1d/1w position would
  be cut on Friday, censored, and the parity read would be void. It is refused at load until the exemption exists.
- **Caps:**
  - per-trade cap £120 (above a 1w stop at minimum lot);
  - `loss_cap_gbp` £2,400 (20 × the per-trade cap);
  - `max_open` 28 = 2 sides × (10 overlapping 1d + 4 overlapping 1w holds).
  - The RiskGate and every account cap bind first.
- **Spec:** `config/research/learning_pending/gold-1d1w-takeall.yaml` (not loaded by the engine until section 8 clears).

## 2. The control (G1DTC) {#control}

- A dedicated `role: control` row (`params.control: "learning:G1DTA"`): the same account, lot, timeframes, decision
  times, T2 bracket, d0 and hold.
- **Side:** one seeded coin flip per decision time (seed 20261129).
- It is refused together with the arm, at load and once a minute in the engine.
- Its fills get the same cost and parity read. A cost difference between arm and control beyond noise flags an
  execution fault, not an edge.
- `max_open` 14.

## 3. Aims and the reading rule (fixed now, before `since`)

1. **Cost read.** Per fill, from the broker deal history:
   - the spread at fill;
   - slippage against the decision-time quote, side-signed;
   - commission;
   - swap for every rollover held through (Wednesday triple as charged).

   Reported, by side and by tf, for the arm and the control:
   - the median and p90 entry round trip in bp of mid, against the 1.1 bp prior and the 4.3 bp era cost of record;
   - swap in bp per night by side.

   Entry round trip in bp = (ask − bid at fill + round-trip commission per oz + max(0, adverse slippage against the
   decision-time quote)) / mid × 1e4.
2. **Label parity.** For each closed fill, the live T2 outcome (barrier hit, exit time, gross R) against the
   history label recomputed with `dense_labels` on the broker's own M1 bars for the same decision.
   - Report agreement on the barrier hit and on gross R within ±0.05 R.
   - Give the reason for every mismatch (spread at barrier, gap, weekend, partial fill, bar source).
3. **Nothing else is read from the fills.** No mean R, hit rate, Sharpe or P&L comparison with the control is
   reported as a result. Daily account P&L stays in the money report as account money, labelled learning.

## 4. Sample and power (honest)

- **Expected fills in 45 days:** about 64 1d fills (32 sessions × 2 sides) and about 12 1w fills. Of these, about 44
  1d and 8 1w close inside the window; the rest close after it, since exits are never gated.
- The control gets about half of each.
- The read happens at 300 admissible fills or on the end day, whichever is first. In practice it is the end day.
- **Thin-read condition (quant):** if the 45-day window holds fewer than about 60 1d fills, the cost read is too thin.
  It is extended only by a new card (K +1), never by this one.
- No power claim is made for an edge: there is no edge test.

## 5. Kill rules (the first that fires stops the arm and its control; never extended)

- (a) 300 admissible fills: the read is due.
- (b) Realised loss ≥ `loss_cap_gbp` £2,400 (20 × the per-trade cap). Any entry whose loss, with the arm's realised
  loss and open risk, would reach the cap is refused (ADR 0061, trading-safety L1).
- (c) 45 days after `since`.
- (d) **Cost premise broken:** the median entry round trip over the first 30 fills is above 4.3 bp (the era cost of
  record). Stop, and record it.

Neither a stop nor the end is ever extended without a new card and K +1. Any change to the arm, the control or the
reading rule after the first fill is a new look: K +1 and a new prereg.

## 6. K

- **+2:** one row for G1DTA and one for G1DTC, in 2026Q4.
- They are booked with `scripts/record_learning_k_rows.py` **against the live registry on the ops VM** after a
  headroom check. If the registry cannot be reached, the arm does not start: it is BLOCKED (today's state).
- The budget is never raised for it.
- Both rows enter the real trial count used by every later deflated Sharpe.

## 7. What it is never counted as

Fills are stamped `evidence_class: learning` and `counts_toward_reads = false`. The arm and its fills are never:
- qualification or edge evidence (ADR 0061: a qualification citing a learning K row is refused);
- a Stage L, Stage C or confirm read of any card, a test_old read, or a holdout read;
- trades toward the 200-trade DSR gate, or the 1,500 / 60-per-fold candidate gates;
- input to family rankings, the bandit or allocator, or style-model or learner training rows. That includes the
  self-retrain filters, the U2 pooled body and every H-104 successor;
- the cost of record. Its cost read may feed only route U4, and only if U4's card names it as a source before this arm
  starts. U4 is a new version, K +1, measured, with its own sample-size rule;
- a GD-1 read or a GD-1 control;
- money on a real or non-probe account.

**What would change this:**
- If a U4 cost-of-record version, measured at the 1d entry hour with today's swap, puts gross/cost at 2 or above, the
  1d+1w unit goes the history-qualification route: screen plus confirm, pre-registered.
- This learning read never qualifies it.

## 8. Code needed before `since` (each with failing tests first; none exists today)

1. **Rules `dense_t2` and `dense_t2_control`** (`goldbot/research/arm_rules.py` + the engine dispatch in
   `goldbot/engine/exploration.py`).
   - Decisions on the fs-v1 1d/1w grid. d0, the target and H come from `dense_labels` (one source; a test ties them to
     `dense_labels.SPEC` and `exit_freeze_hash`).
   - Both sides for the arm; one seeded coin flip per decision time for the control.
   - Owner: implementer. Reviews: quant, code.
2. **Weekend-hold exemption** (per-arm `weekend_hold: true`):
   - the arm is exempt from the `demo_weekend_flat` Friday cut and from the ADR 0043 X3 entry refusal;
   - only for a learning or control row on a demo `probe_only` account, refused at load elsewhere.

   Exits stay automatic and are never gated. Owner: implementer. Reviews: trading-safety, code.
3. **Cost-premise stop** in `goldbot/engine/exploration_learning.py`: kill (d) above, computed from the fills' own
   spread, commission and slippage fields. It fails closed on an unreadable ledger, like the other learning stops.
4. **`counts_toward_reads = false`.**
   - Today a `role: learning` fill is stamped `evidence_class: learning` (the `EVIDENCE_CLASS` role fallback in
     `exploration.py`), but it still counts toward reads: `NOT_EDGE_EVIDENCE` lists only `learning_cohort` and
     `explore_sample`.
   - Needed: a per-arm `learning.counts_toward_reads: false` (and the control's), honoured by
     `telegram/labs.counts_toward_reads`, `research/arm_stops` and every n/posterior/graduation reader.
   - It is not stored per fill today, so it must either be persisted on the record (aux migration) or derived from
     the arm spec at read time. The implementer chooses with the code reviewer.
   - The 300-fill stop keeps counting `admissible` fills, unchanged.
5. **Parity read** (`scripts/research/learning_parity_g1dt.py`): the section 3 item 2 report from the fills and the
   broker M1 bars. Read-only. Prints no mean R or P&L comparison.
6. **Open positions:** 28 + 14 open at once against `icm-probe`'s `max_positions` 24.
   - `demo_unlimited` is true there (ADR 0097 lifts exploration caps). Trading-safety confirms whether
     `max_positions` still binds.
   - If it does, the arm and control run slot-limited. Skipped candidates are journalled as refused for slots, and the
     section 4 counts shrink accordingly.

## 9. Integrity

- Written before any fill exists. The holdout and every research window are untouched: this arm reads only its own
  forward fills and broker bars from `since`.
- The K booking happens before `since`, against the live registry.
- Losers are reported beside winners in the cost and parity tables.

## Sign-off

- Research director: 2026-11-29.
- Quant-reviewer: ruling ALLOWED with conditions (2026-11-29, PR #523 thread); diff check of this card pending.
- Trading-safety: pending (section 8 items 2 and 6).
- Evaluator: not needed for start (no read is a gate); reads the section 3 report at the end.
