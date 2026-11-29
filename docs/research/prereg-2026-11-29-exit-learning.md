# Pre-registration: `xl-v1`, learned exits and stops (deep exit heads) on history replay, served on demo (H-110)

Principal trade-management (exits) researcher, 2026-11-29. Written **before any exit-learning label, fit, score or
outcome statistic exists**. The only data behind it:
- the outcome-blind history-replay counts of PR #535 (`~/tmp/hr-counts-1129/`, counts and timestamps only);
- the n_eff, live rates and embargoes already published in the sr-v4 card (H-108, `prereg-2026-11-29-sr-v4-history-replay-filters.md` §3);
- recorded reads, seen before writing and disclosed here: the H-82 exit screen (`hb-exits-screen-2026-11.md`), H-80's
  R2 read (`hypotheses.md` A16), and the H-104 closure record (§13 of `prereg-2026-11-28-zoo-v2-dl.md`, PR #521),
  including its post-hoc 1d+1w convexity note.

No new outcome statistic was computed. Every power figure below is arithmetic on counts, plus one planning value for
the paired standard deviation that is derived from the H-82 read and stated as an assumption.

**Owner directive of 2026-11-29 (relayed by the orchestrator), applied in this revision.** Every decision is deep
learned, exits, stops, targets and trailing included. The learned policy is therefore a pair of **deep exit heads**
that read the **shared pretrained encoder** of the ML lane's card (`prereg-2026-11-29-deep-policy.md`, branch
`research/deep-policy-card`, written in parallel; interface in §4). A discrete bracket menu is kept **only** as the
fallback (`M`) and as the control twin (the frozen bracket). Everything else (windows, K, demo serving with an explore
share, harm rollback, the stop cap) is as the task set it.

**Status: proposed.** The quant-reviewer signs before any label is read. Trading-safety reviews the engine hook (§9)
and the hard constraint (§3) before Phase B. Real money, sizing, risk limits and live unlock are untouched. The card
books **K 27** at fit (§10).

## 0. Answer first: what can learn with power, and what cannot

### 0.1 Why exits are hard to learn (the prior, stated before anything else)

1. **Optional stopping.** If the mid price after entry is, to first order, a martingale, then every stopping rule has
   expected gross 0. That covers every stop, target, trail, break-even and time exit. An exit policy can then gain
   only three ways:
   - (a) through cost terms: fewer stop overshoots, less swap, and the cost per R of the stop it picks;
   - (b) through real path dependence after the entry: momentum or reversion conditional on the state;
   - (c) through **de-leveraging**: a wider stop, sized by the RiskGate to the same £ risk, shrinks a losing arm's
     loss per trade. That is sizing, not exit skill, and §5 removes it from the reward.

   This is the H-104 §5 F4d argument, and Kaminski & Lo (2014) make the same point for stop-loss rules.
2. **Our own record agrees.**
   - **H-82** (2026-10-30, 337,341 history entries of the S5/Z4/Z6/Z7 scalp families, 2010-17): wider targets and
     time-only exits changed net R by **less than 0.01 R** against a random-entry control, with a 90 % CI width of
     about ±0.001 R. FAIL on all five variants. It was a null, not a lack of power.
   - **H-80**: the runner exit beat the fixed 2 R exit by +0.039 R in discovery and **failed R2 on 2018-25**
     (−0.018 R, t −1.12).
   - **Unconditional exit variants on these entries are retired** (§13).
3. **What is new here** is *conditional* exits: the bracket and the in-trade action are chosen from the state at that
   moment, through a pretrained encoder pooled across arms, instruments and timeframes. H-82 and H-80 tested one
   bracket for all trades. **Prior that any arm's exit head passes the forward promotion rule (§8) by 2027-06-30:
   about 7 %.** **Prior that the pooled head is HARMFUL on history: about 25 %.** Selecting an argmax over 60
   actions on a near-null surface is where a winner's curse lives. §6 adds a serving margin and the menu fallback
   for that reason.

### 0.2 Counts and power (decision × arm × timeframe)

**Inputs.**
- n_eff is the sr-v4 §3 learn n_eff (D-12-xt ρ binding), and the OOF n_eff is half of it.
- The paired sd σ_Δ is the per-candidate sd of R0(policy) − R0(frozen), in leverage-neutral R (§5).
- **Planning σ_Δ = 0.5 R.** It comes from H-82's read: day-block SE about 0.0004 R on 337k pairs, so the
  per-pair sd is ≤ 0.5 R even at a DEFF of 5. **0.8 R and the ADR 0085 floor of 1.2 R are shown beside it.**
- Power = Φ(δ·√n_OOF / σ_Δ − z), one-sided.
  - Per arm: Holm rank 1 over the card's 27 cells, z = 2.90.
  - Pooled: z = 2.13 (3 pooled reads).

**History screen power, entry-time bracket head X1 (stop × target × hold), per arm.**

| Arm | tf | learn rows | learn n_eff | δ +0.03 R, σ 0.5 | δ +0.05 R, σ 0.5 | δ +0.05 R, σ 0.8 | δ +0.05 R, σ 1.2 | live candidates/day |
|---|---|---|---|---|---|---|---|---|
| Z1P | 1m | 28,677 | 5,735 | 0.62 | 0.99 | 0.67 | 0.25 | 6 |
| Z2P | 1m | 28,837 | 6,183 | 0.67 | 1.00 | 0.72 | 0.28 | 12 |
| Z9D | 5m | 15,364 | 5,310 | 0.58 | 0.99 | 0.62 | 0.23 | 6 |
| Z10D | 5m | 14,988 | 5,435 | 0.59 | 0.99 | 0.64 | 0.23 | 7 |
| Z5P | 5m | 13,964 | 5,318 | 0.58 | 0.99 | 0.63 | 0.23 | 5 |
| Z3D | 5m | 13,597 | 4,060 | 0.42 | 0.95 | 0.47 | 0.15 | 25 |
| S1B | 5m | 9,220 | 4,338 | 0.46 | 0.96 | 0.50 | 0.17 | 7 |
| S1A | 5m | 4,675 | 2,815 | 0.26 | 0.80 | 0.29 | 0.09 | 7 |
| RBR15 | 15m | 13,602 | 1,850 | 0.14 | 0.56 | 0.16 | 0.05 | 13 |
| **Pooled (9 arms)** | | **151,935** | **≤ 41,044** | **1.00** | **1.00** | **1.00** | **1.00 (0.93 at δ 0.03)** | **88** |

