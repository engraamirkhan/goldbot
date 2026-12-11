# 0122: geo-v1 serving topology: GEO learning rows on icm, store on aux.db

Status: proposed (implementer S4, 2026-12-11)

## Context
geo-v1 (docs/research/prereg-2026-12-11-geo-v1.md) picks one of eight fixed exit templates, a skip or a size-down
(f in [0.25, 1]) for a candidate of an existing arm. Slices S1-S3 built the model (research/geo_v1.py), the store and
nightly loop (research/geo_store.py, geo_loop.py, aux migration 56) and the engine half (engine/geo_serve.py). Two
choices stayed open: where serving attaches in the engine, and which rows and accounts carry it. The options were a
flag on each base arm, or separate `<ARM>GEO` rows in the family mechanism that DP and RL rows already use. Serving
could also read a model file on disk, or the same aux.db the nightly jobs write.

## Decision
- **Rows.** geo-v1 serves through `<ARM>GEO` learning rows. Each copies its base's rule body byte for byte, carries
  its own config_hash and names its base_arm. The family mechanism ranks it after base, DP and RL, so one order goes
  out per event. There is no flag on the base: base evidence (arm_lifecycle, twin reads, self_retrain) stays clean,
  and the learning loss cap counts every GEO fill. There are five rows: Z9DGEO, Z10DGEO, Z5PGEO, Z3DGEO and RBR15GEO.
  Z2P gets no row, because the 2026-11-13 ruling bars new 1m arms. S1A and S1B get none because they have no
  learning control row.
- **Accounts.** The rows run on icm-probe only, which is demo and icm and sets `geo_policy: true`. `geo_serve.check_row`
  refuses a GEO row on any other account at load. Vantage gets no rows until its controls are recorded.
- **Store.** Serving reads aux.db through `engine/geo_wiring.AuxGeoStore`: the `geo_serving` pointer, the
  sha256-verified artifact, the `geo_suspended` latch and write-once `geo_decisions`. Serving reads the same rows the
  jobs write; there is no file copy to drift. The pointer only sends under the history PASS, which `geo_train.history_gate`
  reads from the read-ledger completion row plus the evaluator's `continue`. Before then every decision is shadow.
  PSI > 0.25 on the last fine-tune caps f at 0.5.
- **Wiring.** `ops/services/engine.py` calls `geo_wiring.wire` beside `rl_serve.wire`. It sets `ex.geo_store` and
  `ex.geo` and never raises; on failure geo stays off and GEO rows send nothing. ShadowScorer builds a GEO row's
  vector even when no filter gates its base (`prewarm(geo=True)`). `arm_gateable` excludes every policy row, so GEO
  rows are never model-gated and never counted gate-eligible.
- **K.** The GEO rows' K is the card's geo-v1 trial row, which carries spec_sha and loop_sha, as for RL rows.
  `scripts/record_learning_k_rows.py` skips them.

## Consequences
- RiskGate stays the only path to an order. No file under goldbot/risk changes, and neither do order_send.py or runner.py.
- A GEO row stays `entry_refused` (logged, never an engine-start failure) until two things hold: its per-row k_id
  resolves in the registry, and its control runs. Its controls LCZ9D, LCZ10D, LCZ5P, LCZ3D and RBRC15 are retired.
  The research director must rule on both: a 0-K NOT_TRIAL registry row per GEO row, and a running matched control
  or a GEO exemption like RL's replay_only exemption. Until then GEO rows log no decisions.
- No first promotion is possible yet. `geo_loop.refit` holds a challenger without a 20-day prequential read, and that
  read needs served decisions, which need a pointer. A shadow pointer for a gate-passed challenger (it sends nothing)
  would break the cycle. That is a geo_loop change, so loop_sha moves, and it should land before K is booked.
- The kill threshold is the ladder's first rung (20). The card's false-alarm simulation must run before the first
  send.
- Rollback: set icm-probe `geo_policy: false` and drop its five GEO entries, then restart. The spec rows can stay.
