---
number: 302
rank: 113
title: har_abstention reads holdout-window dukascopy bars_1h unguarded and unlisted
stage: 'research guard (holdout seal, R10)'
size: XS
status: 'proposed 2026-12-02 (quant, from the review of fix/dukascopy-ops-pull) · accountable: data-engineer'
---
- **302. har_abstention reads holdout-window dukascopy bars_1h unguarded and unlisted.** Value: `goldbot/research/har_abstention.py` (module docstring line 26, `measure_overlap` lines 348-358) reads the store's dukascopy `bars_1h` inside the holdout window as a live engine input (N-3 HAR abstention). It is neither in `holdout_guard.LIVE_EXEMPT` nor guarded, and `tests/data/test_holdout_guard.py` lines 200-208 miss it (that test scans goldbot/data, goldbot/ops, goldbot/engine and scripts; goldbot/research is held by test_holdout_seal, whose reader patterns do not catch `store.read`). Acceptance: either `goldbot.research.har_abstention` is in LIVE_EXEMPT with its reason (live input, never a research result) or the read goes through `holdout_guard.cut`; a test fails if a `store.read` of a bar table in goldbot/research is neither guarded nor listed.