**The pooled n_eff is an upper bound.** The arms share session days. If they were perfectly correlated within a day,
the pooled n_eff would fall to the largest arm's (6,183). Power at δ +0.03 R would then be 0.89 at σ 0.5 and 0.23 at
σ 1.2. The evaluator recomputes the day-clustered pooled n_eff label-free (H-104 evaluator finding 1) before the read.

**In-trade head X2 (hold, close, break-even, tighten-trail).** An action can differ from "hold" on only a share q of
episodes (break-even only when in profit, trail only after a move). σ_Δ ≈ 1.5·√q, the H-104 Q3 form, used for
planning only.
- **Pooled:** power 0.91 at δ +0.02 R and q 0.3; 0.72 at q 0.5.
- **Per arm:** below 0.5 for every arm at δ ≤ +0.03 R. Per-arm X2 reads are therefore **descriptive plus the HARMFUL
  veto only**.

**Verdict, decision by decision.**

| Decision | Learns with power? | How it serves |
|---|---|---|
| **Stop distance, target multiple and time exit, chosen jointly at entry (X1)** | **Yes, pooled. Per arm, yes for the seven 1m/5m arms at δ ≥ +0.05 R** (power 0.95-1.00 at σ 0.5). S1A is marginal (0.80). **RBR15: no** (0.56) | X1 deep head, per arm unless HARMFUL |
| **Trailing, break-even and early close, in trade (X2)** | **Pooled only** (0.72-0.91 at +0.02 R). Not per arm | X2 deep fitted-Q, per arm unless HARMFUL |
| Stop distance alone, unconditional | Powered but already NULL. It is retired, as H-82 retired targets and time exits | never re-tested |
| Partial exits | **Not learned.** A real-money account at the minimum 0.01 lot cannot split a position. It would add an action dimension with no deployable path | excluded |
| 1d and 1w exits | **No.** RBR15 has 476 learn candidates at 1d and 10 at 1w. RB1H and F1A are dropped (sr-v4 §12). The 1d+1w convexity note is post-hoc and take-all | excluded; it needs its own card (H-104 route U4) |
| Any **edge** claim from history | **No.** S0-3 still binds: the gold confirm holds 149 graded days, and test_old holds none at 15m and slower (H-104 §3) | history is a seen screen only |

### 0.3 Deep heads vs a contextual bandit vs RL-X1 (item 1 of the task)

- **History gives full feedback.** Every bracket's and every in-trade action's outcome is computable exactly from the
  1m path (RL-X1 ruling R7). A contextual bandit (for example LinUCB, Li et al. 2010) learns from the one arm it
  pulled. **On these exits it discards 59 of 60 outcomes per candidate.** It is the wrong tool for learning exits.
  Exploration is kept for one thing only, the fill-vs-replay check (§7), because broker execution is the one thing
  bars cannot show.
- **The cross-fitted menu `M`** (6 brackets per arm, chosen on training folds) is the honest low-variance procedure.
  Under the directive it is the **fallback**, not the plan.
- **RL-X1 (`rlx1-v1`, ridge on a fixed quadratic basis, T2 shield)** is kept as **X2's non-deep baseline C**. Every
  deep model must beat its gradient-boosted or tabular baseline out of sample after costs, or it is not deployed (ADR
  0106 §3).
  - H-104 closed it UNTESTABLE for an *edge read* (S0-3), not for a learning-class serve.
  - Its population then was dense zero-gross T2 entries, where by §0.1 it cannot pay. Here the population is the
    arms' own entries (gross +0.038 R, sr-v4 §0).

## 1. Card

| Item | Value |
|---|---|
| Config | spec `xl-v1`; heads X1 (entry-time bracket) and X2 (in-trade fitted-Q), both deep, both reading the shared encoder `E` (§4); fallback `M`; baselines C-X1 (LightGBM per action, fixed parameters) and C-X2 (`rlx1-v1`); gold only, Dukascopy XAUUSD 1m replay |
| Arms × tf (native only) | Z1P 1m, Z2P 1m, Z9D 5m, Z10D 5m, Z5P 5m, Z3D 5m, S1A 5m, S1B 5m, RBR15 15m: the sr-v4 nine. RB1H and F1A are excluded for the sr-v4 §12 reasons |
| Economic reason | The arms lose to cost (gross +0.038 R, cost 0.074 R). A state-conditioned exit can cut stop overshoot and swap, and can exploit short-lived drift after these specific entries (the arm has selected a state the unconditional H-82 test averaged over). It cannot create gross on a martingale path (§0.1) |
| `research.yml` inputs | new block `research.exit_learning_v1` holding §11, with tighten-only validators |
| P4 screen expectation | X1 pooled: NULL or small positive (|Δ| < 0.02 R), most of it cost avoidance. X2: NULL. HARMFUL possible on RBR15 and S1A (low n_eff) |
| Gates | history reading rule §6; serving §7; promotion §8; kill §9 |
| Trial cost | **K 27** (§10); about 2-4 h of ops-VM CPU (5 seeds × 4 folds × 2 heads, small MLPs); no spend |
| Aims (ADR 0106) | aim 2 (protect capital: stops only tighten, cap-bounded, fail to the frozen bracket); aim 5 (adapt without a human: weekly refit, auto-rollback); aim 7 (point in time) |
| Owners | exits researcher (card, report); ml-researcher (the encoder interface §4, training code review); data-engineer (r2 rows with 1m paths, branch `data/history-replay-rows`); implementer (§12); trading-safety-reviewer (§3 and the hook); quant (signature); evaluator (reads) |

