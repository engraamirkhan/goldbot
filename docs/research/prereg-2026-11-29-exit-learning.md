# Pre-registration: `xl-v1`, learned exits and stops on the frozen deep encoder, served on demo (H-110)

Principal trade-management (exits) researcher, 2026-11-29. Written **before any exit-learning label, fit, score or
outcome statistic exists**.

**Data used to write it:**
- the outcome-blind history-replay counts of PR #535 (`~/tmp/hr-counts-1129/`, counts and timestamps only);
- the n_eff, live rates and allowances already published in the sr-v4 card (H-108,
  `prereg-2026-11-29-sr-v4-history-replay-filters.md` §3);
- the pooled charge-A n_eff of the dp-v1 card (H-109, `prereg-2026-11-29-deep-policy.md` §3, PR #541).

**Recorded reads seen before writing, and disclosed:**
- the H-82 exit screen (`hb-exits-screen-2026-11.md`);
- H-80's R2 read (`hypotheses.md` A16);
- the H-104 closure record (§13 of `prereg-2026-11-28-zoo-v2-dl.md`, PR #521), including its post-hoc 1d+1w convexity
  note.

**No new outcome statistic was computed.**

**Revision 2 (2026-11-29).** Applies quant CHANGES (comment 7254004819 on #540, findings 1-8, the fix texts verbatim
where given) and trading-safety CHANGES (comment 7253957461, HIGH-1/2, MEDIUM-3/4/5, LOW-6/7 and the guarantee list).

| Change | What changed |
|---|---|
| Heads | X1 and X2 are **ridge heads on dp-v1's charged PCs**, with no trainable trunk and no dense pretraining. X1 is per arm at the signed sr-v4 allowance, scored through a fixed action basis. X2 is one pooled ridge FQI at 5 columns |
| Who it serves | **`<ARM>DP` trades only.** `<ARM>V4` always keeps the frozen bracket |
| Power | restated under charge A, with σ_Δ 0.8 as the headline |
| K and family | **K 19.** The shared e-BH family is m = 21 |
| Encoder interface | aligned with dp-v1 |
| M on thin arms | a smaller menu on RBR15 and S1A |
| Costs | a spread-once test; Δ reported at the mean slippage as well |
| Open trades on any failure | **freeze**: the stop and target stay where they are |
| Tighten-only | enforced inside `tighten_stop` |
| Restart | persisted state and restart rules |
| X2 placement | isolated, running after the exit passes |
| X1 placement | X1 chooses before the fences |
| Guarantees | the code guarantees section, §13 |

**Owner directive of 2026-11-29 and its honest reading.** "Every decision deep learned, exits, stops, targets and
trailing included."
- **The deep part is the shared encoder** of dp-v1: `seq1-emb-v2`, a causal TCN pretrained outcome-free on windows
  from every graded instrument and timeframe.
- The exit and stop decisions are **small ridge heads on that encoder's principal components**. At gold's label n_eff
  this is the only honest form. A trainable MLP head (rev 1: about 4,030 and 2,150 parameters) would need n_eff about
  1.7M and 0.9M, against 2,507 under the ruled charge (quant finding 1). dp-v1 §0 says the same.
- A discrete bracket menu `M` is kept **only** as the fallback and the frozen bracket **only** as the control twin.

**Status: proposed, revision 2.**
- The quant re-verifies findings 1-8.
- Trading-safety re-verifies the §13 guarantees.
- No label is read before both sign.
- Real money, sizing, risk limits and live unlock are untouched.
- **K 19** is booked at fit (§10).

## 0. Answer first: what can learn with power, and what cannot

### 0.1 Why exits are hard to learn (the prior)

1. **Optional stopping.** If the mid price after entry is, to first order, a martingale, every stopping rule has
   expected gross 0. That covers every stop, target, trail, break-even and time exit. An exit policy can then gain only
   in three ways:
   - (a) cost terms: fewer stop overshoots, less swap;
   - (b) real path dependence after these entries: momentum or reversion conditional on the state;
   - (c) **de-leveraging**: a wider stop sized to the same £ risk shrinks a losing arm's loss. That is sizing, not exit
     skill, and §5's reward removes it.

   This is the H-104 §5 F4d argument, and Kaminski & Lo (2014) make the same point for stop-loss rules.
2. **Our own record agrees.**
   - **H-82:** 337,341 history entries of the S5/Z4/Z6/Z7 scalp families, 2010-17. Wider targets and time-only exits
     changed net R by **less than 0.01 R** against a random-entry control. FAIL on all five variants. It was a null,
     not a lack of power.
   - **H-80:** the runner exit beat fixed 2 R by +0.039 R in discovery, then **failed R2 on 2018-25** (−0.018 R).
3. **What is new here** is *conditional* exits. Each arm's bracket shift and the in-trade stop are chosen from a state
   summary (dp-v1's PCs). H-82 and H-80 tested one bracket for all trades.

**Priors:**
- that any arm's X1 passes the forward promotion rule (§8) by 2027-06-30: **about 5 %**;
- that X2 does: **about 2 %**;
- that a given X1 arm is HARMFUL on history: **about 15 %**.

### 0.2 Counts and power (charge A, as ruled by the quant)

**How the power figures are computed.**
- **Per-arm X1** uses within-arm n_eff: the sr-v4 §3 learn n_eff, with OOF taken as half. The quant's Q2 charge does
  not change it.
- **Pooled** figures use dp-v1 §3 **charge A: n_eff 5,179 on 2010-17** (OOF about 2,670), with uniqueness counted
  across arms on the one gold path. Not 41,044.
- The paired sd σ_Δ is the per-candidate sd of R0(policy) − R0(frozen), in leverage-neutral R (§5).
  - **σ_Δ 0.8 R is the headline.**
  - σ_Δ 0.5 is the optimistic case. It comes from H-82's small, unconditional variants on other families, while this
    lattice moves stops and holds by up to 2×.
- Power = Φ(δ·√n_OOF / σ_Δ − z), one-sided.
  - Per arm: Holm rank 1 over the card's 19 cells, z = 2.79.
  - Pooled: z = 2.13.

**X1, entry-time bracket head, per arm (the registered cells).**

| Arm | tf | learn rows | learn n_eff | allowance (c + 1) | **δ +0.05 R0, σ 0.8** | δ +0.05 R0, σ 0.5 | δ +0.03 R0, σ 0.8 | live candidates/day |
|---|---|---|---|---|---|---|---|---|
| Z1P | 1m | 28,677 | 5,735 | 7 | **0.71** | 0.99 | 0.22 | 6 |
| Z2P | 1m | 28,837 | 6,183 | 8 | **0.75** | 1.00 | 0.24 | 12 |
| Z9D | 5m | 15,364 | 5,310 | 7 | **0.67** | 0.99 | 0.20 | 6 |
| Z10D | 5m | 14,988 | 5,435 | 7 | **0.68** | 0.99 | 0.20 | 7 |
| Z5P | 5m | 13,964 | 5,318 | 7 | **0.67** | 0.99 | 0.20 | 5 |
| Z3D | 5m | 13,597 | 4,060 | 6 | **0.51** | 0.96 | 0.14 | 25 |
| S1B | 5m | 9,220 | 4,338 | 6 | **0.55** | 0.97 | 0.15 | 7 |
| S1A | 5m | 4,675 | 2,815 | 4 | **0.33** | 0.83 | 0.08 | 7 |
| RBR15 | 15m | 13,602 | 1,850 | 3 | **0.19** | 0.60 | 0.05 | 13 |

**Pooled reads (reported, charge A, n_OOF about 2,670).**

| Read | δ | σ_Δ 0.5 | σ_Δ 0.8 |
|---|---|---|---|
| X1 pooled | +0.03 R0 | 0.83 | 0.42 |
| X1 pooled | +0.05 R0 | 1.00 | 0.86 |
| **X2 (one pooled cell)** | **+0.02 R0** | **0.12-0.19 (q 0.5-0.3)** | — |

**Verdict, decision by decision.**

| Decision | Learns with power on history? | Serves on demo? |
|---|---|---|
| **Stop distance, target multiple and time exit as one state-conditioned shift (X1)** | **Partly.** Per arm at +0.05 R0: 0.51-0.75 for the seven 1m/5m arms at σ 0.8, and 0.96-1.00 only if σ is 0.5. **At +0.03 R0, no** (≤ 0.24 at σ 0.8). **S1A and RBR15: no** (0.33 and 0.19) | yes, learning class, unless HARMFUL |
| **Trailing, break-even and early close in trade (X2)** | **No.** Pooled power 0.12-0.19. It is learning class with the HARMFUL veto only | yes, learning class, unless HARMFUL |
| Unconditional exit variants (wider targets, time-only exits) **on the H-82 families S5/Z4/Z6/Z7** | already NULL there (H-82, all 5 variants); retired **for those families only** | never re-tested on S5/Z4/Z6/Z7. This does not cover the nine xl-v1 arms: X1's unconditional shifts on S1A and RBR15, and `M`, are registered cells here (quant signature 7254197777) |
| Partial exits | not learned: a 0.01 lot cannot be split on real money | excluded |
| 1d / 1w exits | **no**: RBR15 has 476 learn candidates at 1d and 10 at 1w. The 1d+1w convexity note is post-hoc | excluded; needs its own card (H-104 route U4) |
| Any **edge** claim from history | **no**. S0-3 binds: gold confirm has 149 graded days | history is a seen screen only |

**What pooling does and does not buy (quant finding 5).**
- The encoder's pooling across instruments and timeframes adds **no label power**. Power comes only from the labels,
  at per-arm or pooled n_eff.
- Under charge A, nine pooled arms carry fewer columns (5) than the best single arm (Z2P, 8). That is why X1 is fit
  per arm.

### 0.3 Encoder heads vs a contextual bandit vs RL-X1

- **History gives full feedback.** Every bracket's and every in-trade action's outcome is computable from the 1m path.
  A contextual bandit (LinUCB, Li et al. 2010) learns only from the arm it pulled, and discards 59 of 60 outcomes per
  candidate.
  - Exploration is kept only for the fill-vs-replay check (§7), because broker execution is the one thing bars cannot
    show.
- **`M`** (cross-fitted menu) is the low-variance fallback.
- **`rlx1-v1`** (ridge on a quadratic basis) and a LightGBM per-action model are kept as comparators (ADR 0106 §3).
  They never serve. H-104 closed RL-X1 UNTESTABLE for an edge read on zero-gross dense entries. Here the population is
  the arms' own entries (gross +0.038 R).

## 1. Card

| Item | Value |
|---|---|
| Config | spec `xl-v1`: X1 (per-arm ridge, fixed action basis) and X2 (pooled ridge FQI), both reading dp-v1's frozen encoder PCs (§4); fallback `M`; comparators C-X1 (LightGBM per action) and C-X2 (`rlx1-v1`); gold only, Dukascopy XAUUSD 1m replay |
| Arms × tf (native) | Z1P 1m, Z2P 1m, Z9D 5m, Z10D 5m, Z5P 5m, Z3D 5m, S1A 5m, S1B 5m, RBR15 15m: the sr-v4 / dp-v1 nine. RB1H and F1A are excluded (sr-v4 §12) |
| Economic reason | The arms lose to cost (gross +0.038 R, cost 0.074 R). A state-conditioned bracket can cut overshoot and swap, and can exploit short-lived drift after these specific entries. It cannot create gross on a martingale path (§0.1) |
| `research.yml` inputs | new block `research.exit_learning_v1` holding §11, with tighten-only validators |
| P4 screen expectation | X1 per arm: NULL on most arms, \|Δ\| < 0.02 R0, mostly cost avoidance; HARMFUL possible on RBR15 and S1A. X2: NULL |
| Gates | history reading rule §6; serving §7; promotion §8; kill §9; code guarantees §13 |
| Trial cost | **K 19** (§10); minutes of CPU (closed-form ridge); no spend |
| Aims (ADR 0106) | aim 2 (stops only tighten, cap-bounded, open trades freeze on any failure); aim 5 (weekly refit, auto-rollback); aim 7 (point in time) |
| Owners | exits researcher (card, report); ml-researcher (encoder and PCs, dp-v1); data-engineer (r2 rows with 1m paths, `data/history-replay-rows`); implementer (§12); trading-safety-reviewer (§3, §13); quant (signature); evaluator (reads, budget check) |

## 2. Windows (asserted in code)

**Labels: learn only.** Decisions **and the horizon end of every lattice action** must fall in 2010-01-01..2017-12-31
23:59 UTC. The horizon is up to 2 × the arm's H, so the guard is on the **longest** action's horizon.
- A raising check that is not an `assert` (as #535's `WindowBreach`) fires on any row, episode or PC request at or
  after 2018-01-01, or before 2010-01-01.
- Tests:
  - a candidate decided 2017-12-29 whose 2×H action ends 2018-01-02 raises;
  - a 2018 row raises;
  - a PC request for a 2018 bar raises.

**learn_old 2003-05 (quant finding 5, I-3).** It is never labelled, fit or tuned here. It is admitted only in dp-v1's
outcome-free encoder corpus (dp-v1 Q9).

**Never touched:**
- test_old 2006-02..2009-12, which is never fit, tuned or used for stopping;
- confirm 2018-01..2025-09;
- 2025-01..09;
- the **holdout 2025-10-01..2026-09-30, which stays sealed**. No read, score, refit or tune touches it.

**Tier.** Rows in an r11-v2.1 C/F/P month are dropped, and the count is reported.

**Folds.** Expanding years, OOF 2014-2017. Each trains on 2010-01-01..(year − 1)-12-31.
- Purge on the longest action's horizon.
- **Embargo = max(dp-v1's `fold_embargo`, the sr-v4 arm days doubled for 2×H)**. The floor is: Z5P 2, Z1P 4, S1A 4,
  Z9D 6, Z10D 6, Z3D 6, Z2P 8, S1B 8, RBR15 10 days.
- The PCs used for OOF year y come from dp-v1's fold-y encoder and PCA only (I-3).

## 3. Hard constraint: a learned stop is never wider than the RiskGate's per-trade risk cap

| # | Constraint | Enforcement (each is a §13 guarantee) |
|---|---|---|
| HC1 | Initial stop distance d: **volume_min × risk_per_lot(d) ≤ max_risk_per_trade × equity** (× `SIZE_DOWN_RISK` in size-down; ≤ the pilot's `max_risk_per_trade_abs` where set). That is the **1 % maximum at the minimum lot, never the demo `free` exception of ADR 0097**, so it is stricter than the RiskGate on demo | read-only `RiskGate.max_stop_distance(intent, st)`, the same `sizing` arithmetic as the minimum-lot branch. It filters the lattice, `M` and the explore draws before scoring, and **is re-checked after the gate on `gd.stop_distance`** (the gate floors the stop, `gate.py:1230`). If that is above d_cap, the learned bracket is **not sent** and the frozen bracket is used. No limit is loosened |
| HC2 | 0.75 × frozen ≤ d ≤ 2.0 × frozen, and d ≥ 1.5 × the 1,440-minute median 1m TR (the xt-v1 floor) | lattice; tighten-only config validator |
| HC3 | **In trade, a stop only moves toward the price.** The server-side stop is set at entry and never removed | inside `execution/stop_moves.tighten_stop`, the single choke point (safety PR on branch `fix/tighten-stop-never-widens`). It refuses any `sl` looser than the most protective of `tr.sl`, `pos.sl` and `tr.initial_sl` for the side, raises `exit_policy:widen_refused`, and sends nothing. `modify` is never called with `sl=None` and always carries `pos.tp` |
| HC4 | Size is never touched. Lots come from the RiskGate (and dp-v1's S1 f ≤ 1) on the chosen stop. The reward is leverage-neutral (§5) | no size field is written by `xl-v1` |
| HC5 | The time exit is always set. Hold ≤ 2 × the arm's H. Only X2 `close` shortens it. The weekend backstop is kept | lattice; executor |
| HC6 | **Demo only, checked at every action**, not only at load: `risk.gate.is_demo` and `not real_money()`. The `exit_heads` flag is refused at load off demo | test: a non-demo account never applies a learned bracket or an X2 action, and a WARN is raised |
| HC7 | **On any failure, an open trade freezes; only new entries fall back.** A stale, missing or raising model or encoder, a widen-refused event, a breaker trip or a sha mismatch leaves an open trade on its **current** broker SL and TP, with X2 = hold and the time exit at min(learned hold, frozen H). **It never reverts to s0**, because that could widen. New entries take the fallback ladder (§7). Exits are never gated by a human, and never wait on a model | executor default; test: model fails after break-even, no modify is sent |

On today's demo (£10,000, 1 %), d_cap is about $127 per 0.01 lot, and the lattice ceiling of 2 × the frozen stop
binds first. Inside the cap, a 2× stop at `volume_min` still doubles the £ at risk relative to the frozen bracket. That
is accepted and bounded by HC1. On a £20 real-money account d_cap would be about $0.25. This is one reason real money
is excluded.

## 4. Interface with dp-v1 (H-109, PR #541; the stricter text binds in both cards)

dp-v1 owns the encoder, the PCA, and the entry and size heads. This card owns the exit and stop heads.

| # | Requirement |
|---|---|
| I-1 | **The X heads read dp-v1's PCs at the charged count**, from the same `PcaArtifact` sha, in dp-v1's order: PC1, PC2, ... of z = [z_native, z_1h, z_1d] ∈ R^24 |
| I-2 | The PCs must be callable at **every closed bar inside an episode** (X2's in-trade state) at 1m, 5m and 15m. §12 item 8 adds the in-trade truncation test that the quant required on #541, for **all three views** |
| I-3 | Per-fold encoders and PCA as in dp-v1 §2.1. The corpus may include learn_old 2003-05 and the FX10 and B instruments (outcome-free). The exit heads for OOF year y use fold y only. The embargo is max(dp-v1, 2×H) (§2) |
| I-4 | Frozen. No gradient or refit of E or the PCA from exit labels, ever |
| I-5 | Encoder pooling adds no label power (§0.2). No dense-episode pretraining is done here |
| I-6 | The encoder and PCA shas are carried in every exit-head manifest and in the pending-order row (§13 G4). A changed sha means a refit and the pre-serve check before serving |
| I-7 | **The fallback ladder matches dp-v1 §7:** head → `M` (if `M` is served on that arm) → frozen bracket (template 0), for new entries. Open trades freeze (HC7) |
| I-8 | The size head (S1) and the exit heads never train on each other's outputs. The exit reward is leverage-neutral, so de-leveraging is not counted twice |

## 5. Model, actions, reward and capacity

### Leverage-neutral reward

**R0** = the trade's r2 net P&L at the **frozen bracket's lot**, divided by the frozen stop's $ risk at that lot.

| Component | Rule |
|---|---|
| Path | 1m mid path, the arm's entry (the first 1m bar after the decision close), side-aware quotes |
| Costs | the D-3 cost of record: `srv3-cost-` prefix, ub95, the worse broker. **The spread is charged exactly once**: through bid/ask, or as the round-trip term, never both (test in §12, item 8). Then commission and slippage, the stop overshoot on a stop exit, and the swap of every rollover crossed |
| Refusals | `costs=None` and any other cost version are refused in a read |
| Clip | ±10 R0 |
| Fill rules | the xt-v1 mechanics (`behaviour_sha` b68e2f7b...) |
| Also reported | Δ at the **mean measured slippage** beside the ub95 figure, descriptively (quant finding 8; the expected tilt is ≤ 0.005 R0) |

### X1: entry-time bracket head, one per arm (quant finding 1 fix, verbatim)

> "X1 and X2 are ridge heads on the frozen encoder's charged PCs (dp-v1 §3), no trainable trunk. X1 scores the lattice
> through a fixed action basis φ(a) = (log s/s0, log H/H0, log t/t0 with none = log 4), Q(x,a) − Q(x,frozen) =
> φ(a)ᵀΘu(x), and its trainable count dim(Θ) + 1 ≤ the allowance. X1 is fit **per arm** at the signed sr-v4 per-arm
> allowance (c + 1: Z1P 7, Z2P 8, Z9D/Z10D/Z5P 7, Z3D/S1B 6, S1A 4, RBR15 3). X2 is one pooled ridge FQI (the rlx1-v1
> form) at the pooled charge-A allowance (5). Pretraining on dense episodes is removed."

**Action set (unchanged): the 60-bracket lattice**, relative to the frozen bracket (stop s0, target t0, hold H0):

| Dimension | Values |
|---|---|
| Stop | {0.75, 1.0, 1.5, 2.0} × s0, after the HC1 filter |
| Target | {own (S1A: VWAP), 1 R, 2 R, 3 R, none} |
| Hold | {0.5, 1, 2} × H0 |

S1A's own target is VWAP, so t0 is the decision-time VWAP distance.

**Columns of Θu(x), in a fixed label-blind order.** The first (allowance − 1) are taken:
1. φ_stop·1
2. φ_hold·1
3. φ_target·1
4. φ_stop·PC1
5. φ_hold·PC1
6. φ_target·PC1
7. φ_stop·PC2
8. φ_hold·PC2
9. ...

| Arm | Allowance | Θ columns | What X1 can express |
|---|---|---|---|
| Z2P | 8 | 7 (1-7) | an unconditional shift on all three dimensions, conditioned on PC1, and stop conditioned on PC2 |
| Z1P, Z9D, Z10D, Z5P | 7 | 6 (1-6) | the unconditional shift, conditioned on PC1 |
| Z3D, S1B | 6 | 5 (1-5) | the unconditional shift; stop and hold conditioned on PC1 |
| S1A | 4 | 3 (1-3) | **unconditional only**: a per-arm bracket shift, with no state |
| RBR15 | 3 | 2 (1-2) | **unconditional stop and hold only** |

The "+1" of the allowance is the per-arm intercept of the advantage fit.

**Fit.**
- Closed-form ridge on the paired targets R0(a) − R0(frozen), stacked over the lattice actions per candidate.
- Prior λ = 540 effective rows; uniqueness weights normalised to Σw = n_eff.
- The candidate is the cluster, so the bootstrap and n_eff count candidates, not candidate × action rows.
- No grid, no tuning, no selector.

**Property stated in advance.**
- The advantage is linear in φ(a), so its argmax over the lattice lies on a corner of each dimension. The served
  bracket is either the frozen one (if the gain is under the margin) or an extreme shift.
- The lattice interior is reachable only through `M`. This is the price of the allowance, and it is accepted.

**Serving margin.** X1 serves â only if Q̂(â) − Q̂(frozen) ≥ **0.02 R0**. Otherwise it serves frozen.

### X2: one pooled ridge fitted-Q in trade (5 columns)

**Actions at each closed bar:**

| Action | Rule |
|---|---|
| hold | |
| close | at the close |
| break-even | once, only while `close_r > 0` |
| trail k | k ∈ {1, 2} ATR_tf behind the best exit-side quote; a ratchet, HC3 |

The shield is X1's chosen bracket (or frozen), which always stands.

**Model.**
- close's value is known exactly: close_r minus the exit cost, with no parameters.
- Every stop-keeping action a sets a stop level ℓ(a) in R from entry:
  - hold keeps the current level;
  - break-even sets 0;
  - trail k sets mfe_r − k·ATR/R;
  - the result is ratcheted, so it is never looser.
- The continuation value is Q(s, ℓ) = θ0 + θ1·close_r + θ2·(close_r − ℓ) + θ3·t_frac + θ4·PC1(s). That is **5
  columns, pooled over the 9 arms** (charge-A allowance 5).
- It is fit by finite-horizon fitted-Q iteration with no discount: 30 iterations, ridge λ 540 effective rows, no grid.

**Serving margin.** X2 departs from hold only if the gain is ≥ 0.01 R0.

**Restriction (LOW-7).** X2 runs on **hedging** hosts only, on tickets the engine solely owns. There is an assertion
that no H-80 runner trail runs on an X2 ticket.

### Comparators and fallback (fixed now; no grid)

| Name | What | Serves? |
|---|---|---|
| C-X1 | LightGBM regression of R0(a) − R0(frozen) per arm on the same PCs and φ(a) (200 trees, depth 3, lr 0.05, min_leaf 200) | never: ADR 0106 §3 comparator |
| C-X2 | `rlx1-v1` as coded (ridge 1.0, quadratic basis, 30 iterations) with the trail actions added | never: comparator |
| **M** | per arm, chosen on each fold's training years by mean R0, served OOF only with a training margin ≥ 0.02 R0 over frozen, else frozen. Menu in this order: {frozen; stop 1.5×; target 2 R; target 3 R; no target at H0; hold 0.5 × H0}. **RBR15: {frozen, stop 1.5×}. S1A: {frozen, stop 1.5×, target 2 R}** (quant finding 6) | **fallback only** |
| Frozen | the arm's bracket in `config/exploration_arms.yaml` (for example Z1P: stop $3, target 1.5 R, 15 bars) | **control twin**, and the bracket of every V4 trade |

## 6. History reading rule (written before any label; a seen screen, never evidence)

The 19 cells are X1 × 9 arms, X2 pooled, and M × 9 arms. They are read on OOF 2014-17 with a day-block bootstrap:
10,000 draws, mean block 5 days, seed 20261129. **Δ = mean over candidates of R0(policy) − R0(frozen).** The pooled X1
read is reported beside the per-arm reads.

| Verdict | Rule | Consequence |
|---|---|---|
| **HARMFUL** | Δ has a one-sided 95 % upper bound < 0 (for X2, the pooled read; a per-arm X2 HARMFUL reading only removes serving on that arm, at 0 K) | not served there; K stays booked |
| **SCREEN-POSITIVE** | **all** of the following, below | served; **the only class that may enter confirm** (§8) |
| **NULL** | anything else | served, learning class. If X1 loses to C-X1 on point Δ, `M` serves on that arm instead |
| **ABSTAIN** | fewer than 100 OOF candidates with action ≠ frozen | frozen in effect; reported |

SCREEN-POSITIVE requires every one of:
- Δ ≥ +0.03 R0 with one-sided 95 % LB > 0, under **Holm over 19 cells** (gating);
- **DiD ≥ 0** (Δ minus the same policy's Δ on random entries ±60 min the same day, as in H-82);
- Δ ≥ 0 at 2× cost (policy not refit);
- the head beats its comparator on point Δ (ADR 0106 §3);
- it beats the shuffled-state control;
- Δ ≥ 0 in ≥ 3 of 4 OOF years;
- ≥ 100 OOF candidates with action ≠ frozen, over ≥ 30 days.

**Every read reports:**
- Δ split into the path term and the cost-avoidance term. A pass whose path-term CI holds 0 is **cost-avoidance-led**.
- Δ at mean slippage beside the ub95 figure.
- The action histogram, and the share with action ≠ frozen.
- MFE/MAE per action, and R0 deciles.
- The share of the best 10 % of days' moves captured against frozen.
- Per-year Δ.
- £ a day at 0.01 lot.
- The losers next to the winners.

**Training report** `docs/research/xl-v1-training-report.md` (descriptive, never a selector).

## 7. Demo serving

**Population (quant finding 2, verbatim).** "Learned exits act on `<ARM>DP` trades only. `<ARM>V4` always keeps the
frozen bracket. The 20 % control twin and the 8 % explore are drawn within DP trades." dp-v1 §7 adopts this and drops
its own `EXPLORE_T`. sr-v4's P4 fill check (V4 fills against replay at the frozen bracket) stays unbiased.

**Per DP trade.** Assigned by a hash of candidate_id before the RiskGate, with the propensity logged:

| Share | Bracket | Role |
|---|---|---|
| 0.20 | frozen, no X2 | **control twin** |
| 0.08 | a uniform draw from the HC1/HC2-feasible lattice, X2 hold-only; propensity 0.08 / \|A_feasible\| | **explore**: fill-vs-replay coverage only |
| 0.72 | the served head's action (X1, plus X2 in trade), or the ladder level | learning class |

Explore orders pass the RiskGate at the normal size (f ≤ 1). They count toward every cap, halt and money stop, and
they are excluded from edge reads.

**Where X1 acts (MEDIUM-5).**
- X1 replaces `stop_d`, `target_d` and `hold_s` at the top of `exploration._send` (about line 2365). That is
  **before** `hold_elapsed`, `crosses_friday`, the learning loss cap, `arm_runaway` and `_intent`, so every fence sees
  the learned bracket.
- HC1 is re-checked on the gate's `gd.stop_distance`. If that is above d_cap, the frozen bracket is used.

**Where X2 acts (MEDIUM-4).**
- X2 runs on each closed native bar, **after** the close and stop passes (`_stop_check`, `_try_close`, time, weekend,
  kill switch). It runs inside a try/except like `exploration.trail` (`exploration.py:2836-2840`), never in the order
  lane, within a **latency budget of 500 ms per bar per account**.
- A missing, stale or sha-mismatched artifact, or a timeout, means **hold**: no modify and no close.
- Exits never wait on it.
- Phase C's p95 ≤ 2 s at 1m is part of the exit SLO.
- `be_rejected` is logged when a break-even modify falls inside the stops level (LOW-6). `tr.sl` keeps the level,
  reconciliation re-sends with backoff, and `_stop_check` closes at market.

**Restart (MEDIUM-3).**
- The chosen bracket is persisted in the `pending_orders` row **before** the send: stop, target, hold, the lattice
  action id, the propensity, and the model, encoder and PCA shas.
- X2's state (break-even done, MFE/MAE in R) is persisted, or recomputed from stored 1m bars as the H-80 trail is.
- On adoption without that row:
  - X2 is off;
  - the broker stop is the floor (`runner.py:1790`);
  - the frozen H and the weekend backstop apply;
  - no stop is reverted.

**Fallback ladder (I-7, dp-v1 §7)** for **new entries**:
- head;
- then `M`, if `M` is served on that arm;
- then frozen.

**Open trades freeze (HC7).** If dp-v1's E1 or encoder is missing, dp-v1's own ladder decides the entry, and the exit
is frozen.

**Phases** (event-driven; earliest dates in §10).

| Phase | What |
|---|---|
| A, shadow | the heads score **every forward replay-only candidate** of the nine arms, about 88 a day. Every lattice action's counterfactual R0 comes from broker 1m bars. The harm and promotion reads use these full-information counterfactuals, not fills |
| B, serve 15m | RBR15DP trades on icm-probe, once dp-v1 sends RBR15DP, the §13 guarantees pass review, and the serving ADR is accepted. icm-demo follows 7 days later with no widen-refused, no executor error and a ladder-fallback share < 5 % |
| C, serve 1m/5m | the 8 scalp DP arms, on dp-v1's and sr-v4's F3 conditions and the X2 latency budget |

**Retraining (learning versions, demo only, 0 K).**
- Weekly, Sunday after the 21:00 UTC cutoff: 2010-17 plus resolved forward candidates, `LIVE_UPWEIGHT` = 1 + 2·2^(−age/13
  weeks).
- Spec, lattice, columns and λ are unchanged.
- Every version gets a sha over the body, manifest, encoder and PCA shas, and the cost version.
- **Pre-serve check:**
  - deterministic artifact;
  - parity on the last 500 vectors;
  - the action ≠ frozen share within ±50 % of the parent's;
  - no feasible action beyond d_cap on live equity.

**Harm and rollback (anytime-valid).** Predictable plug-in empirical-Bernstein confidence sequences (Waudby-Smith &
Ramdas 2024; Howard et al. 2021), α 0.05, on **per-day sums** of forward replay counterfactuals (valid under
clustering). Rows are clipped at ±10 R0. They run from Phase A and need no fills.

| Test | Statistic | When it fires |
|---|---|---|
| **H-child** | d = R0(child) − R0(parent); only disagreeing candidates contribute | upper bound < 0: rollback to the parent for **new entries**; the version is quarantined |
| **H-v0** | d = R0(v0) − R0(frozen) | upper bound < 0: the head is suspended on that arm, and the next ladder level serves new entries |

Open trades freeze in both cases (HC7). Detection times are stated under both charges in §8.

**Label-free guards** (each acts on new entries; open trades freeze):
- the action ≠ frozen share over the trailing 50 trades is outside [0.25×, 4×] of v0's 2017 share;
- any widen-refused incident;
- an executor error;
- a model stale by more than 2 bars.

## 8. What counts as evidence, and what never does

**The evidence object** is the frozen v0 of each cell, read on forward replay candidates decided after Phase A.
Learning versions serve but are never evidence. A learning version replaces v0 only through ADR 0106 §6, in a new
card at K +1.

**Promotion, continuous and anytime-valid. Every item must hold:**

| # | Condition |
|---|---|
| P1 | ≥ 30 days since activation; ≥ 500 forward candidates with action ≠ frozen over ≥ 10 days; ≥ 50 control-twin fills |
| P2 | An e-process for Δ > 0 rejects under **e-BH at q 0.10 over the shared family, written identically in dp-v1: "{dp-v1 E1, S1} ∪ {X1 × 9, X2, M × 9}, m = 21, served or not, e = 1 if never read"** (Wang & Ramdas 2022) |
| P3 | Point Δ ≥ +0.03 R0; DiD ≥ 0; the head ≥ its comparator on the same rows; a cost-avoidance-led pass is labelled |
| P4 | Fill check on DP fills (served, explore, control twin): mean(fill R0 − replay R0) per action group has a 90 % CI holding 0 or above −0.05 R0. Otherwise P2-P3 are re-read on fills with IPW |
| P5 | ADR 0106 §2 sizing: ≤ 1 % risk, never breaching 2 % daily, under 15 % drawdown |

**Forward power, under both charges** (dp-v1 §8). The pooled n_eff is about 2.5 per session day under charge A and
about 20 under charge B. The arm's 88 candidates a day are not independent.

| Effect (σ_Δ 0.5) | Session days, charge A | Session days, charge B |
|---|---|---|
| promotion at +0.05 R0 | **about 1,000** | about 130 |
| harm of −0.10 R0 detected | about 200 | about 25 |

- At σ_Δ 0.8 every figure is about 2.6× longer.
- **Under charge A, no exit cell is promoted on forward evidence before 2028.** Exits reach evidence sooner than entry
  filters **only in the charge-B world**. Neither world changes what is served on demo.
- A promotion grants a demo strategy-class exit. **It never grants real money.** Real money still needs
  `research_gates` at registry K, 2-3 months of paper, the paper → tiny-live gate, and the owner's unlock.

**Never edge evidence:**
1. Any learn-window read (2010-17), including SCREEN-POSITIVE.
2. Learning versions and anything they score.
3. Explore and control-twin fills, except as the P4 fill check.
4. Realised demo P&L of served trades as such.
5. Any gain from de-leveraging (the reward is R0 at the frozen lot).
6. Any gain that fails DiD, that is, direction drift.
7. The 1d+1w convexity note.
8. Anything from 2018 onward or from the holdout, except the confirm entry below.

**Confirm entry, fixed now.**
- Only SCREEN-POSITIVE cells enter the next batched confirm, at K +1 each, under Holm.
- The v0 sha is recorded before the read and scored without a refit, once.
- Before booking, the evaluator checks the brain's `state/research_registry.jsonl` for prior confirm reads of these
  bodies with an exit variant. Expected count: 0.
- Gold confirm still fails S0-3 (149 graded days), so an entry is recorded as UNTESTABLE unless D-1 grades more gold
  months.

## 9. Kill rule

| # | Trigger | Action |
|---|---|---|
| K1 | H-child fires | rollback for new entries; the version is quarantined; open trades freeze |
| K2 | H-v0 fires on an arm | the head is suspended there; the ladder serves new entries; open trades freeze; re-entry only through a new card (K +1) |
| K3 | Futility: anytime upper bound of Δ < +0.02 R0 with ≥ 3,000 forward candidates, or 2027-06-30 with no promotion | "arm + xl-v1 cell" is retired in `hypotheses.md`; new DP entries use frozen |
| K4 | Family: all 19 cells NULL, HARMFUL or ABSTAIN at §6 **and** K3 for every served cell | "state-conditioned exits on the retired gold arms" is retired; no re-test without new information (a new encoder block, instrument pool or arm population) |
| K5 | Operational: widen-refused, a missing server stop, an executor error, a stale model, or a restart without the pending-order row | **open trades freeze on their current broker SL/TP; X2 = hold; never a revert to s0**; new entries use frozen; incident posted; the head stays off until a version passes the pre-serve check |
| K6 | dp-v1 suspends or kills `<ARM>DP` | nothing to exit; shadow scoring continues |

## 10. K, budget and dates

| Item | K |
|---|---|
| Counts, lattice labels, leak suite, interface checks | 0 |
| **X1 × 9 arms (v0 per arm)** | **+9** |
| **X2 (one pooled cell; per-arm vetoes only remove serving, at 0 K)** | **+1** |
| **M × 9 arms** | **+9** |
| C-X1 and C-X2 comparators (never served) | 0 (part of the heads' reading rule) |
| Confirm entry of a SCREEN-POSITIVE cell | +1 each, booked before the read |
| Learning versions, harm sequences, rollbacks, the anytime forward read | 0 (sr-v3 quant ruling 4) |
| Any human choice after seeing an xl-v1 outcome | +1 each (A2) |

**K 19**, booked before any OOF statistic. **The e-BH family is m = 21** (with dp-v1 E1 and S1).

**Budget (quant finding 4).** The evaluator records `check_budget` from the brain registry for 19 + 2 before booking.
If it raises, booking moves to 2027Q1. **The cap is never raised without the owner.** The local mirror (stale,
2026-11-07) shows 3,353 2026Q4 rows against the ADR 0073 budget of 3,500.

**Order (each step starts on completion of the one before; code is built in parallel with steps 1-3).**

| # | Step | Earliest |
|---|---|---|
| 1 | quant re-verify; trading-safety re-verify of §13; the serving-path ADR (ADR 0107), reserved by the architect | 2026-12-01 |
| 2 | budget check, then K 19 booked | on 1 |
| 3 | r2 rows with 1m paths (data lane, SR-HIST due 2026-12-04); lattice counterfactual labels | 2026-12-04 |
| 4 | dp-v1 encoder and PCA per fold (their card) | their dates. **`M` needs no PCs**, so it can serve first |
| 5 | leak suite (§12, item 8), fits, training report | on 3 (M) and on 3 + 4 (X1, X2) |
| 6 | **Phase A shadow** and harm sequences | **2026-12-06** for `M`; X1 and X2 on PCs |
| 7 | **Phase B: RBR15DP on icm-probe** | **at the earliest, 2026-12-09**, on all of: dp-v1 sending RBR15DP; the §13 guarantees merged (G2 lands with `fix/tighten-stop-never-widens`); the ADR accepted. Until X1's PCs exist, `M` serves (I-7) |
| 8 | Phase C, scalp DP arms | on F3 and the X2 latency budget |

**Fixed dates.**
- The RBR* replay-only `end_utc` is 2026-12-31. Renew it byte-identically before then (sr-v4 Q7), or the forward
  candidates stop.
- K3 futility: 2027-06-30.

## 11. Frozen constants (a change is a new `SPEC_VERSION` and new K)

| Constant | Value |
|---|---|
| `SPEC_VERSION` | `xl-v1` |
| `ARMS` | the 9 of §1, native tf |
| `LEARN` | 2010-01-01 ≤ decision and the longest action's horizon end < 2018-01-01 |
| `OOF_YEARS` | 2014-2017 |
| `EMBARGO_DAYS` | max(dp-v1 `fold_embargo`; Z5P 2, Z1P 4, S1A 4, Z9D 6, Z10D 6, Z3D 6, Z2P 8, S1B 8, RBR15 10) |
| `LATTICE` | stop {0.75, 1, 1.5, 2} × s0; target {own, 1, 2, 3 R, none}; hold {0.5, 1, 2} × H0 |
| `ACTION_BASIS` | φ(a) = (log s/s0, log H/H0, log t/t0; none = log 4) |
| `X1_COLUMNS` | the §5 order, first (allowance − 1): Z2P 7; Z1P, Z9D, Z10D, Z5P 6; Z3D, S1B 5; S1A 3; RBR15 2 |
| `X2` | 5 columns {1, close_r, close_r − ℓ, t_frac, PC1}, pooled, 30 FQI iterations; actions hold, close, break-even, trail 1/2 ATR (ratchet) |
| `LAMBDA_ROWS` | 540 |
| `MARGIN_X1`, `MARGIN_X2` | 0.02, 0.01 R0 |
| `M_MENU` | the 6 of §5; RBR15 {frozen, stop 1.5×}; S1A {frozen, stop 1.5×, target 2 R}; `M_MARGIN` 0.02 R0 |
| `C_X1` | LightGBM 200 trees, depth 3, lr 0.05, min_leaf 200 |
| `CONTROL_SHARE`, `EXPLORE_SHARE` | 0.20, 0.08 of DP trades |
| `X2_LATENCY_BUDGET` | 500 ms per bar per account |
| `ALPHA_HARM`, `Q_EBH`, `EBH_FAMILY` | 0.05; 0.10; {dp-v1 E1, S1} ∪ {X1 × 9, X2, M × 9}, m = 21 |
| `HOLM_CELLS` | 19 |
| `MIN_FWD` | 30 days, 500 differing candidates, 10 days, 50 control fills |
| `MIN_DELTA_R0` | 0.03 |
| `FUTILITY` | upper bound < 0.02 R0 at ≥ 3,000, or 2027-06-30 |
| `BOOT`, `MEAN_BLOCK_DAYS`, `SEED` | 10,000, 5, 20261129 |

## 12. Code needed (failing tests first)

| # | Item | Notes |
|---|---|---|
| 1 | `goldbot/research/exit_lattice.py` | lattice, φ(a), the R0 counterfactual labeller on 1m paths reusing `dense_labels.first_passage` mechanics (the xt-v1 `behaviour_sha` test extended), the D-3 cost refusal, the window guard on the longest horizon |
| 2 | `goldbot/research/exit_heads.py` | X1 per-arm ridge in the action basis; X2 pooled 5-column ridge FQI (extending `rl_exits`); C-X1, C-X2; `M` cross-fit; margins; manifest per ADR 0109 with the encoder and PCA shas |
| 3 | `scripts/research/xl_v1_train.py` | fold alignment with dp-v1 (I-3); training report; budget check, then K booking before any OOF statistic |
| 4 | `goldbot/risk/gate.py` | **read-only** `max_stop_distance(intent, st)` (HC1); no limit changes |
| 5 | `goldbot/execution/stop_moves.py` | the widen-refused check inside `tighten_stop` (HC3), landing with `fix/tighten-stop-never-widens`; this card depends on it and does not duplicate it |
| 6 | `goldbot/engine/exit_policy.py` | X1 at `_send` before the fences; the post-gate HC1 re-check; the pending-order row; X2 after the exit passes, isolated, with the latency budget; freeze on failure; `be_rejected` logging; hedging-host and sole-owner checks |
| 7 | `goldbot/research/exit_watch.py` | forward counterfactuals from broker bars; H-child, H-v0 and the breaker; health line `exit_heads` (served / ladder / frozen counts) |
| 8 | leak suite (Stage 0, 0 K) | in-trade PC truncation at 1m/5m/15m for **all three views** (I-2); a 2018 or holdout row raises; feature shift +1 bar moves scores and −1 does not; shuffled paths give Δ inside 0 ± 4 SE; a planted 1-bar look-ahead fails; an oracle canary of +0.05 R0 is recovered; **a zero-move round trip is charged exactly one spread plus commission plus slippage** (quant finding 7) |
| 9 | config | `research.exit_learning_v1` (§11, tighten-only); the `exit_heads` flag refused off demo |
| 10 | ADR | the serving path for learned exits (architect plus CTO; trading-safety and quant review). Not an owner decision |

**Review routing:**
- quant: labels, costs, K, reading rule;
- trading-safety: items 4-6 and §13;
- code-reviewer: always;
- sre: the health line.

## 13. Code guarantees before serving (trading-safety; each with a named test, all must pass before Phase B)

| # | Guarantee | Test |
|---|---|---|
| G1 | `RiskGate.max_stop_distance` is read-only, ignores the demo `free` exception, filters the lattice, `M` and explore draws, and is re-checked after the gate on `gd.stop_distance` (above d_cap → frozen bracket, never send the learned one) | `tests/risk/test_max_stop_distance.py::test_cap_at_min_lot_ignores_demo_free_exception`, `::test_lattice_and_explore_filtered`, `::test_post_gate_floored_stop_above_cap_uses_frozen` |
| G2 | `tighten_stop` refuses any `sl` looser than the most protective of `tr.sl`, `pos.sl` and `tr.initial_sl`, raising `exit_policy:widen_refused` and sending nothing. It never calls `modify` with `sl=None` and always passes `pos.tp` (branch `fix/tighten-stop-never-widens`) | `tests/execution/test_stop_moves.py::test_widen_refused_long_and_short`, `::test_broker_stop_lost_still_refuses_looser`, `::test_modify_always_carries_sl_and_tp`, and every X2 action on long and short synthetic paths |
| G3 | In-trade fallback = freeze: current broker SL/TP kept, X2 = hold, time exit at min(learned hold, frozen H); never a revert to s0 | `tests/engine/test_exit_policy.py::test_model_fails_after_breakeven_no_modify_sent`, `::test_widen_refused_freezes_not_reverts` |
| G4 | The bracket (stop, target, hold, action id, propensity, model, encoder and PCA shas) is persisted in `pending_orders` before the send. X2 state is persisted or recomputable from stored 1m bars. Adoption without the row: X2 off, broker stop is the floor, frozen H and weekend backstop | `::test_restart_after_breakeven_keeps_stop`, `::test_restart_after_trail_keeps_stop`, `::test_adopted_without_row_x2_off` |
| G5 | X2 runs after the close and stop passes, exception-isolated, within 500 ms; a missing, stale or sha-mismatched model, or a timeout, means hold (no modify, no close); exits never wait on it | `::test_x2_raises_exits_still_run`, `::test_x2_timeout_holds`, `::test_x2_sha_mismatch_holds` |
| G6 | HC6 is checked at every action through `is_demo` and `not real_money()`; the flag is refused at load off demo | `::test_non_demo_never_applies_learned_bracket_or_x2`, `tests/ops/test_accounts.py::test_exit_heads_refused_off_demo` |
| G7 | HC5: the time exit is always set, hold ≤ 2H, only X2 `close` shortens it, and the weekend backstop is kept | `::test_hold_never_above_2h_and_always_set`, `::test_weekend_backstop_kept` |
| G8 | X1 replaces the bracket before `hold_elapsed`, `crosses_friday`, the loss cap, `arm_runaway` and `_intent` | `::test_fences_see_learned_bracket` |
| G9 | V4 trades never get a learned bracket or an X2 action | `::test_v4_keeps_frozen_bracket` |
| G10 | X2 only on hedging hosts and sole-owned tickets; no H-80 runner trail on an X2 ticket; `be_rejected` logged | `::test_x2_refused_on_netting_host`, `::test_no_runner_trail_on_x2_ticket`, `::test_be_rejected_logged` |

## 14. Known failed in this area (do not re-test)

| Item | Result |
|---|---|
| H-82 wider targets / time-only exits on the scalp families' entries (2010-17, 337k) | FAIL, all 5 variants, \|Δ\| < 0.01 R |
| H-80 runner vs fixed 2 R, box break 15m-4h | discovery +0.039 R; **R2 FAILED** (−0.018 R); BXR* retired |
| H-80 first-box target | −0.016 R in discovery, all 4 TFs |
| R-18 grammar v2 exits (time, 1/2/3 R, BE trail) | retired 2026-10-31 |
| H-104 RL-X1 on dense T2 entries | UNTESTABLE (S0-3); cannot pay on zero-gross entries |
| xl-v1 rev 1 MLP heads (about 4,030 / 2,150 params) | withdrawn before any read (quant finding 1, 0 K) |
| Stop-width-only filters on red-box rules | not registered (sr-v4 Q2, H-99) |

## 15. Owner-only decisions

None are assumed:
- Demo serving follows the owner's directives of 2026-11-25 and 2026-11-29.
- No spend.
- Raising the 2026Q4 cap would be the owner's call. It is not asked: booking moves to 2027Q1 if `check_budget`
  raises.
- Real money, sizing, risk limits and live unlock are untouched.

## References

- Williams, D. (1991). *Probability with Martingales*, Cambridge University Press, ch. 10 (optional stopping). Theory.
- Kaminski, K. M., Lo, A. W. (2014). When do stop-loss rules stop losses? *Journal of Financial Markets* 18, 234-254
  *(unverified this session)*. US equity and bond indices, about 1950-2004, gross of costs. Stops add expected return
  only under serial correlation. Single study, consistent with H-82.
- Ernst, D., Geurts, P., Wehenkel, L. (2005). Tree-based batch mode reinforcement learning. *JMLR* 6, 503-556
  (fitted-Q iteration).
- Li, L., Chu, W., Langford, J., Schapire, R. E. (2010). A contextual-bandit approach to personalized news article
  recommendation. *WWW 2010* *(unverified this session)*. Cited for partial feedback.
- Howard, S. R., Ramdas, A., McAuliffe, J., Sekhon, J. (2021). *Ann. Statist.* 49(2). Waudby-Smith, I., Ramdas, A.
  (2024). *JRSS-B* 86(1). Wang, R., Ramdas, A. (2022). *JRSS-B* 84(3) *(unverified this session)*.
- Riley, R. D. et al. (2020). *BMJ* 368:m441 *(unverified this session)*; the house 430-per-parameter rule.
- López de Prado, M. (2018). *Advances in Financial Machine Learning*, Wiley: ch. 3, 4, 7.
- In-house:
  - ADRs 0067, 0073, 0085, 0097, 0104, 0106, 0107, 0109;
  - H-80, H-82, H-104 (#521);
  - H-108 sr-v4 (#537), H-109 dp-v1 (#541);
  - the xt-v1 freeze; the #535 counts;
  - quant comment 7254004819 and trading-safety comment 7253957461 on #540.
- Power arithmetic (no data read): Φ(δ√n/σ − z). The forward session-day figures follow dp-v1 §8 and the quant's
  restatement.
