---
number: 283
rank: 102
title: sr-v2.1 pooled money-objective filter in the weekly self-retrain (H-111)
stage: 'Research (weekly self-retrain)'
size: M
status: 'parked (NOT STARTED: quant DECLINE 2026-11-30, PD; K 0; do not build)'
---
- **283. sr-v2.1 pooled money-objective filter in the weekly self-retrain (H-111).** **Parked, NOT STARTED (quant DECLINE 2026-11-30, PD decision; K 0): do not build. Revival needs a new card meeting F1-F7 in the card's Ruling section.** Original value: the weekly job's per-arm filters starve: every pre-named arm had n_oos 0 on 11-29. Each run can also book up to 10 K, and the filter cannot abstain. One pooled filter, judged as one pair, with net R as the target, a decision-time cost offset and abstention, raises power on the same rows. The no-model leg's SE falls to about 0.04-0.06 R. It books K 1 a judged run, and it is blind on its judged rows (decided from 2026-12-01). It runs next to sr-v2, which is unchanged, so G3 route B is untouched. Acceptance: build what `docs/research/prereg-2026-11-30-sr-v2-1.md` section 10 specifies. That covers the new guarded module `goldbot/research/sr_v2_1.py`, `self_retrain.compute_broker`/`apply` passing rows and detail through, and the `jobs.self_retrain` call wrapped so a failure never touches sr-v2. Write tests T1-T20 of section 10 first, all passing, including T14 (sr-v2 decisions, K rows and models are identical with sr-v2.1 on, off or raising) and T15 (no `self_retrain_models` row; shadow scoring unchanged). Do not edit `engine/shadow_scoring.py`, `research/drift.py`, `goldbot/config.py` or `config/settings.yaml` (sr-v4 PRs #542/#555/#563 own them). The 12-06 run records `detail["sr_v2_1"]` with counts and the power line, and books K 0.
