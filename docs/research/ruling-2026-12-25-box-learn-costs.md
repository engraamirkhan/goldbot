# Quant ruling 2026-12-25: execution costs for box-learn-v2

**Signed: quant-reviewer. Not blind: I have seen round 2 and the diagnostics.** To keep them out, every value below comes from a rule or table fixed before round 2: ADR 0064 and `cor-2026-12-02.1`. Anyone can recompute it from constants.

**Outcome: the labels stay as they are, 1.75 bp included. The director's stop condition applies: no round 3.**

The v1 card, which v2 inherits, says the session factors "are frozen into the label hash and never revised". Values below only test whether an exception is justified.

## 1. Stop charge
- ADR 0064 binds new pre-registrations, so it would bind a relabelled round 3 but not round 2. It is silent on old prices.
- **If relabelled: constant dollars, $0.120 Asia / $0.153 London / $0.202 New York**, floor included.
- Reason: fills cover only $3,435-4,145, so no scaling is proven. Slippage rose far less than ATR (elasticity 0.22). Constant dollars is the cautious choice, and the $0.12 floor would override most bp-scaled values at old prices anyway.

## 2. Round trip
- **Undercharged at 2010-17 prices, and must be corrected together with the stop.** Correcting only the stop is refused: it picks the favourable half.
- **Values: constant $0.365 / $0.294 / $0.266, no session factor.** These include the flat commission of about $0.08. The 1.25 / 1.65 / 2.5 factors go, because they already contain stop slippage.

## 3. Gapped stops
**A double count.** Measured overshoot runs from the stop level, so it already includes the gap. In any future label charge the larger of gap and overshoot, not both. It affected 2 of 1,938 demo stops; the 2010-17 rate is unknown. Not a reason to relabel.

## 4. Net effect, corrected minus current ($/oz, before swap; item 3 excluded)

| Price | Exit | Asia | London | New York |
|---|---|---|---|---|
| $1,050 | stop | +0.226 | +0.164 | +0.133 |
| | other | +0.290 | +0.194 | +0.115 |
| $1,287 | stop | +0.167 | +0.100 | +0.058 |
| | other | +0.272 | +0.172 | +0.081 |
| $1,900 | stop | +0.016 | -0.066 | -0.138 |
| | other | +0.228 | +0.114 | -0.007 |

**Higher at $1,050 and $1,287, mixed at $1,900.** Stop exits become cheaper only above about $1,965 / $1,656 / $1,468. The 2010-17 median price is $1,287.

**This depends on using upper bounds, as ADR 0064 requires.** With measured means, stop exits would be about equal at $1,050 (-0.03 to +0.02), 0.04-0.10 lower at $1,287 and 0.19-0.30 lower at $1,900. Choosing means now, with the results known, is refused.

## 5. Consequence
- **No legitimate reason to relabel.** The premise of a several-fold overcharge holds at $4,000, not at training prices. Under the binding rule, costs rise for most rows.
- **The line stops.** The 4 rows are not booked; test_old and 2018-25 stay unread by this line.
- **Round 2 stands: no cell qualified**, under its frozen costs. No re-score. Add to the record: "By cost constants alone, the ADR 0064 charge would be higher at most 2010-17 prices, so the result is not explained by an overcharge under that rule. With mean costs the direction reverses at most prices."
- The owner should be told plainly that training stops here, and why.

**A gap to record.** Gold's 15m ATR is now about $7.6, against $1.47 in 2010-17, so today's costs are a much smaller share of a move than these labels charge. Charging history at today's cost-to-ATR ratio is a fair question for a *new* line, fixed before any result. Adopting it here would be choosing costs after seeing the answer.

**Would change this ruling:** an error in the pinned table, or 2010-17 broker fills.

## Verified
- Session stop means and bounds, recomputed from the report's fill file: match within $0.002.
- The New York 15m-4h bound ($0.893), the pinned table's cells, 2010-17 prices and Dukascopy spreads, and the table above.

## Not verified
- How the fill file was built from the raw ledger, including exclusions.
- The elasticities, the $1.47 historical ATR and the 2-of-1,938 count.
- Commission against a broker statement.
- Real-money slippage, 1d stops, and any 2010-17 ICM cost.
