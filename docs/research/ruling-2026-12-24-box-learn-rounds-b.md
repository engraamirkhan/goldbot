# Quant ruling 2026-12-24 (b): box-learn-v2, four points before round 3

**Signed: quant-reviewer. Not outcome-blind: I read round 2's results. No new score computed.**

Checked: worktree 4e9526b5, origin/main 339d3a42, booked registry copy (`research_registry-1224c.jsonl`), read ledger.

## 1. K per round
**Premise true.** `k_cells` (`box_learn_model.py:1412`) always adds `rules`. Booked 17 of 52, so 35 are left; 17 + 17 leaves 1.

**Ruling: the cap stays 52.**
- Rounds 3 and 4 book no `rules` row and compute no combination table: at most 16 rows each, with 3 kept for test_old (16 + 16 + 3 = 35).
- Before the freeze, `k_cells` omits `rules` from round 3 and the harness skips `_rules`. Tests: a two-configuration round has 16 cells; no rules file is written.
- C1 as comparator costs 0 K only from round 2's saved decisions (sha256 checked). A refit that is not bit-identical is a new configuration.
- **Recommended round 3: LightGBM only, at most 2 new configurations, 8 rows.** The NN failed its gate in 7 of 8 cells. In the eighth (C0, 1h) it kept 99 % and lost 0.12 ATR a trade.

**Reason:** nothing loosens, and the round 2 table returned 0 rules. Raising the cap to 53 or 54 would be a loosening; refused.
**Would change it:** a table given its own row by dropping a cell.

## 2. Diagnostics
**With results attached: allowed at 0 K**, once the list and how each item is read are committed. Only cells already scored; report all of them:
1. Net split into gross, spread, slippage + commission, and swap.
2. Predicted against realised net, by prediction decile, per T.
3. Exit status: share and mean net.
4. Net by year and by side.

**Refused:**
- Outcomes of the 7 gate-failed NN cells. They were withheld by rule.
- Results by feature, MFI state, session, hour or template.
- Any "what if" policy (threshold, filter, other stop or exit). That is a new configuration: one row per learner x T.

**New configuration:** any change to features, menu, loss, weights, hyperparameters, threshold, seed averaging or training rows, whatever prompted it. At most 2 a round. The card names the diagnostic behind each.

**Outcome-blind work costs 0 K: confirmed, with two corrections.**
- Cost in R uses the planned stop and full-hold swap on all candidates. The JSON's `cost_r` covers filled kept trades, so it depends on the path.
- Seed spread means decisions only. Spread of *results* across seeds is a read.

**Reason:** learn is spent, so this cannot bias test_old, but it makes development scores more optimistic.
**Would change it:** any use of 2018-25, test_old or the holdout. Refused.

## 3. DSR's K
**3,624.** The registry's effective count is 3,546. Each of the two booked `rules` rows (`k_eff` 40) adds 39; the code adds 39 once. My earlier ruling kept v1's rows with no refund.
- Leave `history_read.json` as it is and record the correction in an erratum.
- Set `k_eff_extra` to 78 for round 3.
- **Effect: none on verdicts.** The largest DSR is 0.0003, and DSR is not in the qualifying rule.

**Would change it:** a ruling refunding unread rows. I would not sign one.

## 4. Booking in 2027Q1
**Premise partly true.** Main has cap 20 and reserve 8, so 12 are open. But round 2's booking script calls plain `check_budget`, which ignores the reserve: **16 rows would pass** by taking reserved slots.

**To book on or after 2027-01-01 (UTC):**
- card frozen and quant-signed; rehearsal done at the read's commit;
- fresh registry count;
- the evaluator books through `check_budget_reserved`.

**8 rows need no settings change** if Q1 is otherwise unused. A 16-row round does. ADR 0099 gives that change to the release-manager, in one commit:
- override 250, with its owner-decision path;
- reserve 0 in settings and in `preregistration-2027Q1.yaml`, rows and slots marked withdrawn, the .md dated;
- the tests that pin 20 and 8.

RD and quant first re-sign the item table; most items are closed.

**Loosening?** The working limit rises from 12 to 250, but the owner's decision is already recorded, so applying it is not a new one. Going above 250, or booking through plain `check_budget`, would be. The ADR's withdrawal was due before 2026-12-14 and main does not show it; date it truthfully.

**Would change it:** other Q1 bookings, or an owner decision lowering the quarter.

## 5. LightGBM seed gate
**Yes, binding from round 3.** Its fit has no row or feature sampling, so changing only the fit seed tests almost nothing. The randomness is in stability selection.
- Rerun selection and fit with 5 seeds, at the NN's thresholds (0.80 / 0.60 / 0.50), before scoring.
- Score only the original seed's fit. Averaging seeds is a new configuration.
- Failure on a T is NOT_READY there; K stays booked.
- 0 K. Round 2 is not re-judged.

**Reason:** it only tightens.
**Would change it:** nothing after the freeze. Thresholds never move after a gate result.

## Not verified
- The live registry; I used the booked copy.
- Any Q1 plans of other lanes.
- How much LightGBM selection varies by seed.
- The evaluator's validity finding, beyond the ledger's started, scoring and verdict rows.
