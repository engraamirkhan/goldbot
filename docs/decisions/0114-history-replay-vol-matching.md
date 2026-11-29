# 0114: History replay is volatility-matched for every dollar quantity

Status: proposed (principal ML researcher, 2026-11-29; quant rulings H1 on #542 and B1 on #555; decision 1
amended 2026-11-30, rulings 2-4 on #542)

## Context
History-trained filters (sr-v4, H-108) replay live arms on Dukascopy gold from 2010-17, when gold was $1,171-1,662
against about $4,122 in 2026-10/11. The quant measured the gap on decision-time quantities only, with no label read:
- **Stops.** Eight of the nine sr-v4 arms use fixed dollar stops. Copied literally into 2010-17, those stops sat 3-7x
  further away in ATR terms than they do live. Median stop/ATR14 was 6.6-14.1 against 2.0 for the 1m $3 arms, and
  2.5-8.5 against 1.2 for the 5m $4.50 arms (#542, comment 7254557693).
- **Spread.** Rev 4 matched the barriers but left the spread as quoted. 2010-17 spread in volatility units was 3-4x the
  live ratio: median 1m spread $0.24-0.51 against a 1m range of $0.21-0.36, while live it was $0.55 against $1.47. This
  made history cost(x) about 0.6-0.7 R against ĝ of about ±0.1 R (#555, comment 7255152608).

Either gap makes history describe a different trade from the one served. The fitted level shrinks toward 0, the served
keep share collapses, and the history screen and breaker baselines read about 0. Matching only some dollar quantities
can be worse than matching none. For example, scaling slippage alone while the barriers stay in dollars makes net
optimistic by about 0.06-0.08 R a candidate.

## Decision
1. **Every dollar quantity of a history-replayed trade is volatility-matched to the live era:** the barriers (stop
   and target), the slippage prior, the commission and the spread.
   - k(t) = L_tf(t) / L_REF[tf]. L_tf(t) is the median ATR14 of the arm's decision bars over the 60 sessions before the
     decision (point in time). L_REF[tf] is the median ATR14 over every session in the broker stores
     2026-10-01..2026-11-06 (mean of icm and vantage), frozen with its input sha.
   - stop = stop_usd·k, target = target_r·stop. The slippage prior and the commission are multiplied by k.
   - spread_term = k · s_REF[tf] · spread_dec(t) / S60(t). S60(t) is the median decision-time quoted spread over the
     prior 60 sessions. s_REF[tf] is the median broker quoted spread over the same 2026-10-01..11-06 stores, frozen with
     its input sha.
   - The swap stays dated on the decision price. k is computed for every arm. A stop already in ATR or structural units is not multiplied; every dollar quantity is (costs, stop bands, clip edges). Price-level constants such as round-number handles are not distances and stay literal. (Amended 2026-11-30, quant rulings 2-4 on #542, comment 7256401145.)
2. **History reads use the matched net**, net_eq = label_sim_r + (spread_paid_R − spread_term_R realised). The native
   bid/ask net, the literal-dollar rows and Spread_R per arm-year are reported as pre-declared sensitivities and are
   never selected.
3. **The training target is unchanged:** gross r2 R at mid, clipped ±10 R. Live rows use k = 1 and quoted costs, with
   live slippage ub95 = max(0.15, measured per-leg ub95 in the broker cell as of the decision).
4. **Scope.** This binds every history-trained filter or model whose labels or costs are expressed in R from dollar
   quantities: sr-v4 and any successor or other card. A card that departs from it must say so and give its reason
   before any label is read.

## Consequences
- History rows are rebuilt under a new `cost_model_version` (`hr-r2-vm-v2`). The trainers accept only allow-listed
  versions.
- Tests guard it, using decision-time quantities only:
  - median history stop/ATR14 within 25 % of live;
  - median history spread_R within ±25 % of live;
  - a structural-stop arm scales its costs and band but not its stop;
  - band rules run per day at k = 1 give exactly the candidates of one full run;
  - the scaled priors reproduce live cost in R;
  - net_eq differs from label_sim_r only by the spread swap.
- Column counts and other capacity figures are never raised because matched rows have shorter holds and more n_eff.
- What would change this: a measured era-dependent cost that is not proportional to volatility (for example a
  structural change in commission), recorded as its own dated prior with a quant ruling.
- sr-v4 card revisions 4 and 5 apply it (`docs/research/prereg-2026-11-29-sr-v4-history-replay-filters.md`).
