# 0111: Fitted self-retrain filters gate demo entries; Thompson allocator on demo

**Superseded in part by [ADR 0125](0125-focus-box-learn-no-spend.md) (focus of record, owner 2026-12-15):** sr-v2 is closed; box-learn-v1's own gate replaces the self-retrain filters.

Status: proposed (principal engineer, 2026-11-29; trading-safety signed; amended after the quant and code reviews of
#536 the same day)

## Context
Brain health 2026-11-29: the weekly self-retrain fitted one sr-v2 filter (41 weights) and 0 were ACTIVE, so "nothing it
learnt reaches a decision"; the nightly exploration weights were "computed, not applied" (allocator `equal`);
model_watch watched 0 models. Owner directive 2026-11-25 (firm): on demo, models serve and gate entries as soon as
they are fitted, with a ~10 % randomised explore sample of model-rejected candidates (propensity logged), retrain
continuously and roll back automatically on harm; RiskGate, stops and exits unchanged; real money untouched.

The chain had these breaks, in order:
1. ACTIVE needs two consecutive Holm passes over pre-named retired arms (an edge claim): 0 active.
2. The ADR 0101 demo gate (engine/shadow_scoring.py, built and tested) was shipped OFF: `GATE_SPECS` empty, and
   `load_accounts` never read `model_gate` from accounts.yaml, so no account could switch it on.
3. model_watch judged champions only; no rollback watched a filter by what it served.

## Decision
- `GATE_SPECS = {"sr-v2"}`. A fitted filter gates the demo entries of its arm whether the weekly run left it `shadow`
  or `active`; ACTIVE stays the promotion (an edge claim) and is not needed to learn on demo. A filter whose own
  walk-forward measured harm (stored OOS edge vs no model < 0 R) or whose stored edge cannot be parsed never gates.
- `model_gate: true` on the three enabled demo exploration accounts (icm-demo, icm-probe, vantage-demo). The gate's
  rules are otherwise unchanged: gold 15m+ strategy or learning first units only (never controls, replay_only,
  owner-experiment, cost arms, pyramid adds, 1m/5m), drop only, a seeded 10 % sample of rejected candidates still sent
  (evidence class `explore_sample`, propensity 0.10 logged), before the RiskGate, fail open.
- Arms under an open pre-registered read are never gated (`shadow_scoring.GATE_EXEMPT`): GD1D / GD1P until their
  arm-vs-twin and kill reads (prereg-amendment-2026-11-20-gd1-asia-learning.md, 250 fills) close; a filter would change
  the read's population after registration while the twins stay ungated.
- Evidence: a fill a filter KEPT carries evidence class `model_kept` (in `NOT_EDGE_EVIDENCE`) and its decision record
  the model version and score. It is "arm + filter", selected by a harm watch it survived (about +0.8 SE of selection
  for a no-skill filter), so it is never the arm's edge, n, ranking, promotion or lifecycle read. An arm read over a
  gated window uses the r2 replay labels of all its candidates (or IPW: kept w = 1, explore_sample w = 1/0.10).
- Stops can only stop (code review M2 on #536): three explicit sets in `evidence_exclusions`. `NOT_EDGE_EVIDENCE`
  (cohort, explore_sample, model_kept) for edge evidence, ranking, promotion and lifecycle; `NOT_KILL_EVIDENCE`
  (cohort, explore_sample) for the kill reads, futility at 300 fills (`labs.counts_toward_kills`) and the 200-fill edge
  cap (`arm_stops.edge_cap_states`); `NOT_STOP_EVIDENCE` (cohort) for the money stops (H-61 R stop, H-81 cost stop).
  So `model_kept` fills count in every kill and stop read: a gated arm's post-gate losses can still fire futility and
  the edge cap, though they never count toward its n.
- Rollback on harm: model_watch (daily 23:30) runs `self_retrain.watch_served` over every gating SHADOW filter. ACTIVE
  models keep the pre-registered weekly step-4 demotion and are only listed (`weekly_rule`), so model_watch still covers
  them (code review M1). Its served scores are joined to the r2 replay label of every scored candidate (taken or
  refused), void labels out, each (arm, decision bar) once across the broker's accounts, with that bar's score and label
  from one candidate (quant N4). Past >= 60 bars (MIN_FORWARD) and >= 5 UTC days, a filter keeping fewer than 20 is
  demoted as "keeps too little to judge" (it throttles its arm and can never reach a verdict; quant N3, code review
  LOW 3; health names it). Otherwise a verdict needs >= 20 kept and >= 20 dropped; then kept-mean minus all-mean below
  0 R demotes it. The engine drops it within RELOAD_S (300 s) and the arm is back on the pre-model rule. Health
  requires model_watch to cover every gating filter by id, its 48 h clock from max(activation, the first deploy of
  this change).
- Health counts a served filter only when `may_gate` accepts it on a gate-eligible arm of a model_gate account, per
  broker, with one WARN per broker that has none.
- `research.exploration.allocator: thompson`. Measured cost of the switch is nil (H-61: +0.085 R vs equal's +0.086).

## Consequences
- Real money is unaffected by construction, three layers each tested: `model_gate` and exploration are refused at load
  off demo (ops/accounts.py), the engine service passes `engine_model_gate(acc)` (demo only), and `gate_applies` plus
  `arm_registry.demo_now` read demo again at the signal. The bandit's shares are read only by the exploration block,
  itself refused off demo probe_only accounts.
- Training is not starved: the self-retrain trains on the replay labels of every candidate, taken or not.
- Harm rule operating characteristics (quant simulation on #536): read daily, a no-skill filter is demoted with
  probability rising to 1 (0.65-0.80 within its week); a +0.05 R filter about 0.5. Deliberate: rollback on doubt on
  demo money. Demotion and survival are never evidence (kept fills are `model_kept`). An anytime-valid boundary is not
  required for this asymmetric safety trip.
- Gating changes which candidates later exist (slots, one open at a time), so training rows after 2026-11-29 come
  from a different candidate-generating policy (quant N2; logged, no fix).
- Thompson, two conditions (quant N1): every read of `arm_share` splits by the weights' `method` (its meaning changes
  on 2026-11-29); and if `pot_budgets` ever goes true, the bandit's reward includes filter-kept fills, so the
  bandit-collected arm means need adaptive-sampling inference before any edge read.
- Honest limits: today only RBR15 (icm-probe cohort, 15m) is a gate-eligible arm that sends; GD1D / GD1P are exempt and
  the other eight cohort members are 1m/5m (no vector in time, trading-safety F3 of #463). Thompson changes no entry
  today: with `pot_budgets: false` a share is a logged propensity and binds only a pot that names its £, and every
  sending strategy arm is a retired cohort member or a learning arm, both outside the bandit by rule.
- What would change this: a filter that measurably cuts demo label supply (watch `model_influence` changed share), or
  real-money gating, which needs its own ADR and the owner.
