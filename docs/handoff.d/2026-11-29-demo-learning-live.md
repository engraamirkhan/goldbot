- 2026-11-29 Demo learning reaches decisions (ADR 0111; owner 2026-11-25 "models serve and gate on demo as soon as
  fitted, 10 % explore, auto-rollback on harm"). The ADR 0101 demo gate is ON: `shadow_scoring.GATE_SPECS = {sr-v2}`
  and `model_gate: true` on icm-demo, icm-probe and vantage-demo (`load_accounts` now reads the flag), so a fitted
  self-retrain filter, shadow or active, drops the entries of its arm it scores below tau (gold 15m+ strategy/learning
  first units; 10 % seeded explore sample sent with propensity 0.10, evidence class explore_sample; before the
  RiskGate; fail open). Never gating: a filter whose own walk-forward measured harm or whose stored edge cannot be
  parsed (`may_gate`), and arms under an open pre-registered read (`GATE_EXEMPT`: GD1D / GD1P). A kept fill is
  evidence class `model_kept` (NOT_EDGE_EVIDENCE: never edge, n, ranking or lifecycle; it counts in every kill and stop read, futility and the edge cap included: NOT_KILL_EVIDENCE) with the model version in its decision record.
  model_watch runs `self_retrain.watch_served` daily on every gating SHADOW filter's served scores x r2 labels, one row
  per (arm, bar) across accounts: >= 60 bars, >= 20 kept, >= 20 dropped, >= 5 days, then kept mean - all mean < 0
  demotes, as does keeping fewer than 20 of >= 60 bars over >= 5 days ("keeps too little to judge"; active filters are listed, judged weekly) (the rollback; a null filter is demoted 0.65-0.80 within its week, a +0.05 R one about 0.5: rollback on
  doubt, never evidence). model_watch.json gains `self_retrain`; health `watch:model_watch` must cover every gating
  filter (clock from the first deploy of this change, GATE_FROM), `model_watch` WARNs on a rollback, and `self_retrain`
  counts served filters per broker (`may_gate` on gate-eligible arms) with a WARN per broker at 0. Allocator `thompson`
  (settings). Today the gate can act on RBR15 (icm-probe cohort) only; Thompson changes no entry while `pot_budgets:
  false` (ADR 0111 Consequences). Rollback: `model_gate: false` per account + restart; allocator `equal`.
