# box-learn-v2 closed: no model qualified (2026-12-25)

**Verdict of record.** Round 2 was read once on 2026-12-24 (key `fffef74871c5`, commit 4e9526b5, trials 3487-3503). No cell
qualified, there was no nominee, and rounds 3 and 4 are not booked. 2018-25, test_old and the holdout stay unread by this line.
These are development scores on 2012-17 out-of-fold rows; they do not prove that the strategy has no edge.

| LightGBM with synthetic rows (C1) | Net R a trade | Win rate | Break-even win rate | Verdict |
|---|---|---|---|---|
| 15m | +0.001 | 44.5 % | 44.4 % | NOT_QUALIFIED |
| 1h | -0.008 | 43.8 % | 43.8 % | NOT_QUALIFIED |
| 4h | -0.020 | 42.8 % | 43.5 % | NOT_QUALIFIED |
| 1d | -0.034 | 43.7 % | 47.8 % | report only |

The neural net failed its seed gate in 7 of 8 cells. The eighth (real rows only, 1h) won 71.8 % against 75.5 % needed, -0.051 R.

**Diagnostics** (0 K, run once at 5f6862ce, note `diagnostics-2026-12-25-box-learn-v2-round2.md`). C1 at 15m: gross +0.290 ATR of
T a trade, costs 0.281, net +0.008. The upper half of its predictions did no better than the lower half at 15m (+0.000) and 1h
(-0.037); at 4h it did (+0.132). Neither stop rule fired. The "close 15m before the rollover" configuration was dropped.

**Why it stops.** The research director allowed one last configuration, relabelled with measured stop costs, only if the quant
changed the 1.75 bp charge. The quant did not (`ruling-2026-12-25-box-learn-costs.md`): a two-sided correction by ADR 0064 raises
costs at most 2010-17 prices. By cost constants alone, the ADR 0064 charge would be higher at most 2010-17 prices, so the result is
not explained by an overcharge under that rule. With mean costs the direction reverses at most prices.

**Erratum, DSR.** `history_read.json` uses K 3,585; the quant ruled 3,624 (ruling (b), section 3). No verdict changes: the
largest DSR is 0.0003, and DSR is not in the qualifying rule.

**What was considered next** (research director, 2026-12-25; 0 K, nothing run).
- *COMEX order flow at the break* was the best candidate for new information. It needed a live trade feed matching the history at
  no cost (ADR 0125). A desk check on 2026-12-25 (vendor pages and two web searches, not exhaustive) found none: free sources are
  delayed or end of day, and Databento's live CME plan is listed at 199 USD a month. Not started.
- *Dollar and real-yield state* fails the director's start rule: its card expects 0.01-0.03 R of lift against 0.03-0.09 R of cost.
- *Charging history at today's cost-to-ATR ratio* (ADR 0114, still proposed) improves no ranking and is not a reason to retrain on
  the same inputs. For box entries 2018-25 has been seen by earlier studies, so a fair test needs data recorded after a freeze.

**Reopens on:** a new information source with proven live parity, on a new card.
