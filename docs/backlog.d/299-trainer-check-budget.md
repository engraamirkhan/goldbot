---
number: 299
rank: 114
title: Encoder/record trainers call TrialRegistry.check_budget before a fit (refuse without a recorded check)
stage: 'research process · quant O3'
size: S
status: proposed
---
- **299. Encoder/record trainers call TrialRegistry.check_budget before a fit (refuse without a recorded check).** Value: the seq1-emb-v3 amendment (§4) requires the K-stop check before the fit, but `scripts/research/train_seq1_emb_v2.py --record` never calls it; on 2026-12-05 it ran 16 min after the fit started (a procedural lapse at 0 K, quant O3 on the read-by slip, PR #608). Acceptance: every `--record` trainer that books or reserves K calls `check_budget` (read-only against the brain registry, or a recorded result file with its registry sha and time) before the first seed and refuses to start without it; a test proves the refusal.
