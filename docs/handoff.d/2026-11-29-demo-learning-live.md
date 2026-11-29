- 2026-11-29 Demo learning reaches decisions (ADR 0111; owner 2026-11-25 "models serve and gate on demo as soon as
  fitted, 10 % explore, auto-rollback on harm"). The ADR 0101 demo gate is ON: `shadow_scoring.GATE_SPECS = {sr-v2}`
  and `model_gate: true` on icm-demo, icm-probe and vantage-demo, so a fitted self-retrain filter, shadow or active,
  drops the entries of its arm it scores below tau (gold 15m+ strategy/learning first units; 10 % seeded explore
  sample sent with propensity 0.10, evidence class explore_sample; before the RiskGate; fail open). A filter whose own
  walk-forward measured harm (OOS edge vs no model < 0) never gates. model_watch now runs
  `self_retrain.watch_served` daily on every gating filter's served scores x r2 labels and demotes on forward harm
  (>= 60 labelled candidates, kept mean - all mean < 0, or keeps none): the rollback; model_watch.json gains
  `self_retrain`, health `watch:model_watch` must cover every gating filter, `model_watch` WARNs on a rollback, and
  `self_retrain` health counts served filters ("0 served models" replaces "0 active models"). Allocator `thompson`
  (settings). Today the gate can act on RBR15 (icm-probe cohort) and GD1D/GD1P only; Thompson changes no entry while
  `pot_budgets: false` and every sending strategy arm is a cohort or learning arm (ADR 0111 Consequences).
  Rollback: `model_gate: false` per account + restart; allocator `equal`.