## 2. Windows (asserted in code)

- **Learn only.** Decisions **and the horizon end of every lattice action** must fall in 2010-01-01..2017-12-31
  23:59 UTC. The horizon of an action is up to 2 × the arm's H (§5), so the guard is on the **longest** action's
  horizon, not the frozen one.
- A raising check that is not an `assert` (as #535's `WindowBreach`) fires on any row, episode or embedding request at
  or after 2018-01-01, or before 2010-01-01.
- Tests:
  - a candidate decided 2017-12-29 whose 2×H action would end 2018-01-02 raises;
  - a 2018 row raises;
  - an encoder call for a 2018 bar raises.
- **Never touched:**
  - learn_old 2003-05;
  - test_old 2006-02..2009-12, which is never fit, tuned or used for stopping (R-d);
  - confirm 2018-01..2025-09;
  - 2025-01..09;
  - the **holdout 2025-10-01..2026-09-30, which stays sealed**. No read, score, refit or tune touches it.
- Tier: rows in an r11-v2.1 C/F/P month are dropped, and the count is reported.
- **Folds:** expanding years, OOF 2014, 2015, 2016, 2017; each trains on 2010-01-01..(year − 1)-12-31.
  - **Purge:** on the longest action's horizon.
  - **Embargo:** the sr-v4 per-arm days, doubled for the 2×H actions: Z5P 2, Z1P 4, S1A 4, Z9D 6, Z10D 6, Z3D 6,
    Z2P 8, S1B 8, RBR15 10.
  - **The encoder fold used for an OOF year is the encoder fitted on that fold's training years only** (§4 I-3).

## 3. Hard constraint: a learned stop is never wider than the RiskGate's per-trade risk cap (trading-safety co-signs)

These hold in code, are tested, and cannot be relaxed by any learning version:

| # | Constraint | Enforcement |
|---|---|---|
| HC1 | The initial stop distance d satisfies **volume_min × risk_per_lot(d) ≤ max_risk_per_trade × equity** (× `SIZE_DOWN_RISK` in a size-down stage; and ≤ the pilot's `max_risk_per_trade_abs` where a pilot is set). This is the **1 % per-trade maximum at the minimum lot, never the demo `free` exception.** ADR 0097 lets an unlimited demo account take the minimum lot whatever its risk. The exit head may **not** use that exception: it is stricter than the RiskGate on demo | A new **read-only** `RiskGate.max_stop_distance(intent, st)` uses the same `sizing` arithmetic as the `min_lot_exceeds_risk` branch. Lattice actions with d > d_cap are **removed before scoring**. The RiskGate still checks the intent as today. No limit is loosened |
| HC2 | 0.75 × frozen stop ≤ d ≤ 2.0 × frozen stop, and d ≥ 1.5 × the 1,440-minute median 1m TR (the xt-v1 floor) | lattice definition §5; config validator (tighten-only) |
| HC3 | **In trade, a stop only moves toward the price.** For a long the new stop ≥ the current stop; for a short ≤. Break-even and trail are ratchets. The server-side stop is set at entry and is never removed | the engine modify path raises on a widening request from any learned action: the order is not sent, an `exit_policy:widen_refused` incident is logged, and the current stop stands. Test: every X2 action on a synthetic path |
| HC4 | Size is never touched. The lot comes from the RiskGate on the chosen stop. The reward is leverage-neutral (§5), so the head gains nothing by widening the stop to shrink the bet | `Intent` carries the chosen stop. No size field is written by `xl-v1` |
| HC5 | The time exit is always present: hold ≤ 2 × the arm's H. X2 can only shorten it (close) | lattice and executor |
| HC6 | **Demo only.** The `exit_heads` flag is refused at account load off demo. Non-demo accounts always use the frozen bracket | test: a non-demo account with `exit_heads: true` never applies a learned bracket and raises a WARN |
| HC7 | Exits are never gated by a human. A model failure falls back to the frozen bracket, **never to no stop** | executor default; test with the model missing, stale or raising |

On today's demo (£10,000, 1 % maximum) d_cap is about $127 per 0.01 lot. The lattice ceiling of 2 × the frozen stop
($6-12 on the scalp arms, at most $80 on RBR15) binds first. On a £20 real-money account d_cap would be about $0.25.
This is one more reason real money is excluded (HC6).

## 4. Interface with the ML lane's deep-policy card (shared encoder; their card owns it)

This card owns the **exit and stop heads**. `prereg-2026-11-29-deep-policy.md` owns the **shared encoder** and the
**entry and size heads**. The contract below is what this card requires. If their card states it differently, the
stricter reading binds and both cards cite it.

| # | Requirement on encoder E |
|---|---|
| I-1 | `E.embed(instrument, tf, t) -> z ∈ R^d` (d as their card freezes it; SEQ-1's bottleneck is 8, ADR 0107 point 0). It is causal, as-of `available_utc`, and **outcome-free pretrained** (ADR 0107 point 0). An encoder trained on labels or barrier outcomes is refused by this card |
| I-2 | It must be callable at **every bar close inside an episode** (the in-trade states of X2), at 1m, 5m and 15m, not only at decisions |
| I-3 | Refit per outer fold on that fold's training years (2010..year − 1), with the same OOF years 2014-17. The exit heads for OOF year y use encoder fold y only. The served v0 uses the encoder refit on all of 2010-17 |
| I-4 | **Frozen inside the exit heads.** No gradient flows from X1 or X2 into E in v0. End-to-end fine-tuning is a new spec and new K. That keeps the encoder's K and leakage separate from this card's |
| I-5 | Pooled across arms, instruments and timeframes, which is where the power comes from. The exit heads also pretrain their trunk on pooled **dense** xt-v1 episodes (§5) |
| I-6 | Versioned by sha, carried in every exit-head manifest. If the encoder sha changes, the heads are refit before they serve (pre-serve check §7) |
| I-7 | If E fails its own card's leak suite, seed stability or parity, the deep heads do not serve, and the fallback `M` serves (§7) |
| I-8 | The size head (theirs) and the exit heads (here) never train on each other's outputs. The exit reward is leverage-neutral (§5), so the two do not double-count de-leveraging |

## 5. Model, actions, reward and capacity

### Leverage-neutral reward (applies to every head, baseline and read)

**R0** = the trade's r2 net P&L at the **frozen bracket's lot**, divided by the frozen stop's $ risk at that lot.

- It is computed on the 1m mid path with the arm's entry (the first 1m bar after the decision close) and side-aware
  quotes.
- **Charged at the D-3 cost of record:**
  - `srv3-cost-` prefix, ub95 slippage, the worse broker;
  - the round trip;
  - stop overshoot on a stop exit;
  - the swap of every rollover crossed.
- `costs=None` and any other cost version are refused in a read.
- Clipped at ±10 R0.

A wider stop at the same lot risks more and is charged for it. The head cannot win by shrinking the bet (HC4). The
fill rules are the xt-v1 mechanics (`behaviour_sha` b68e2f7b...): a gapped stop fills at the open, a gapped target at
the target, a both-touch minute is a stop, and trail and break-even act from the next minute.

### X1, entry-time bracket head

Actions: a lattice of 60 brackets, relative to the arm's frozen bracket (stop s0, target t0, hold H0):

| Dimension | Values |
|---|---|
| Stop | {0.75, 1.0, 1.5, 2.0} × s0, minus any value above d_cap (HC1) |
| Target | {the arm's own target (S1A: VWAP), 1 R, 2 R, 3 R, none} |
| Hold | {0.5, 1, 2} × H0 |

- The frozen bracket is in the lattice.
- Inputs:
  - z (encoder, d ≤ 16);
  - an arm embedding (dim 4);
  - side;
  - cost(x) in R0 (decision-time only, never a realised leg, PR #461);
  - s0 / ATR14_tf;
  - ATR ratio 14/100;
  - minutes to the session end;
  - the next rollover in minutes.

  That is ≤ 29 inputs, inside the 40-feature cap.
- Output: Q̂(x, a) for all 60 actions.
- Network: an MLP with 2 hidden layers of width 32, ReLU, dropout 0.1, weight decay 1e-3, and 5 seeds. The serving
  score is the seed mean.
- **Trained in two stages per fold.**
  - (i) The trunk pretrains on **pooled dense xt-v1 episodes**: every graded instrument, 15m-4h, A/A-consistent, that
    fold's training years. The lattice is expressed in d0 multiples (T0-T7 are its sub-lattice).
  - (ii) Then the trunk and head train on the 9 arms' candidates.
- The arm-specific parameters (the arm embedding: 9 × 4 = 36) stay under the Riley bound at the pooled fold n_eff
  (about 48 parameters at n_eff 20.5k, 430 per parameter).
- **Early stopping is hand-written on the objective of record** (mean R0 of the greedy action on the last training
  year), as ADR 0107 point 1 requires. Patience 5 and max epochs 60 are fixed now. best_epoch is recorded per seed and
  fold. No library early stopping and no other metric.

### X2, in-trade deep fitted-Q (neural RL-X1)

Actions at each bar close after entry:

| Action | Rule |
|---|---|
| hold | |
| close | at the close |
| break-even | once, only while in profit (`close_r > 0`), as `rl_exits` |
| tighten-trail k | k ∈ {1, 2} ATR_tf behind the best exit-side quote, ratchet only (HC3) |

- The shield is X1's chosen bracket (stop, target, hold), which always stands.
- Features:
  - z at that bar;
  - the 7 `rl_exits.FEATURES` (`t_frac, close_r, mfe_r, mae_r, be, range_r, next_swap_r`);
  - the arm embedding;
  - side.

  That is ≤ 28 inputs.
- Network: Q is an MLP (2 × 32, the same regularisation) refit at each of the 30 fitted-Q iterations, warm-started.
  The finite horizon has no discount.
- The pretraining stage uses pooled dense T2 episodes (RL-X1's own population) before the arm episodes.
- Full feedback: every allowed action is replayed from bars, so no importance weights are needed.

### Baselines and fallback (fixed now; no grid)

| Name | What | Serves? |
|---|---|---|
| C-X1 | LightGBM regression of R0 per lattice action on the same non-z inputs (fixed: 200 trees, depth 3, lr 0.05, min_leaf 200) | **never**: an ADR 0106 §3 comparator |
| C-X2 | `rlx1-v1` as coded (ridge 1.0, quadratic basis, 30 iterations), with the tighten-trail actions added | **never**: comparator |
| M | per arm, 6 brackets {frozen; stop 1.5×; target 2 R; target 3 R; no target at H0; hold 0.5 × H0}. On each fold's training years, pick the best mean R0; serve it OOF only if its training-fold margin over frozen is ≥ 0.02 R0, else frozen | **fallback only** (§7) |
| Frozen | the arm's bracket in `config/exploration_arms.yaml` (for example Z1P stop $3, target 1.5 R, 15 bars) | the **control twin** |

**Serving margin (anti winner's-curse, fixed now).** X1 serves its argmax â only if Q̂(â) − Q̂(frozen) ≥ **0.02 R0**.
Otherwise it serves the frozen bracket. X2 departs from hold only if Q̂(a) − Q̂(hold) ≥ 0.01 R0.

## 6. History reading rule (written before any label; a seen screen, never evidence)

Per head (X1, X2, M) × arm, on OOF 2014-17. Day-block bootstrap: 10,000 draws, mean block 5 days, seed 20261129.
**Δ = mean over candidates of R0(policy) − R0(frozen)**. The pooled read is reported beside it.

| Verdict | Rule | Consequence |
|---|---|---|
| **HARMFUL** | Δ has a one-sided 95 % upper bound < 0 | not served on that arm; K stays booked |
| **SCREEN-POSITIVE** | **all** of: Δ ≥ +0.03 R0 with one-sided 95 % LB > 0 (Holm over the 27 cells, gating); **DiD ≥ 0**, meaning Δ minus the same policy's Δ on random entries (±60 min, same day, the H-82 construction) is ≥ 0, so the gain is not direction drift; Δ ≥ 0 at 2× cost (every term doubled, policy not refit); **deep beats its C baseline on point Δ** (ADR 0106 §3); Δ beats the shuffled-state control; Δ ≥ 0 in ≥ 3 of 4 OOF years; ≥ 100 OOF candidates whose action ≠ frozen, over ≥ 30 days | served; **the only class that may enter confirm** (§8) |
| **NULL** | anything else | served (learning class), unless deep loses to C, in which case `M` serves on that arm |
| **ABSTAIN** | fewer than 100 OOF candidates with action ≠ frozen | the frozen bracket in effect, so nothing to serve; reported |

**Every read reports:**
- Δ split into the path term and the cost-avoidance term (round trip, overshoot, swap). A pass whose path-term CI
  holds 0 is labelled **cost-avoidance-led**.
- The action histogram, and the share of candidates with action ≠ frozen.
- MFE/MAE per action, and the R0 distribution (deciles).
- The share of the best 10 % of days' moves captured, against the frozen bracket.
- Per-year Δ, and seed sd. Seed sd ≥ 0.025 R0 is INCONCLUSIVE, which counts as NULL.
- £ a day at 0.01 lot.
- The losers next to the winners.

**Training report** `docs/research/xl-v1-training-report.md` (descriptive, never a selector).

## 7. Demo serving, control twin, explore, retraining and rollback

**Scope.** Demo accounts only (HC6). The trades of the sr-v4 learning arms `<ARM>V4` (§6 of that card) **and nothing
else**. The exit heads ride on trades that sr-v4 sends. Other demo arms keep their frozen exits. Extending scope is a
new card.

**Per sent trade (assigned by hash of candidate_id before the RiskGate, propensity logged):**

| Share | Bracket | Role |
|---|---|---|
| 0.20 | the frozen bracket, no X2 | **control twin** (fills under the frozen exit, for the fill check and the realised record) |
| 0.08 of all (0.10 of the remainder) | a uniform draw from the feasible lattice (HC1-HC2), with X2 hold-only | **explore**: fill-vs-replay coverage of every action, propensity 0.10 / \|A_feasible\| |
| 0.72 | the served head's action: X1 (+ X2 in trade), or `M` / frozen per §6 | learning class |

- Explore orders pass the RiskGate at the normal size. They count toward every cap, halt and money stop, and are
  excluded from edge reads.

**Phases** (event-driven; **earliest dates** are in §10).

| Phase | What |
|---|---|
| A, shadow | v0 heads score **every forward replay-only candidate** of the nine arms (about 88 a day). The forward counterfactual R0 of every lattice action is computed from broker 1m bars. **The harm and promotion reads use these full-information replay counterfactuals, not fills, so they do not wait on trade volume.** The forward clock starts here |
| B, serve 15m | RBR15V4 trades on icm-probe, once sr-v4 Phase B is live, after the trading-safety review of the hook (§12) and the serving ADR. icm-demo follows 7 days later if there is no widen-refused incident, no executor error and the fallback share is < 5 % |
| C, serve 1m/5m | the 8 scalp arms, on sr-v4 Phase C (F3 met per cell), and on the X2 executor's p95 decision latency ≤ 2 s at 1m (measured in Phase A) |

**Fallback chain** (automatic, logged):

| Condition | What serves |
|---|---|
| deep head served | normal |
| the deep head is HARMFUL, loses to C, its encoder fails I-7, or the encoder is not delivered by **2026-12-07** | `M` on that arm |
| `M` HARMFUL, or no model | the frozen bracket |

When the encoder lands, the deep head replaces `M` through the pre-serve check. The fallback never fails to "no stop"
(HC7).

**Retraining (learning versions, demo only, 0 K).**
- Weekly, Sunday after the 21:00 UTC cutoff: 2010-17 history plus every resolved forward candidate, with forward rows
  up-weighted by `LIVE_UPWEIGHT` = 1 + 2·2^(−age/13 weeks).
- Spec, lattice, inputs, network and regularisation are unchanged.
- Every version gets a sha over the body, training manifest, encoder sha and cost version, plus a lineage row.
- **Pre-serve check:**
  - deterministic artifact;
  - parity on the last 500 vectors;
  - the action ≠ frozen share within ±50 % of the parent's;
  - zero lattice actions beyond d_cap after filtering (HC1 test on live equity).

  Otherwise the parent stays.

**Harm and rollback (anytime-valid).** These are predictable plug-in empirical-Bernstein confidence sequences
(Waudby-Smith & Ramdas 2024; Howard et al. 2021), α 0.05. Per-day sums, rows clipped ±10 R0. They run on **every
forward replay candidate**, from Phase A onward, so they need no fills.

| Test | Statistic | When it fires |
|---|---|---|
| **H-child** | d = R0(child action) − R0(parent action); only disagreeing candidates contribute | upper bound < 0: **rollback to the parent at the next decision**; the version is quarantined, logged and posted |
| **H-v0** | d = R0(v0 action) − R0(frozen) | upper bound < 0: the head is **suspended on that arm**, the next fallback serves, and v0 keeps shadow-scoring |

**Detection (80 %, σ_Δ 0.5 R0, DEFF 1.3, pooled 88 candidates a day):**

| Harm | Candidates | Days |
|---|---|---|
| −0.10 R0 | about 500 | about **6** |
| −0.05 R0 | about 2,000 | about **23** |
| −0.10 R0 on RBR15 alone | about 500 | about 38 |

At σ_Δ 1.2 these become 33 and 130 pooled days. A simulation test asserts the false-alarm rate is ≤ α at any stopping
time, and that an injected −0.10 R0 is detected.

**Fast label-free guards** (each reverts to the frozen bracket at once):
- the action ≠ frozen share over the trailing 50 trades is outside [0.25×, 4×] of v0's 2017 share;
- any widen-refused incident;
- an executor error;
- a model stale by more than 2 bars.

## 8. What counts as evidence, and what never does

**The evidence object** is the frozen v0 of each head × arm. Its K is booked once (§10). It is read on forward replay
candidates decided after its Phase A activation. Learning versions serve but are never evidence. A learning version
replaces v0 as the evidence object only through ADR 0106 §6, in a new card at K +1.

**Promotion, continuous and anytime-valid. Every item must hold:**

| # | Condition |
|---|---|
| P1 | ≥ 30 calendar days since activation; ≥ 500 forward candidates with action ≠ frozen, over ≥ 10 days; ≥ 50 control-twin fills |
| P2 | An e-process for Δ > 0 rejects under **e-BH at q 0.10 over all 27 registered cells**, served or not (Wang & Ramdas 2022) |
| P3 | Point Δ ≥ +0.03 R0; DiD vs random entries ≥ 0; deep ≥ C on the same rows; path term reported, and a cost-avoidance-led pass is labelled as such |
| P4 | Fill check: on served, explore and control-twin fills, mean(fill R0 − replay R0) per action group has a 90 % CI holding 0 or above −0.05 R0. Otherwise P2-P3 are re-read on fills with IPW |
| P5 | ADR 0106 §2 sizing: the served trades at ≤ 1 % risk never breach 2 % daily and stay under 15 % drawdown |

**Forward power (σ_Δ 0.5, e-BH lone).**

| True Δ | Candidates | Pooled days |
|---|---|---|
| +0.05 R0 | about 2,600 | about 29, so the 30-day floor binds |
| +0.03 R0 | about 7,200 | about 82 |

At σ_Δ 0.8 the pooled days are 75 and 210; on one arm alone (Z3D, 25 a day) they are about 4× longer. **This is why
the exit heads can reach evidence far sooner than the entry filters** (sr-v4: ≥ 240 days at +0.15 R). The
counterfactual covers every candidate, and the paired sd is small.

**A promotion grants** a demo strategy-class exit for that arm. **It never grants real money.** Real money still needs
`research_gates` at registry K, 2-3 months of paper that meet ADR 0106, the paper → tiny-live gate, and the owner's
unlock.

**Never edge evidence:**
1. Any learn-window (2010-17) read, including SCREEN-POSITIVE (it is seen; H-82 already read these arms' families).
2. Learning versions (weekly refits) and anything they score.
3. Explore fills and control-twin fills, except as the P4 fill check.
4. Realised demo P&L of served trades as such. The read is the replay-counterfactual Δ of the frozen v0.
5. Any gain from de-leveraging: the reward is R0 at the frozen lot, never R in the chosen stop's own units.
6. Any gain that fails DiD, that is, direction drift. H-82's demo "+0.18 R from no target" was one falling week.
7. The 1d+1w convexity note (post-hoc, take-all, H-104 §13).
8. Anything from 2018 onward or from the holdout. Confirm is entered only under the rule below.

**Confirm entry, fixed now.** Only SCREEN-POSITIVE cells enter the next batched confirm, at K +1 each, under Holm. The
v0 sha (body, encoder sha, manifest, cost version) is recorded before the read and scored without a refit, once.
Before K is booked, the evaluator checks the brain's `state/research_registry.jsonl` for prior confirm reads of these
rule bodies with an exit variant. Expected count: 0. H-80 and H-82 did not use these bodies. **Gold confirm will still
fail S0-3** (149 graded days). A confirm entry is therefore recorded as UNTESTABLE unless D-1 grades more gold months.
The forward route (P1-P5) is the realistic one.

## 9. Kill rule

| # | Trigger | Action |
|---|---|---|
| K1 | H-child fires | rollback; the version is quarantined |
| K2 | H-v0 fires on an arm | the head is suspended on that arm; the fallback chain applies; re-entry only through a new card (K +1) |
| K3 | Futility: the anytime-valid upper bound of Δ < +0.02 R0 with ≥ 3,000 forward candidates, or 2027-06-30 with no promotion | "arm + xl-v1 head" is retired in `hypotheses.md`; the arm reverts to frozen |
| K4 | Family: all 27 cells NULL, HARMFUL or ABSTAIN at §6 **and** K3 for every served cell | "state-conditioned exits on the retired gold arms" is retired; no re-test without new information (a new encoder block, a new instrument pool or a new arm population) |
| K5 | Operational: a widen-refused incident, a missing server stop, an executor error, or a stale model | **fall to the frozen bracket at once**, never to no stop; incident posted; the head stays off until a version passes the pre-serve check |
| K6 | sr-v4 suspends or kills the `<ARM>V4` entry arm | nothing to exit; the head shadow-scores only |

## 10. K, dates and the earliest demo serve

| Item | K |
|---|---|
| Counts, lattice labels, leak suite, encoder interface checks | 0 |
| **v0 fit per head × arm: X1, X2, M × 9 arms**, booked before any OOF statistic | **+27** |
| C-X1 and C-X2 comparators (never served) | 0: they are part of the deep heads' reading rule |
| Confirm entry of a SCREEN-POSITIVE cell | +1 each, booked before the read |
| Learning versions, harm sequences, rollbacks, the anytime forward read | 0 (sr-v3 quant ruling 4: automatic, pre-specified, `evidence_class: learning_version`, `counts_toward_reads = false`) |
| Any human choice after seeing an xl-v1 outcome | +1 each (A2) |

**Worst case 27 now**, against the 2026Q4 budget of 3,500 (ADR 0073), with the registry at about 7,000 cumulative.
The deflated Sharpe uses the real registry K.

**Order (each step starts on completion of the one before; code is built in parallel with steps 1-3):**

| # | Step | Earliest |
|---|---|---|
| 1 | quant signature; the serving-path ADR (ADR 0107: "a serving path for SEQ-1, RL-X1 or agg-v1 needs its own ADR"), reserved by the architect | 2026-12-01 |
| 2 | K 27 booked after the registry check | on 1 |
| 3 | r2 rows with 1m paths for the nine arms (data lane, sufficiency item SR-HIST due 2026-12-04); lattice counterfactual labels; dense xt-v1 pretraining episodes | 2026-12-04 |
| 4 | encoder E v0 per fold (ML lane, §4) | their card; **if not delivered by 2026-12-07, `M` takes the serve slot** |
| 5 | leak suite (§12), fits, training report | on 3 and 4 |
| 6 | **Phase A shadow** and harm sequences | **2026-12-06** (`M` and the C baselines from the 12-04 rows; deep heads on E) |
| 7 | **Phase B serve: RBR15V4 trades on icm-probe** | **2026-12-09 at the earliest**. It needs sr-v4 Phase B live, the trading-safety review of the hook, and the ADR. With E late, `M` serves first and the deep head replaces it on its pre-serve check |
| 8 | Phase C, the scalp arms | on sr-v4 F3 and the X2 latency check |

**Fixed dates:**
- the RBR* replay-only `end_utc` is 2026-12-31: renew it byte-identically before then (sr-v4 Q7), or RBR15's forward
  candidates stop;
- K3 futility: 2027-06-30.

## 11. Frozen constants (a change is a new `SPEC_VERSION` and new K)

| Constant | Value |
|---|---|
| `SPEC_VERSION` | `xl-v1` |
| `ARMS` | the 9 of §1, native tf |
| `LEARN` | 2010-01-01 ≤ decision and the longest action's horizon end < 2018-01-01 |
| `OOF_YEARS` | 2014-2017 |
| `EMBARGO_DAYS` | Z5P 2, Z1P 4, S1A 4, Z9D 6, Z10D 6, Z3D 6, Z2P 8, S1B 8, RBR15 10 |
| `LATTICE` | stop {0.75, 1, 1.5, 2} × s0; target {own, 1, 2, 3 R, none}; hold {0.5, 1, 2} × H0 |
| `X2_ACTIONS` | hold, close, breakeven (once, in profit), trail 1 ATR, trail 2 ATR (ratchet) |
| `REWARD` | R0 at the frozen lot, D-3 cost of record (`srv3-cost-` prefix), clip ±10 |
| `NET` | MLP 2 × 32, ReLU, dropout 0.1, weight decay 1e-3, Adam lr 1e-3, batch 512, 5 seeds (20261129 + i), patience 5, max epochs 60, hand-written stop on the objective of record |
| `ARM_EMBED_DIM` | 4 |
| `FQI_ITERS` | 30 |
| `MARGIN_X1`, `MARGIN_X2` | 0.02, 0.01 R0 |
| `M_MENU`, `M_MARGIN` | the 6 brackets of §5; 0.02 R0 |
| `C_X1` | LightGBM 200 trees, depth 3, lr 0.05, min_leaf 200 |
| `CONTROL_SHARE`, `EXPLORE_P` | 0.20; 0.10 of the remainder |
| `ALPHA_HARM`, `Q_EBH` | 0.05; 0.10 over 27 |
| `MIN_FWD` | 30 days, 500 differing candidates, 10 days, 50 control fills |
| `MIN_DELTA_R0` | 0.03 |
| `FUTILITY` | upper bound < 0.02 R0 at ≥ 3,000, or 2027-06-30 |
| `ENCODER_DEADLINE` | 2026-12-07 (then `M` serves) |
| `BOOT`, `MEAN_BLOCK_DAYS`, `SEED` | 10,000, 5, 20261129 |

## 12. Code needed (none exists today; every item is failing-tests-first)

| # | Item | Notes |
|---|---|---|
| 1 | `goldbot/research/exit_lattice.py` | the lattice; R0 counterfactual labeller on 1m paths, reusing `dense_labels.first_passage` mechanics (pinned by the xt-v1 `behaviour_sha` test, extended to the lattice); D-3 cost refusal; the window guard on the longest horizon; dense xt-v1 pretraining episodes |
| 2 | `goldbot/research/exit_heads.py` | X1 MLP Q-head; X2 neural FQI (extending `rl_exits`: Q-net in place of the ridge basis, trail actions, HC3 ratchet); C-X1, C-X2; `M` cross-fit; serving margins; 5-seed bundle; manifest per ADR 0109 |
| 3 | `scripts/research/xl_v1_train.py` | folds aligned with encoder folds (I-3); training report; K booking before any OOF statistic |
| 4 | `goldbot/risk/gate.py` | **read-only** `max_stop_distance(intent, st)` (HC1), the same arithmetic as the minimum-lot branch, ignoring the demo `free` exception; **no limit changes**; tests that it equals the cap and is tighten-only |
| 5 | `goldbot/engine/exit_policy.py` | entry: pick the bracket for `<ARM>V4` on demo (control, explore, head, fallback), log the propensity, write `Bracket(stop_dist, target_dist, max_hold_s)` into the `Intent` **before** `RiskGate.check`. In trade: X2 at each bar close through the existing software-trail path (`exploration.py` H-80 runner code). Widen-refused raise (HC3). Fall to the frozen bracket (HC7) |
| 6 | `goldbot/research/exit_watch.py` | forward replay counterfactuals from broker bars; H-child and H-v0 confidence sequences (reusing the sr-v4 harm module); breaker; rollback and suspension; health line `exit_heads` with counts of served, fallback and frozen trades |
| 7 | config | `research.exit_learning_v1` (§11, tighten-only); `exit_heads` account flag refused off demo (HC6) |
| 8 | leak suite (Stage 0, 0 K) | encoder truncation at 1m/5m/15m in trade (I-2); a 2018 or holdout row raises; feature shift +1 bar moves scores and −1 does not; shuffled-path R0 gives Δ inside 0 ± 4 SE; a planted 1-bar look-ahead fails; an oracle canary of +0.05 R0 on one action is recovered |
| 9 | ADR | the serving path for learned exits (architect plus CTO; trading-safety and quant review). Not an owner decision |

**Review routing:**
- quant-reviewer: barrier labels, costs, K, reading rule;
- trading-safety-reviewer: items 4-6, HC1-HC7, the engine exit path (shared with every arm);
- code-reviewer: always;
- sre: the health line.

## 13. Known failed in this area (do not re-test)

| Item | Result |
|---|---|
| H-82 wider targets and time-only exits on the scalp families' entries (2010-17, 337k entries) | FAIL, all 5 variants, \|Δ\| < 0.01 R vs the random control |
| H-80 runner (break-even +1 R, 2.5 ATR trail) vs fixed 2 R, box break 15m-4h | discovery +0.039 R; **R2 FAILED** 2018-25 (−0.018 R); BXR* retired |
| H-80 first-box target | −0.016 R in discovery, all 4 TFs |
| R-18 grammar v2 exits (time, 1/2/3 R, break-even trail) on 1h/4h/1d | retired 2026-10-31 |
| H-104 RL-X1 on dense T2 entries | UNTESTABLE (S0-3); it cannot pay on zero-gross entries by construction (§0.1) |
| Stop-width-only filters on red-box rules (RB1H cost-offset) | not registered (sr-v4 Q2, H-99) |

## 14. Owner-only decisions

None are assumed. Demo serving follows the owner's directives of 2026-11-25 and 2026-11-29 (deep learned, on demo
as soon as fitted). No spend. Real money, sizing, risk limits and live unlock are untouched (HC4, HC6).

## References

- Doob's optional stopping theorem: Williams, D. (1991). *Probability with Martingales*, Cambridge University Press,
  ch. 10. Theory, no sample.
- Kaminski, K. M., Lo, A. W. (2014). When do stop-loss rules stop losses? *Journal of Financial Markets* 18, 234-254
  *(unverified this session)*. US equity and bond indices, roughly 1950-2004, gross of costs. Stop-losses add
  expected return only under serially correlated returns (momentum) and cost it under a random walk. Single study,
  consistent with our H-82 null.
- Ernst, D., Geurts, P., Wehenkel, L. (2005). Tree-based batch mode reinforcement learning. *JMLR* 6, 503-556
  (fitted-Q iteration). Method.
- Riedmiller, M. (2005). Neural fitted Q iteration. *ECML 2005*, LNCS 3720, 317-328 *(unverified this session)*.
  Method.
- Li, L., Chu, W., Langford, J., Schapire, R. E. (2010). A contextual-bandit approach to personalized news article
  recommendation. *WWW 2010* (LinUCB) *(unverified this session)*. Cited for partial feedback only.
- Howard, S. R., Ramdas, A., McAuliffe, J., Sekhon, J. (2021). *Ann. Statist.* 49(2). Waudby-Smith, I., Ramdas, A.
  (2024). *JRSS-B* 86(1). Wang, R., Ramdas, A. (2022). *JRSS-B* 84(3) *(unverified this session)*.
- Riley, R. D. et al. (2020). *BMJ* 368:m441 *(unverified this session)*; the house 430-per-parameter rule.
- López de Prado, M. (2018). *Advances in Financial Machine Learning*, Wiley: ch. 3 (triple barrier), ch. 4, ch. 7.
- In-house: ADR 0067, 0073, 0085, 0097, 0104, 0106, 0107, 0109; H-80, H-82, H-104 (PR #521 §5, §13), H-108 (sr-v4,
  #537); the D-4 freeze `xt-v1`; the PR #535 counts.
- Power arithmetic (no data read): `Φ(δ√n/σ − z)`. The anytime-valid and e-BH factors are as in sr-v4 §7
  (11,460/4,630 and 14,950/4,630 over fixed-n), with DEFF 1.3.
