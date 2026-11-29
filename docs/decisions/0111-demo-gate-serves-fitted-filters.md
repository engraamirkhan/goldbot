# 0111: Fitted self-retrain filters gate demo entries; Thompson allocator on demo

Status: proposed (principal engineer, 2026-11-29; for trading-safety and quant review)

## Context
Brain health 2026-11-29: the weekly self-retrain fitted one sr-v2 filter (41 weights) and 0 were ACTIVE, so "nothing it
learnt reaches a decision"; the nightly exploration weights were "computed, not applied" (allocator `equal`);
model_watch watched 0 models. Owner directive 2026-11-25 (firm): on demo, models serve and gate entries as soon as
they are fitted, with a ~10 % randomised explore sample of model-rejected candidates (propensity logged), retrain
continuously and roll back automatically on harm; RiskGate, stops and exits unchanged; real money untouched.

The chain had three breaks, in order:
1. ACTIVE needs two consecutive Holm passes over pre-named retired arms (an edge claim): 0 active.
2. The ADR 0101 demo gate (engine/shadow_scoring.py, built and tested) was shipped OFF: `GATE_SPECS` empty and no
   account with `model_gate`.
3. model_watch judged champions only; no rollback watched a filter by what it served.

## Decision
- `GATE_SPECS = {"sr-v2"}`. A fitted filter gates the demo entries of its arm whether the weekly run left it `shadow`
  or `active`; ACTIVE stays the promotion (an edge claim) and is not needed to learn on demo. A filter whose own
  walk-forward measured harm (stored OOS edge vs no model < 0 R) never gates.
- `model_gate: true` on the three enabled demo exploration accounts (icm-demo, icm-probe, vantage-demo). The gate's
  existing rules are unchanged: gold 15m+ strategy or learning first units only (never controls, replay_only,
  owner-experiment, cost arms, pyramid adds, 1m/5m), drop only, a seeded 10 % sample of rejected candidates still
  sent (evidence class `explore_sample`, propensity 0.10 logged), before the RiskGate, fail open.
- Rollback on harm: model_watch (daily 23:30) runs `self_retrain.watch_served` over every gating filter: its served
  scores joined to the r2 replay label of every scored candidate (taken or refused), void labels out. On >= 60
  labelled candidates (MIN_FORWARD), kept-mean minus all-mean below 0 R (DEMOTE_EDGE_R), or nothing kept, demotes it;
  the engine drops it within RELOAD_S (300 s) and the arm is back on the pre-model rule. Health requires model_watch
  to cover every gating filter by id.
- `research.exploration.allocator: thompson`. Measured cost of the switch is nil (H-61: +0.085 R vs equal's +0.086).

## Consequences
- Real money is unaffected by construction, three layers each tested: `model_gate` and exploration are refused at load
  off demo (ops/accounts.py), the engine service passes `model_gate and mode == "demo"`, and `gate_applies` plus
  `arm_registry.demo_now` read demo again at the signal. The bandit's shares are read only by the exploration block,
  itself refused off demo probe_only accounts.
- Training is not starved: the self-retrain trains on the replay labels of every candidate, taken or not.
- Honest limits: today only RBR15 (icm-probe cohort, 15m) and GD1D / GD1P (1h) are gate-eligible arms that send;
  the other eight cohort members are 1m/5m (no vector in time, trading-safety F3 of #463). Thompson changes no entry
  today: with `pot_budgets: false` a share is a logged propensity and binds only a pot that names its £, and every
  sending strategy arm is a retired cohort member or a learning arm, both outside the bandit by rule.
- The harm rule is the pre-registered step-4 rule applied daily; at 60 rows a null filter is demoted about half the
  time. That is the intended bias (roll back on doubt); a new filter is fitted each Sunday.
- What would change this: a filter that measurably cuts demo label supply (watch `model_influence` changed share), or
  real-money gating, which needs its own ADR and the owner.
