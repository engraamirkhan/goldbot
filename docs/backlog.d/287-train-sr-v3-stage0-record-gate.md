---
number: 287
rank: 106
title: 'train_sr_v3.py: no fit without the evaluator''s posted Stage 0 record (U2 P5)'
stage: 'Research (sr-v3 / H-106 U2)'
size: S
status: proposed
---
- **287. train_sr_v3.py: no fit without the evaluator's posted Stage 0 record (U2 P5).** Value: on 2026-11-29 a run script chained the fit after `--stage0-only`. That fit materialised gold learn labels before any Stage 0 of record existed (U2 §9 disclosure, quant MEDIUM on #523), and only the pre-xt rho refusal stopped a pooled-member label load. The process must refuse, not rely on luck. Owner: implementer; quant-reviewer signs. Acceptance: (1) failing test first: `train_sr_v3.py` without `--stage0-only` and without `--stage0-record <file>` exits non-zero before any label load (assert no `load_labels` call and no `window_reads` row); (2) with `--stage0-record`, the file's sha256 must equal the sha256 the evaluator's posted record names (recorded in the record file's own `record_sha256` field and its PR comment), and the units fitted must be the units the record marks STARTED, else non-zero before any label load; (3) `--stage0-only` never fits, and no single invocation does both; (4) the docstring states P5: no fit in the same script or session as a Stage 0.
