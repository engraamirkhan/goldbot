- geo-v1 S4 wiring (ADR 0122; card docs/research/prereg-2026-12-11-geo-v1.md section 10). New jobs:
  - `geo_label` (23:35 UTC daily) writes all-template labels of every r2-labelled demo candidate, taken or not
    (aux 58 `geo_template_labels`, write-once). It then runs the kill rule (e-process vs G0 > 20, or Δ < -0.05 R after
    500, written to geo_suspended) and the auto-revert.
  - `geo_finetune` (23:50 UTC daily) and `geo_refit` (Sunday 15:30 UTC) are learning jobs that report the standard
    keys. They do nothing (`k_not_booked`) until a geo-v1 K row carries both spec_sha and loop_sha. The refit also
    waits for the history PASS.

  The demo frame admits only rows decided from 2026-11-15 whose CURRENT_SNAPSHOTS read_rule is engine_read-1/-2.

  Serving (`engine/geo_wiring.py`, aux.db store) runs on icm-probe only (`geo_policy: true`), on five GEO rows:
  Z9DGEO, Z10DGEO, Z5PGEO, Z3DGEO and RBR15GEO. Every decision is shadow until the history PASS. The rows stay
  entry_refused until each per-row k_id resolves and its control runs; that needs a research-director ruling. The
  runner `scripts/research/geo_v1_train.py` dry-runs by default; `--apply` makes the one history read.

  Two items are open, both blocking the first send:
  - no first promotion is possible without a shadow pointer, because refit needs prequential and prequential needs
    served decisions;
  - the kill threshold's false-alarm simulation has not been run.

  Also fixed: G6 at serving trailed by 1 ATR, where the labels and the card use 1.5 ATR (`geo_templates.TRAIL_R`).
